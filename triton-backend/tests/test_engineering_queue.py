"""Engineering read-model authorization and API conflict recovery."""
import copy
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.preparation_api import router
from app.core import installation_policy
from app.core.security import get_claims
from app.db.database import get_session
from app.db.entities import CandidateImportEntity, ServingCandidateEntity
from app.exceptions import ForbiddenError
from app.repositories import preparation as task_records
from app.schemas.handoffs import MANUAL_REVIEW, EvaluationUpdate
from app.schemas.preparation import ReasonRequest, TaskCreate, TaskRevision
from app.services import engineering_queue, handoff_sources, handoffs, preparation
from tests.test_experiment_snapshots import SnapshotFixture
from tests.test_handoffs import HandoffFixture
from tests.test_preparation import PreparationFixture


class EngineeringQueueTests(PreparationFixture, unittest.TestCase):
    def client(self, claims):
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_session] = lambda: self.session
        app.dependency_overrides[get_claims] = lambda: claims
        return self.enterContext(TestClient(app))

    def test_workspace_reason_for_an_admin_viewing_another_engineers_task(self):
        # Arrange
        task = self.claim(self.create())
        # Act
        actions = engineering_queue.overview(self.session, self.admin, task.id).actions
        # Assert
        self.assertFalse(actions.open_workspace)
        self.assertIn("assigned to User 2", actions.workspace_blocked_reason or "")

    def test_assignee_sees_missing_input_reason(self):
        # Arrange
        task = self.claim(self.create(["license_review"]))
        # Act
        actions = engineering_queue.overview(self.session, self.engineer, task.id).actions
        # Assert
        self.assertFalse(actions.open_workspace)
        self.assertIn("required inputs", actions.workspace_blocked_reason or "")

    def test_queue_exposes_current_names_and_incomplete_task_claim(self):
        task = self.create(["test_data"])
        response = self.client(self.engineer).get("/api/preparation-tasks/queue")
        self.assertEqual(response.status_code, 200)
        row = response.json()[0]
        self.assertEqual(row["task"]["id"], str(task.id))
        self.assertEqual(row["submitter_name"], "User 4")
        self.assertEqual(row["team_name"], self.team.name)
        self.assertTrue(row["actions"]["claim"])
        self.assertFalse(row["actions"]["open_workspace"])
        self.assertEqual(row["task"]["missing_inputs"], ["test_data"])

    def test_latest_release_is_visible_even_after_later_task_events(self):
        task = self.create()
        row = task_records.get(self.session, task.id)
        for link in ("old", "new"):
            row.revision += 1
            task_records.add_event(self.session, row, 2, "published", {
                "destination": "Dev", "release_link": f"s3://artifacts/{link}", "validation": "not_tested",
            })
        row.revision += 1
        task_records.add_event(self.session, row, 2, "updated", {})
        self.session.commit()
        release = engineering_queue.overview(self.session, self.engineer, task.id).published_release
        assert release is not None
        self.assertEqual(release.release_link, "s3://artifacts/new")
        summary = engineering_queue.queue(self.session, self.submitter)[0]
        self.assertIsNotNone(summary.last_published_at)
        self.assertEqual(summary.current_release_link, release.release_link)
        self.assertEqual(summary.stage, "Published")
        self.assertTrue(summary.submitted_by_me)
        detail = engineering_queue.overview(self.session, self.submitter, task.id)
        self.assertEqual(detail.stage, summary.stage)
        self.assertEqual(detail.current_release_link, summary.current_release_link)
        self.assertEqual(detail.validation_status, "Not tested")

    def test_first_queue_page_prefers_new_work_over_older_releases(self):
        old = self.create()
        row = task_records.get(self.session, old.id)
        row.revision += 1
        task_records.add_event(self.session, row, 2, "published", {
            "destination": "Dev", "release_link": "s3://artifacts/release", "validation": "not_tested",
        })
        self.session.commit()
        new = self.create()
        first = engineering_queue.queue(self.session, self.submitter, limit=1, view="all")
        self.assertEqual([item.task.id for item in first], [new.id])
        second = engineering_queue.queue(self.session, self.submitter, limit=1, offset=1, view="all")
        self.assertEqual([item.task.id for item in second], [old.id])

    def test_submitter_visibility_does_not_grant_engineer_actions(self):
        task = self.create()
        result = engineering_queue.overview(self.session, self.submitter, task.id)
        self.assertFalse(result.actions.claim)
        self.assertFalse(result.actions.request_information)
        self.assertFalse(result.actions.open_workspace)
        with self.assertRaises(ForbiddenError):
            engineering_queue.overview(self.session, self.claims(5), task.id)
        self.assertEqual(engineering_queue.queue(self.session, self.claims(5)), [])

    def test_stale_claim_returns_conflict_and_overview_shows_winner(self):
        task = self.create(["test_data"])
        client = self.client(self.engineer)
        url = f"/api/preparation-tasks/{task.id}"
        self.claim(task)
        response = client.post(url + "/claim", json={"expected_revision": task.revision})
        self.assertEqual(response.status_code, 409)
        current = client.get(url + "/overview").json()
        self.assertEqual(current["assignee_name"], "User 2")
        self.assertFalse(current["actions"]["claim"])
        self.assertTrue(current["actions"]["release"])
        self.assertEqual(current["task"]["missing_inputs"], ["test_data"])

    def test_retains_every_candidate_without_changing_task_state(self):
        # Arrange
        task = self.create()
        for index in range(2):
            record_id = f"candidate-{index}"
            self.session.add(ServingCandidateEntity(installation_id="fixture", record_id=record_id,
                                                   digest="sha256:" + "a" * 64, payload="{}", inventories="{}"))
            self.session.flush()
            self.session.add(CandidateImportEntity(installation_id="fixture", record_id=record_id,
                candidate_digest="sha256:" + "a" * 64, import_digest="sha256:" + "b" * 64,
                owner_user_id=2, task_id=task.id,
                result={"models": [{"name": "smollm", "versions": ["1"]}]} if index else {}))
        self.session.commit()
        # Act
        result = engineering_queue.overview(self.session, self.engineer, task.id)
        # Assert
        self.assertEqual([item.record_id for item in result.candidates], ["candidate-0", "candidate-1"])
        self.assertEqual(result.candidates[0].models, [])
        self.assertEqual(result.candidates[1].models[0].model_dump(), {"name": "smollm", "versions": ["1"]})
        self.assertEqual(result.task.state, "queued")
        self.assertEqual(preparation.get_task(self.session, self.engineer, task.id).revision, task.revision)

    def test_my_submissions_filter_applies_before_pagination_regardless_of_assignment(self):
        # Arrange
        client = self.client(self.engineer)
        self.claim(self.create())
        submitted = preparation.create_task(self.session, self.engineer, TaskCreate(title="My classifier"))

        # Act
        response = client.get("/api/preparation-tasks/queue", params={"view": "submitted", "limit": 1})

        # Assert
        self.assertEqual(response.status_code, 200)
        self.assertEqual([row["task"]["id"] for row in response.json()], [str(submitted.id)])

    def test_queue_views_filter_assignment_and_cancelled_tasks(self):
        # Arrange
        unassigned = self.create()
        mine = self.claim(self.create())
        other = self.create()
        preparation.claim(self.session, self.claims(3), other.id, TaskRevision(expected_revision=other.revision))
        cancelled = self.create()
        preparation.cancel(self.session, self.admin, cancelled.id,
                           ReasonRequest(expected_revision=cancelled.revision, reason="No longer needed"))
        client = self.client(self.engineer)
        expected = {"all": {str(unassigned.id), str(mine.id), str(other.id)},
                    "mine": {str(mine.id)}, "unassigned": {str(unassigned.id)}}
        for view, ids in expected.items():
            with self.subTest(view=view):
                # Act
                response = client.get("/api/preparation-tasks/queue", params={"view": view})
                # Assert
                self.assertEqual(response.status_code, 200)
                self.assertEqual({row["task"]["id"] for row in response.json()}, ids)

    def test_search_treats_sql_wildcards_literally(self):
        # Arrange
        titles = ["Accuracy 100% ready", "Accuracy 100X ready", "model_name", "modelXname"]
        for title in titles:
            preparation.create_task(self.session, self.submitter, TaskCreate(title=title))
        client = self.client(self.engineer)
        for search, expected in [("100%", titles[:1]), ("model_", titles[2:3]), ("  ACCURACY  ", titles[:2])]:
            with self.subTest(search=search):
                # Act
                response = client.get("/api/preparation-tasks/queue", params={"view": "all", "search": search})
                # Assert
                self.assertEqual(response.status_code, 200)
                self.assertEqual([row["task"]["title"] for row in response.json()], expected)

    def test_filtered_pagination_applies_visibility_before_offset(self):
        # Arrange
        preparation.create_task(self.session, self.engineer, TaskCreate(title="Matching private task"))
        preparation.create_task(self.session, self.submitter, TaskCreate(title="Unrelated task"))
        visible = [preparation.create_task(self.session, self.submitter, TaskCreate(title=f"Matching {n}"))
                   for n in range(3)]
        client = self.client(self.submitter)
        # Act
        pages = [client.get("/api/preparation-tasks/queue", params={
            "view": "unassigned", "search": "Matching", "limit": 1, "offset": offset,
        }) for offset in range(4)]
        # Assert
        self.assertTrue(all(page.status_code == 200 for page in pages))
        self.assertEqual([row["task"]["id"] for page in pages for row in page.json()],
                         [str(task.id) for task in visible])
        self.assertEqual(pages[-1].json(), [])

    def test_production_rejects_queue_and_detail(self):
        task = self.create()
        client = self.client(self.engineer)
        with patch.object(installation_policy, "mode", return_value="production"):
            for path in ("/api/preparation-tasks/queue", f"/api/preparation-tasks/{task.id}/overview"):
                self.assertEqual(client.get(path).status_code, 403)


class HandoffOverviewTests(HandoffFixture, unittest.TestCase):
    def test_revision_picker_lists_only_accessible_handoffs_newest_first(self):
        # Arrange
        first = self.submit()
        second = self.submit(self.request(revision="2", previous_handoff_id=first.id))
        preparation.create_task(self.session, self.submitter, TaskCreate(title="Other Iris task"))

        # Act
        rows = engineering_queue.queue(self.session, self.submitter, view="handoffs", search="iris")
        hidden = engineering_queue.queue(self.session, self.claims(5), view="handoffs")

        # Assert
        self.assertEqual([row.source.handoff_id for row in rows], [second.id, first.id])
        self.assertEqual(hidden, [])

    def test_only_required_inputs_prompt_the_submitter_and_engineers_can_still_claim(self):
        # Arrange
        required = self.submit()
        self.allow_untested_handoffs()
        optional = self.submit(self.request(revision="2", previous_handoff_id=required.id))

        # Act
        submitted = engineering_queue.queue(self.session, self.submitter, view="submitted")
        assigned = engineering_queue.overview(self.session, self.engineer, required.task.id)

        # Assert
        self.assertEqual([item.source.handoff_id for item in submitted], [optional.id, required.id])
        self.assertEqual(submitted[0].source.previous_label, required.request.title)
        self.assertFalse(submitted[0].test_data_needed)
        self.assertFalse(submitted[0].actions.add_test_data)
        self.assertTrue(submitted[1].test_data_needed)
        self.assertTrue(submitted[1].actions.add_test_data)
        self.assertTrue(assigned.test_data_needed)
        self.assertFalse(assigned.actions.add_test_data)
        self.assertTrue(assigned.actions.claim)

    def test_flags_legacy_free_text_criteria(self):
        # Arrange
        self.allow_untested_handoffs()
        receipt = self.submit(self.request(acceptance_criteria="looks fine"))
        # Act
        inputs = engineering_queue.overview(self.session, self.engineer, receipt.task.id).handoff_inputs
        # Assert
        assert inputs is not None
        self.assertTrue(inputs.invalid_criteria)
        self.assertEqual(inputs.acceptance_criteria, "looks fine")

    def test_identical_contents_are_detected_across_different_paths(self):
        # Arrange
        receipt = self.submit(self.request(
            dataset={"profile_id": 1, "path": "input.json"},
            baseline={"profile_id": 1, "path": "answers.json"},
            acceptance_criteria="accuracy >= 0.9",
        ))
        # Act
        result = engineering_queue.overview(self.session, self.engineer, receipt.task.id)
        # Assert
        inputs = result.handoff_inputs
        assert inputs and inputs.dataset and inputs.baseline
        self.assertFalse(inputs.invalid_criteria)
        self.assertTrue(inputs.identical_files)
        self.assertTrue(inputs.test_inputs_provided)
        self.assertEqual(inputs.dataset.model_dump(), {"path": "input.json", "size": 5})
        self.assertEqual(inputs.baseline.path, "answers.json")
        self.assertEqual(inputs.model_files[0].path, "model.onnx")
        self.assertIsNone(result.last_test_state)

    def test_current_engineer_review_supplement_needs_no_baseline(self):
        # Arrange
        receipt = self.submit()
        data = EvaluationUpdate.model_validate({
            "expected_revision": receipt.task.revision, "dataset": {"profile_id": 1, "path": "prompts"},
            "acceptance_criteria": MANUAL_REVIEW,
        })
        with patch.object(handoff_sources, "resolve", side_effect=self.resolved):
            handoffs.update_evaluation(self.session, self.submitter, receipt.id, data)
        # Act
        result = engineering_queue.overview(self.session, self.engineer, receipt.task.id)
        # Assert
        inputs = result.handoff_inputs
        assert inputs and inputs.dataset
        self.assertEqual(inputs.dataset.path, "prompts")
        self.assertFalse(inputs.invalid_criteria)
        self.assertTrue(inputs.manual_review)
        self.assertTrue(inputs.test_inputs_provided)
        self.assertFalse(inputs.identical_files)
        self.assertIsNone(inputs.baseline)


class SnapshotQueueTests(SnapshotFixture, unittest.TestCase):
    def test_captured_experiment_is_linked_without_modifying_the_source(self):
        # Arrange
        receipt = self.finish()
        original = copy.deepcopy(self.source.data)
        # Act
        result = engineering_queue.overview(self.session, self.engineer, receipt.task.id)
        # Assert
        self.assertEqual(result.source.snapshot_id, receipt.id)
        self.assertEqual(result.source.instance_id, receipt.manifest.instance_id)
        self.assertEqual(result.source.models, [model.name for model in receipt.manifest.request.models])
        self.assertTrue(result.task.missing_inputs)
        self.assertTrue(result.actions.claim)
        self.assertFalse(result.actions.open_workspace)
        self.assertEqual(self.source.data, original)

    def test_claimed_snapshot_can_open_workspace_despite_recorded_gaps(self):
        # Arrange
        receipt = self.finish()
        preparation.claim(self.session, self.engineer, receipt.task.id,
                          TaskRevision(expected_revision=receipt.task.revision))
        # Act
        current = engineering_queue.overview(self.session, self.engineer, receipt.task.id)
        # Assert
        self.assertTrue(current.actions.open_workspace)
        self.assertEqual(current.task.missing_inputs, receipt.task.missing_inputs)
