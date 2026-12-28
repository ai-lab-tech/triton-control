"""Handoff authorization, atomicity, retries, source verification and API contracts."""

import hashlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from botocore.exceptions import ClientError
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlmodel import select

from app.api.handoffs_api import router
from app.core.crypto import encrypt_secret
from app.core.security import get_claims
from app.db.database import get_session
from app.db.entities import HandoffEntity, HandoffNotificationEntity, PreparationTaskEntity, S3ProfileEntity
from app.exceptions import BadGatewayError, BadRequestError, ConflictError, ForbiddenError, NotFoundError
from app.schemas.handoffs import MANUAL_REVIEW, EvaluationUpdate, HandoffRequest, ResolvedInput, S3Input
from app.schemas.preparation import InformationRequest, ResolveInputsRequest, TaskRevision
from app.schemas.preparation_settings import PreparationLimits
from app.services import engineering_queue, handoff_sources, handoffs, preparation, preparation_settings, teams
from tests.test_preparation import PreparationFixture


class HandoffFixture(PreparationFixture):
    def seed(self):
        super().seed()
        self.session.add(
            S3ProfileEntity(
                id=1,
                owner_user_id=1,
                name="test",
                endpoint="https://s3.test.invalid",
                bucket="models",
                prefix="allowed",
                access_key="key",
                secret_key_hash="hash",
                secret_key_enc=encrypt_secret("encrypted"),
            )
        )
        self.session.commit()

    def allow_untested_handoffs(self):
        preparation_settings.update(self.session, self.admin, PreparationLimits(require_model_validation=False))

    def request(self, **changes):
        return HandoffRequest.model_validate(
            {
                "origin": {"installation_id": "dev-lab", "record_id": "iris"},
                "revision": "1",
                "title": "Prepare Iris",
                "source": {"profile_id": 1, "path": "model.onnx"},
                **changes,
            }
        )

    def resolved(self, session, source, **options):
        return ResolvedInput(
            source=source,
            bucket="models",
            key="allowed/" + source.path,
            endpoint="https://s3.test.invalid",
            version_id=source.version_id or "version-1",
            file={"path": source.path, "size": 5, "digest": "sha256:" + hashlib.sha256(b"model").hexdigest()},
        )

    def submit(self, request=None, claims=None):
        with patch.object(handoff_sources, "resolve", side_effect=self.resolved):
            return handoffs.submit(self.session, claims or self.submitter, request or self.request())


class HandoffTests(HandoffFixture, unittest.TestCase):
    def test_rejects_model_page_alongside_mlflow(self):
        # Arrange
        origin = {"installation_id": "dev", "record_id": "models:/m-123"}
        source = {"kind": "s3_repository", "profile_id": 1, "path": "iris"}

        # Act
        with self.assertRaises(ValidationError) as error:
            self.request(origin=origin, lineage={"origin": origin}, source=source,
                         model_page="https://example.org/model")

        # Assert
        self.assertIn("either an MLflow model or a public model page", str(error.exception))

    def test_rejects_client_changes_on_compatible_release(self):
        # Arrange
        note = "The input format has changed."

        # Act
        with self.assertRaises(ValidationError) as error:
            self.request(client_changes=note)

        # Assert
        self.assertIn("only for a breaking API change", str(error.exception))

    def seed(self):
        super().seed()
        self.allow_untested_handoffs()

    def test_engineer_review_inputs_can_be_supplied_later_without_reference_answers(self):
        preparation_settings.update(self.session, self.admin, PreparationLimits(require_model_validation=True))
        receipt = self.submit()
        data = EvaluationUpdate.model_validate({
            "expected_revision": receipt.task.revision, "dataset": {"profile_id": 1, "path": "prompts"},
            "acceptance_criteria": MANUAL_REVIEW,
        })
        with patch.object(handoff_sources, "resolve", side_effect=self.resolved):
            updated = handoffs.update_evaluation(self.session, self.submitter, receipt.id, data)
        self.assertIsNone(updated.baseline)
        self.assertEqual(updated.task.missing_inputs, [])
        self.assertEqual(self.claim(updated.task).state, "claimed")

    def test_required_tests_do_not_block_reclaim(self):
        # Arrange
        preparation_settings.update(self.session, self.admin, PreparationLimits())
        receipt = self.submit()
        claimed = self.claim(receipt.task)
        released = preparation.release_claim(self.session, self.engineer, claimed.id,
                                              TaskRevision(expected_revision=claimed.revision))

        # Act
        reclaimed = self.claim(released)

        # Assert
        self.assertEqual(reclaimed.state, "claimed")
        self.assertIn("evaluation_dataset", reclaimed.missing_inputs)
        self.assertNotIn("missing_input:evaluation_dataset", reclaimed.blocked_reasons)

    def test_adding_required_tests_renews_engineering_notification(self):
        # Arrange
        preparation_settings.update(self.session, self.admin, PreparationLimits())
        receipt = self.submit()
        original, = handoffs.notifications(self.session, self.engineer, 10, 0)
        handoffs.read_notification(self.session, self.engineer, original.id)
        data = EvaluationUpdate.model_validate({
            "expected_revision": receipt.task.revision, "dataset": {"profile_id": 1, "path": "tests"},
            "baseline": {"profile_id": 1, "path": "answers"}, "acceptance_criteria": "accuracy >= 0.95",
        })

        # Act
        with patch.object(handoff_sources, "resolve", side_effect=self.resolved):
            updated = handoffs.update_evaluation(self.session, self.submitter, receipt.id, data)

        # Assert
        self.assertEqual((updated.id, updated.task.id), (receipt.id, receipt.task.id))
        self.assertEqual(updated.dataset.source.path, "tests")
        self.assertEqual(updated.task.missing_inputs, [])
        renewed, = handoffs.notifications(self.session, self.engineer, 10, 0)
        self.assertEqual(renewed.id, original.id)
        self.assertIsNone(renewed.read_at)

    def test_receipt_actions_follow_team_membership_and_assignment(self):
        # Arrange
        receipt = self.submit()
        engineer = handoffs.get(self.session, self.engineer, receipt.id)

        # Act
        self.claim(receipt.task)
        assigned = handoffs.get(self.session, self.engineer, receipt.id)
        submitter = handoffs.get(self.session, self.submitter, receipt.id)

        # Assert
        self.assertFalse(receipt.can_claim)
        self.assertTrue(engineer.can_claim)
        self.assertFalse(engineer.can_open_workspace)
        self.assertFalse(assigned.can_claim)
        self.assertTrue(assigned.can_open_workspace)
        self.assertFalse(submitter.can_open_workspace)

    def test_only_submitter_can_update_test_data(self):
        # Arrange
        receipt = self.submit()
        data = EvaluationUpdate.model_validate({
            "expected_revision": receipt.task.revision, "dataset": {"profile_id": 1, "path": "tests"},
            "acceptance_criteria": MANUAL_REVIEW,
        })

        # Act
        with self.assertRaises(ForbiddenError):
            handoffs.update_evaluation(self.session, self.engineer, receipt.id, data)

        # Assert
        self.assertTrue(receipt.can_update_test_data)
        self.assertFalse(handoffs.get(self.session, self.engineer, receipt.id).can_update_test_data)

    def test_stale_evaluation_revision_cannot_overwrite_test_data(self):
        # Arrange
        receipt = self.submit()
        data = EvaluationUpdate.model_validate({
            "expected_revision": receipt.task.revision, "dataset": {"profile_id": 1, "path": "tests"},
            "acceptance_criteria": MANUAL_REVIEW,
        })
        self.enterContext(patch.object(handoff_sources, "resolve", side_effect=self.resolved))
        updated = handoffs.update_evaluation(self.session, self.submitter, receipt.id, data)

        # Act
        with self.assertRaises(ConflictError):
            handoffs.update_evaluation(self.session, self.submitter, receipt.id, data)

        # Assert
        self.assertEqual(handoffs.get(self.session, self.submitter, receipt.id).task.revision, updated.task.revision)

    def test_omitted_optional_choices_keep_both_requirements(self):
        # Arrange
        preparation_settings.update(self.session, self.admin, PreparationLimits(
            require_model_validation="optional", require_s3_versioning="optional",
        ))

        # Act
        receipt = self.submit()

        # Assert
        self.assertTrue(receipt.requirements.require_s3_versioning)
        self.assertTrue(receipt.requirements.require_model_validation)

    def test_late_evaluation_files_follow_the_original_versioning_choice(self):
        # Arrange
        preparation_settings.update(self.session, self.admin, PreparationLimits(require_s3_versioning="optional"))
        receipt = self.submit(self.request(require_s3_versioning=False))
        preparation_settings.update(self.session, self.admin, None)
        data = EvaluationUpdate.model_validate({
            "expected_revision": receipt.task.revision, "dataset": {"profile_id": 1, "path": "tests"},
            "baseline": {"profile_id": 1, "path": "answers"}, "acceptance_criteria": "accuracy >= 0.95",
        })
        resolve = self.enterContext(patch.object(handoff_sources, "resolve", side_effect=self.resolved))

        # Act
        handoffs.update_evaluation(self.session, self.submitter, receipt.id, data)

        # Assert
        self.assertEqual([(call.args[1].path, call.kwargs["require_versioning"]) for call in resolve.call_args_list],
                         [("tests", False), ("answers", False)])

    def test_optional_requirements_are_independent_and_survive_settings_changes(self):
        # Arrange
        preparation_settings.update(self.session, self.admin, PreparationLimits(
            require_model_validation="optional", require_s3_versioning="optional",
        ))
        first = self.submit(self.request(require_model_validation=True, require_s3_versioning=False))
        second = self.submit(self.request(revision="2", require_model_validation=False, require_s3_versioning=True))
        # Act
        preparation_settings.update(self.session, self.admin, None)
        first_task = engineering_queue.overview(self.session, self.engineer, first.task.id)
        second_task = engineering_queue.overview(self.session, self.engineer, second.task.id)
        # Assert
        self.assertEqual((first_task.validation_required, first_task.versioning_required), (True, False))
        self.assertEqual((second_task.validation_required, second_task.versioning_required), (False, True))
        self.assertTrue(first_task.actions.claim)
        self.assertTrue(second_task.actions.claim)
        self.assertTrue(preparation_settings.effective(self.session, first.task.id).require_model_validation)
        self.assertFalse(preparation_settings.effective(self.session, second.task.id).require_model_validation)

    def test_legacy_handoff_keeps_old_settings_on_first_admin_change(self):
        # Arrange
        from app.repositories import handoffs as repo
        add = repo.add
        def legacy_add(session, row, recipients):
            row.payload.pop("requirements")
            add(session, row, recipients)
        with patch.object(repo, "add", side_effect=legacy_add):
            receipt = self.submit()
        # Act
        preparation_settings.update(self.session, self.admin, PreparationLimits(require_s3_versioning=False))
        preparation_settings.update(self.session, self.admin, None)
        saved = handoffs.get(self.session, self.submitter, receipt.id)
        # Assert
        self.assertEqual(saved.requirements, receipt.requirements)
        self.assertTrue(saved.requirements.require_s3_versioning)
        self.assertFalse(saved.requirements.require_model_validation)
        self.assertEqual(saved.request_digest, receipt.request_digest)

    def test_api_cannot_relax_required_choices(self):
        # Arrange
        preparation_settings.update(self.session, self.admin, PreparationLimits())
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_session] = lambda: self.session
        app.dependency_overrides[get_claims] = lambda: self.submitter
        # Act
        with TestClient(app) as client:
            responses = [client.post("/api/preparation/handoffs",
                                     json=self.request(**{key: False}).model_dump(mode="json"))
                         for key in ("require_model_validation", "require_s3_versioning")]
        # Assert
        self.assertEqual([r.status_code for r in responses], [400, 400])
        self.assertEqual(self.session.exec(select(HandoffEntity)).all(), [])

    def test_changed_record_label_reuses_source_without_provider_reads(self):
        first = self.submit()
        renamed = self.request(origin={"installation_id": "dev-lab", "record_id": "another-label"})
        with patch.object(handoff_sources, "resolve", side_effect=AssertionError("must reuse captured source")):
            second = handoffs.submit(self.session, self.submitter, renamed)
        self.assertEqual(first.id, second.id)
        self.assertEqual(second.request.origin.record_id, "iris")
        self.assertEqual(len(self.session.exec(select(PreparationTaskEntity)).all()), 1)
        self.assertEqual(len(self.session.exec(select(HandoffNotificationEntity)).all()), 2)

    def test_different_sources_with_same_origin_and_revision_are_distinct(self):
        first = self.submit()
        second = self.submit(self.request(source={"profile_id": 1, "path": "different.onnx"}))
        self.assertNotEqual(first.task.id, second.task.id)

    def test_explicit_versions_and_origin_installations_are_distinct(self):
        first = self.submit(self.request(source={"profile_id": 1, "path": "model.onnx", "version_id": "v1"}))
        second = self.submit(self.request(source={"profile_id": 1, "path": "model.onnx", "version_id": "v2"}))
        other = self.submit(self.request(origin={"installation_id": "other-lab", "record_id": "iris"}))
        self.assertEqual(len({first.task.id, second.task.id, other.task.id}), 3)

    def test_profile_aliases_reuse_captured_source(self):
        first = self.submit()
        original = self.session.get(S3ProfileEntity, 1)
        self.session.add(S3ProfileEntity.model_validate({**original.model_dump(), "id": 2, "name": "alias"}))
        self.session.commit()
        request = self.request(source={"profile_id": 2, "path": "model.onnx"})
        with patch.object(handoff_sources, "resolve", side_effect=AssertionError("must reuse captured source")):
            second = handoffs.submit(self.session, self.submitter, request)
        self.assertEqual(first.id, second.id)

    def test_changed_requirements_conflict_even_with_new_record_label(self):
        self.submit()
        with self.assertRaises(ConflictError):
            self.submit(self.request(
                origin={"installation_id": "dev-lab", "record_id": "another-label"},
                acceptance_criteria="changed",
            ))

    def test_legacy_receipt_is_found_without_rewriting_its_identity(self):
        from app.repositories import handoffs as repository
        from app.services.lineage import digest

        original = repository.add
        legacy_identity = digest({"origin": self.request().origin.model_dump(), "revision": "1"})

        def legacy_add(session, row, recipients):
            row.identity_digest = legacy_identity
            original(session, row, recipients)

        with patch.object(repository, "add", side_effect=legacy_add):
            first = self.submit()
        with patch.object(handoff_sources, "resolve", side_effect=AssertionError("must reuse legacy capture")):
            second = handoffs.submit(self.session, self.submitter, self.request(
                origin={"installation_id": "dev-lab", "record_id": "new-label"},
            ))
        self.assertEqual(first.id, second.id)
        self.assertEqual(self.session.get(HandoffEntity, first.id).identity_digest, legacy_identity)

    def test_handoff_evaluation_gaps_cannot_be_cleared_without_inputs(self):
        receipt = self.submit()
        for actor in (self.admin, self.engineer):
            task = preparation.get_task(self.session, actor, receipt.task.id)
            if actor == self.engineer:
                task = self.claim(task)
            events = preparation.list_events(self.session, actor, task.id)
            with self.assertRaises(ConflictError):
                preparation.resolve_inputs(self.session, actor, task.id, ResolveInputsRequest(
                    expected_revision=task.revision, resolved_inputs=task.missing_inputs, reason="done",
                ))
            self.session.rollback()
            current = handoffs.get(self.session, actor, receipt.id)
            self.assertEqual(current.task.missing_inputs, task.missing_inputs)
            self.assertEqual(current.task.revision, task.revision)
            self.assertEqual(len(preparation.list_events(self.session, actor, task.id)), len(events))

    def test_historical_cleared_flags_still_show_receipt_gaps_in_queue_and_detail(self):
        receipt = self.submit()
        row = self.session.get(PreparationTaskEntity, receipt.task.id)
        row.missing_inputs = []
        self.session.add(row)
        self.session.commit()
        for task in (
            handoffs.get(self.session, self.submitter, receipt.id).task,
            preparation.get_task(self.session, self.engineer, receipt.task.id),
            preparation.list_tasks(self.session, self.engineer)[0],
        ):
            self.assertEqual(set(task.missing_inputs), set(receipt.task.missing_inputs))
            self.assertNotIn("missing_input:evaluation_dataset", task.blocked_reasons)

    def test_mixed_request_notifies_submitter_and_blocks_only_on_other_information(self):
        # Arrange
        receipt = self.submit()
        assigned = self.claim(receipt.task)
        request = InformationRequest(expected_revision=assigned.revision, reason="Review license and test data",
                                     missing_inputs=["license_review", "evaluation_dataset"])

        # Act
        task = preparation.request_information(self.session, self.engineer, assigned.id, request)

        # Assert
        self.assertEqual(task.state, "awaiting_information")
        self.assertIn("missing_input:license_review", task.blocked_reasons)
        self.assertNotIn("missing_input:evaluation_dataset", task.blocked_reasons)
        notice, = handoffs.notifications(self.session, self.submitter, 10, 0)
        self.assertEqual(notice.handoff_id, receipt.id)
        self.assertIn("requested test data", notice.message)

    def test_request_for_evaluation_input_directs_user_to_same_handoff(self):
        # Arrange
        receipt = self.submit()
        assigned = self.claim(receipt.task)
        # Act
        current = preparation.request_information(self.session, self.engineer, receipt.task.id, InformationRequest(
            expected_revision=assigned.revision, missing_inputs=["evaluation_dataset"], reason="need test data",
        ))
        # Assert
        self.assertEqual(current.state, "claimed")
        self.assertTrue(engineering_queue.overview(self.session, self.engineer, current.id).test_data_requested)
        notice = handoffs.notifications(self.session, self.submitter, 10, 0)[0]
        self.assertEqual(notice.handoff_id, receipt.id)
        self.assertIn("requested test data", notice.message)

    def test_supplying_data_clears_the_pending_request(self):
        # Arrange
        receipt = self.submit()
        assigned = self.claim(receipt.task)
        current = preparation.request_information(self.session, self.engineer, assigned.id, InformationRequest(
            expected_revision=assigned.revision, missing_inputs=["evaluation_dataset"], reason="need test data",
        ))
        data = EvaluationUpdate.model_validate({
            "expected_revision": current.revision, "dataset": {"profile_id": 1, "path": "tests"},
            "acceptance_criteria": MANUAL_REVIEW,
        })

        # Act
        with patch.object(handoff_sources, "resolve", side_effect=self.resolved):
            handoffs.update_evaluation(self.session, self.submitter, receipt.id, data)

        # Assert
        overview = engineering_queue.overview(self.session, self.engineer, current.id)
        self.assertFalse(overview.test_data_requested)

    def test_resolving_last_required_input_returns_source_only_task_to_queue(self):
        # Arrange
        receipt = self.submit()
        task = preparation.request_information(self.session, self.admin, receipt.task.id, InformationRequest(
            expected_revision=1, missing_inputs=["license_review"], reason="review license",
        ))

        # Act
        task = preparation.resolve_inputs(self.session, self.admin, task.id, ResolveInputsRequest(
            expected_revision=task.revision, resolved_inputs=["license_review"], reason="reviewed",
        ))

        # Assert
        self.assertEqual(task.state, "queued")
        self.assertNotIn("license_review", task.missing_inputs)
        self.assertEqual(set(task.missing_inputs), set(receipt.task.missing_inputs))

    def test_new_complete_revision_keeps_old_receipt_incomplete(self):
        first = self.submit()
        second = self.submit(self.request(
            revision="2", dataset={"profile_id": 1, "path": "data.csv"},
            baseline={"profile_id": 1, "path": "baseline.json"},
            expected_behavior="correct class", acceptance_criteria="accuracy above 95%",
        ))
        self.assertEqual(second.task.missing_inputs, [])
        self.assertEqual(handoffs.get(self.session, self.submitter, first.id).task.missing_inputs,
                         first.task.missing_inputs)

    def test_submission_persists_exact_source_task_event_and_private_notifications(self):
        receipt = self.submit()
        self.assertEqual(receipt.source.version_id, "version-1")
        self.assertEqual(receipt.source_snapshot.inventory[:7], "sha256:")
        self.assertEqual(receipt.task.assigned_team_id, self.team.id)
        self.assertEqual(len(preparation.list_events(self.session, self.engineer, receipt.task.id)), 1)
        for claims in (self.engineer, self.claims(3)):
            notifications = handoffs.notifications(self.session, claims, 100, 0)
            self.assertEqual(len(notifications), 1)
            self.assertEqual(notifications[0].handoff_id, receipt.id)
            serialized = notifications[0].model_dump_json()
            for private in ("model.onnx", "Prepare Iris", "encrypted", "s3.test.invalid"):
                self.assertNotIn(private, serialized)
        self.assertEqual(handoffs.notifications(self.session, self.submitter, 100, 0), [])

    def test_retry_returns_same_receipt_without_resolving_mutable_sources_again(self):
        first = self.submit()
        with patch.object(handoff_sources, "resolve", side_effect=AssertionError("must reuse receipt")):
            second = handoffs.submit(self.session, self.submitter, self.request())
        self.assertEqual((first.id, first.task.id), (second.id, second.task.id))
        self.assertEqual(len(self.session.exec(select(HandoffEntity)).all()), 1)
        self.assertEqual(len(self.session.exec(select(HandoffNotificationEntity)).all()), 2)

    def test_same_identity_changed_content_conflicts(self):
        self.submit()
        with self.assertRaises(ConflictError):
            self.submit(self.request(acceptance_criteria="different criteria"))
        self.assertEqual(len(self.session.exec(select(PreparationTaskEntity)).all()), 1)

    def test_revision_retains_authorized_predecessor_without_changing_history(self):
        first = self.submit()
        claimed = self.claim(first.task)
        events = preparation.list_events(self.session, self.engineer, first.task.id)
        request = self.request(revision="2", previous_handoff_id=first.id)
        second = self.submit(request)
        self.assertEqual(second.request.previous_handoff_id, first.id)
        self.assertNotEqual(second.task.id, first.task.id)
        self.assertEqual(self.submit(request).id, second.id)
        original = handoffs.get(self.session, self.submitter, first.id)
        self.assertEqual(original.task, claimed)
        self.assertEqual(preparation.list_events(self.session, self.engineer, first.task.id), events)
        with self.assertRaises(ConflictError):
            self.submit(self.request(revision="2"))

    def test_predecessor_requires_access_and_new_revision_in_same_installation(self):
        first = self.submit()
        for changes in (
            {"revision": "1"},
            {"revision": "2", "origin": {"installation_id": "other", "record_id": "iris"}},
        ):
            with self.assertRaises(ConflictError):
                self.submit(self.request(previous_handoff_id=first.id, **changes))
        teams.set_member(self.session, self.admin, self.team.id, 3, active=False)
        with self.assertRaises(ForbiddenError):
            self.submit(self.request(revision="2", previous_handoff_id=first.id), claims=self.claims(3))
        self.assertEqual(len(self.session.exec(select(HandoffEntity)).all()), 1)

    def test_new_revision_creates_new_task(self):
        first, second = self.submit(), self.submit(self.request(revision="2"))
        self.assertNotEqual(first.task.id, second.task.id)

    def test_missing_inputs_block_readiness_but_accept_task(self):
        receipt = self.submit()
        self.assertEqual(
            set(receipt.task.missing_inputs),
            {"evaluation_dataset", "baseline", "acceptance_criteria"},
        )
        self.assertNotIn("missing_input:evaluation_dataset", receipt.task.blocked_reasons)

    def test_complete_inputs_have_no_missing_evaluation_fields(self):
        receipt = self.submit(
            self.request(
                dataset={"profile_id": 1, "path": "data.csv"},
                baseline={"profile_id": 1, "path": "baseline.json"},
                expected_behavior="Correct class",
                acceptance_criteria="Accuracy >= 95%",
            )
        )
        self.assertEqual(receipt.task.missing_inputs, [])
        self.assertIsNotNone(receipt.dataset)
        self.assertIsNotNone(receipt.baseline)

    def test_empty_engineering_group_keeps_visible_blocked_task_without_notifications(self):
        for user in (2, 3):
            teams.set_member(self.session, self.admin, self.team.id, user, active=False)
        receipt = self.submit()
        self.assertIn("no_eligible_engineers", receipt.task.blocked_reasons)
        self.assertEqual(self.session.exec(select(HandoffNotificationEntity)).all(), [])

    def test_notification_failure_rolls_back_receipt_task_and_event(self):
        with patch("app.repositories.handoffs.add", side_effect=RuntimeError("database interrupted")):
            with self.assertRaises(RuntimeError):
                self.submit()
        self.assertEqual(self.session.exec(select(PreparationTaskEntity)).all(), [])
        self.assertEqual(self.session.exec(select(HandoffEntity)).all(), [])
        self.assertIsNotNone(self.submit())

    def test_failure_after_notification_insert_rolls_back_all_rows(self):
        from app.repositories import handoffs as repository

        original = repository.add

        def interrupted(*args):
            original(*args)
            raise RuntimeError("commit interrupted")

        with patch.object(repository, "add", side_effect=interrupted):
            with self.assertRaises(RuntimeError):
                self.submit()
        for entity in (HandoffEntity, HandoffNotificationEntity, PreparationTaskEntity):
            self.assertEqual(self.session.exec(select(entity)).all(), [])

    def test_source_failure_creates_nothing(self):
        with patch.object(handoff_sources, "resolve", side_effect=ForbiddenError("denied")):
            with self.assertRaises(ForbiddenError):
                handoffs.submit(self.session, self.submitter, self.request())
        self.assertEqual(self.session.exec(select(PreparationTaskEntity)).all(), [])

    def test_unavailable_profile_is_denied_before_source_capture(self):
        with self.assertRaises(ForbiddenError):
            self.submit(self.request(source={"profile_id": 999, "path": "private"}))

    def test_viewer_and_delegated_tokens_cannot_submit(self):
        for claims in (self.claims(5), {**self.submitter, "token_use": "workspace_deployment"}):
            with self.assertRaises(ForbiddenError):
                self.submit(claims=claims)

    def test_unrelated_member_cannot_read_receipt_or_retry_it(self):
        receipt = self.submit()
        with self.assertRaises(ForbiddenError):
            handoffs.get(self.session, self.claims(1) | {"email": "user5@test.invalid"}, receipt.id)
        teams.set_member(self.session, self.admin, self.team.id, 3, active=False)
        with self.assertRaises(ForbiddenError):
            handoffs.get(self.session, self.claims(3), receipt.id)
        with self.assertRaises(ForbiddenError):
            self.submit(claims=self.claims(3))

    def test_notifications_are_recipient_scoped_and_mark_read_is_idempotent(self):
        self.submit()
        notification = handoffs.notifications(self.session, self.engineer, 100, 0)[0]
        with self.assertRaises(NotFoundError):
            handoffs.read_notification(self.session, self.submitter, notification.id)
        first = handoffs.read_notification(self.session, self.engineer, notification.id)
        second = handoffs.read_notification(self.session, self.engineer, notification.id)
        self.assertEqual(first.read_at, second.read_at)

    def test_http_contract_and_validation(self):
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_session] = lambda: self.session
        app.dependency_overrides[get_claims] = lambda: self.submitter
        with TestClient(app) as client, patch.object(handoff_sources, "resolve", side_effect=self.resolved):
            response = client.post("/api/preparation/handoffs", json=self.request().model_dump(mode="json"))
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(client.get("/api/preparation/handoffs/" + response.json()["id"]).status_code, 200)
            self.assertEqual(client.post("/api/preparation/handoffs", json={}).status_code, 422)


class SourceTests(HandoffFixture, unittest.TestCase):
    def client(self, version="v1", data=b"model", size=5):
        client = MagicMock()
        client.head_object.return_value = {"VersionId": version, "ContentLength": size}
        client.get_object.return_value = {"VersionId": version, "Body": io.BytesIO(data)}
        return client

    def resolve(self, client, **changes):
        with patch.object(handoff_sources, "build_s3_client", return_value=client):
            return handoff_sources.resolve(self.session, S3Input(profile_id=1, path="model.onnx", **changes))

    def test_measures_sha256_and_pins_resolved_version(self):
        client = self.client()
        result = self.resolve(client)
        self.assertEqual(result.file.digest, "sha256:" + hashlib.sha256(b"model").hexdigest())
        client.get_object.assert_called_once_with(Bucket="models", Key="allowed/model.onnx", VersionId="v1")
        self.assertTrue(client.get_object.return_value["Body"].closed)
        client.close.assert_called_once()

    def test_explicit_version_is_used_in_resolution(self):
        client = self.client()
        self.resolve(client, version_id="v1")
        client.head_object.assert_called_once_with(Bucket="models", Key="allowed/model.onnx", VersionId="v1")

    def test_unversioned_source_fails_without_task(self):
        for version in (None, "null"):
            with self.assertRaises(BadRequestError):
                self.resolve(self.client(version=version))

    def test_unversioned_opt_in_captures_checksum_using_conditional_get(self):
        for version in (None, "null"):
            with self.subTest(version=version):
                # Arrange
                preparation_settings.update(self.session, self.admin, PreparationLimits(require_s3_versioning=False))
                client = self.client(version=version)
                client.head_object.return_value["ETag"] = '"snapshot"'

                # Act
                result = self.resolve(client)

                # Assert
                self.assertIsNone(result.version_id)
                self.assertEqual(result.file.digest, "sha256:" + hashlib.sha256(b"model").hexdigest())
                client.get_object.assert_called_once_with(Bucket="models", Key="allowed/model.onnx",
                                                          IfMatch='"snapshot"')

    def test_unversioned_download_after_reset_requires_original_bytes(self):
        # Arrange
        preparation_settings.update(self.session, self.admin, PreparationLimits(require_s3_versioning=False))
        client = self.client(version=None)
        client.head_object.return_value["ETag"] = '"snapshot"'
        artifact = self.resolve(client)
        preparation_settings.update(self.session, self.admin, None)
        destination = Path(self.enterContext(tempfile.TemporaryDirectory())) / "model"
        self.enterContext(patch.object(handoff_sources, "build_s3_client", return_value=client))

        # Act
        client.get_object.return_value = {"Body": io.BytesIO(b"model")}
        handoff_sources.download(self.session, artifact, destination)

        # Assert
        self.assertEqual(destination.read_bytes(), b"model")
        client.get_object.assert_called_with(Bucket="models", Key="allowed/model.onnx")

    def test_unversioned_download_rejects_changed_or_missing_input(self):
        # Arrange
        preparation_settings.update(self.session, self.admin, PreparationLimits(require_s3_versioning=False))
        client = self.client(version=None)
        client.head_object.return_value["ETag"] = '"snapshot"'
        artifact = self.resolve(client)
        destination = Path(self.enterContext(tempfile.TemporaryDirectory())) / "model"
        self.enterContext(patch.object(handoff_sources, "build_s3_client", return_value=client))

        for response in ({"Body": io.BytesIO(b"other")}, ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")):
            with self.subTest(response=response):
                # Act
                client.get_object.side_effect = [response]
                with self.assertRaises(ConflictError) as error:
                    handoff_sources.download(self.session, artifact, destination)

                # Assert
                self.assertIn("model.onnx changed or disappeared. Submit a new handoff.", str(error.exception))

    def test_unversioned_capture_rejects_overwrite_between_head_and_get(self):
        # Arrange
        preparation_settings.update(self.session, self.admin, PreparationLimits(require_s3_versioning=False))
        client = self.client(version=None)
        client.head_object.return_value["ETag"] = '"snapshot"'
        client.get_object.side_effect = ClientError({"Error": {"Code": "PreconditionFailed"}}, "GetObject")

        # Act
        with self.assertRaises(ConflictError) as error:
            self.resolve(client)

        # Assert
        self.assertIn("changed during capture", str(error.exception))

    def test_explicit_null_version_is_rejected_even_with_unversioned_opt_in(self):
        # Arrange
        preparation_settings.update(self.session, self.admin, PreparationLimits(require_s3_versioning=False))
        client = self.client(version="null")

        # Act
        with self.assertRaises(BadRequestError) as error:
            self.resolve(client, version_id="null")

        # Assert
        self.assertIn("Omit the version ID", str(error.exception))
        client.head_object.assert_not_called()

    def test_checksum_mismatch_and_size_bounds(self):
        for client, changes in [
            (self.client(), {"expected_digest": "sha256:" + "a" * 64}),
            (self.client(size=2), {}),
            (self.client(size=10 * 1024**3 + 1), {}),
        ]:
            with self.assertRaises(BadRequestError):
                self.resolve(client, **changes)

    def test_access_denied_is_sanitized(self):
        client = self.client()
        client.head_object.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "SECRET"}}, "HeadObject"
        )
        with self.assertRaises(ForbiddenError) as context:
            self.resolve(client)
        self.assertNotIn("SECRET", str(context.exception))

    def test_transport_failure_is_sanitized(self):
        client = self.client()
        client.get_object.side_effect = OSError("SECRET")
        with self.assertRaises(BadGatewayError) as context:
            self.resolve(client)
        self.assertNotIn("SECRET", str(context.exception))

    def test_deadline_stops_reading_and_closes_body(self):
        client = self.client()
        with patch.object(handoff_sources.time, "monotonic", side_effect=[0, 3601]):
            with self.assertRaises(BadRequestError):
                self.resolve(client)
        self.assertTrue(client.get_object.return_value["Body"].closed)

    def test_traversal_and_absolute_paths_are_rejected(self):
        for path in ("../private", "/outside", "a/../private", "a\\private"):
            with self.assertRaises(BadRequestError):
                handoff_sources.authorize(self.session, S3Input(profile_id=1, path=path))
