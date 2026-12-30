"""Task validation admission with retained candidates, including real Minikube binding discovery."""

import json
import os
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from kubernetes import client, config  # type: ignore[import-untyped]

from app.api.preparation_api import router
from app.core.canonical import digest
from app.core.security import get_claims
from app.db.database import get_session
from app.db.entities import OperationEntity
from app.exceptions import ConflictError, ForbiddenError
from app.repositories.operations import VALIDATION_KIND
from app.schemas.preparation import TaskCreate, TaskRevision
from app.schemas.validation import Criterion, ValidationReport
from app.services import preparation
from app.services.candidate_validation import execution, options_resolver, workspace
from app.services.candidate_validation.workspace import Evaluation
from app.services.candidates.artifacts import S3ArtifactStore
from app.services.operations import service
from app.services.validation import artifact_subjects, document_digest
from tests.test_candidate_import import CandidateFixture, request
from tests.test_candidate_s3 import MemoryS3
from tests.test_candidate_validation import bound_manifest, fixture


class WorkspaceValidationTests(CandidateFixture, unittest.TestCase):
    def missing_namespace(self, required):
        task = preparation.create_task(self.session, self.admin, TaskCreate(title="Publish iris"))
        self.enterContext(patch.dict(service.adapters, {VALIDATION_KIND: execution.ValidationAdapter()}))
        self.enterContext(patch.object(workspace, "validation_namespace", side_effect=ValueError))
        policy = SimpleNamespace(require_model_validation=required)
        self.enterContext(patch.object(workspace, "effective", return_value=policy))
        return task

    def test_missing_required_namespace_blocks_publishing(self):
        # Arrange
        task = self.missing_namespace(True)
        # Act
        options, messages = workspace.choices(self.session, self.admin, task.id)
        # Assert
        self.assertEqual(options, {})
        self.assertIn("Publishing is blocked", messages[0])
        self.assertIn("Settings → Model preparation", messages[0])

    def test_missing_optional_namespace_explains_manual_test_setup(self):
        # Arrange
        task = self.missing_namespace(False)
        # Act
        options, messages = workspace.choices(self.session, self.admin, task.id)
        # Assert
        self.assertEqual(options, {})
        self.assertIn("optional test", messages[0])

    def test_missing_handoff_data_identifies_who_can_supply_it(self):
        # Arrange
        handoff = SimpleNamespace(payload={"dataset": None, "baseline": None})
        with patch.object(options_resolver.handoffs, "for_tasks", return_value=[handoff]):
            # Act
            options, missing = workspace.available(self.session, uuid4(), None)
        # Assert
        self.assertFalse(options)
        self.assertEqual(missing, ["Ask the submitter to add test data and expected outputs to this handoff."])

    def test_current_passing_report_outside_recent_history_is_included_once(self):
        # Arrange
        older = SimpleNamespace(id="older", payload_hash="a")
        recent = [SimpleNamespace(id=str(i), payload_hash=str(i)) for i in range(25)]
        rows = [older, recent[0]]
        options = {
            "sha256:" + row.payload_hash: SimpleNamespace(
                label="profile", candidate="candidate", manifest=bound_manifest()[0]
            )
            for row in rows
        }
        with (
            patch.object(workspace, "choices", return_value=(options, [])),
            patch.object(workspace.attempts, "history", return_value=recent.copy()),
            patch.object(workspace.operations, "latest_validation_results", return_value=rows),
            patch.object(workspace, "passing_evidence", return_value=True),
            patch.object(workspace, "dto", side_effect=lambda row: row),
        ):
            # Act
            result = workspace.overview(self.session, self.engineer, uuid4())
        # Assert
        self.assertEqual(result["attempts"], [*recent, older])
        self.assertEqual({choice["passingAttempt"] for choice in result["choices"]}, {"older", "0"})

    def pending_review(self, passed=True, examples=None):
        manifest, inputs = bound_manifest()
        criterion = Criterion(
            metric="human-review", category="correctness", unit="decision", operator="eq", threshold="1"
        )
        manifest = manifest.model_copy(
            update={
                "criteria": (criterion,),
                "expected_outputs": manifest.expected_outputs.model_copy(update={"uri": "builtin/engineer-review"}),
            }
        )
        identity = document_digest(manifest)
        option = workspace.Option("Review", "model", manifest, inputs)
        task = preparation.create_task(self.session, self.admin, TaskCreate(title="Review response"))
        task = preparation.claim(self.session, self.engineer, task.id, TaskRevision(expected_revision=1))
        examples = examples or [{"input": {"prompt": ["Hello"]}, "answer": {"text": "Hi"}}]
        raw = fixture("report-passed")
        raw.update(
            manifestDigest=identity,
            subjects=artifact_subjects(manifest),
            metrics=[],
            status="awaiting_review",
            engineerReview={"responseDigest": digest(examples)},
        )
        report = ValidationReport.model_validate(raw)
        self.enterContext(patch.object(workspace, "choices", return_value=({identity: option}, [])))
        key = self.root / "key"
        key.write_text(os.urandom(32).hex())
        self.enterContext(patch.dict(os.environ, TRITON_VALIDATION_SIGNING_KEY_FILE=str(key)))
        row = OperationEntity(
            id=uuid4().hex,
            actor_id=2,
            kind=VALIDATION_KIND,
            target=str(task.id),
            idempotency_key=uuid4().hex,
            payload_hash=identity[7:],
            payload={},
            state="succeeded",
            result={
                "manifestDigest": identity,
                "reportDigest": document_digest(report),
                "report": report.model_dump(mode="json", by_alias=True),
                "reviewExamples": examples,
            },
        )
        self.session.add(row)
        self.session.commit()
        self.session.refresh(row)
        decision = workspace.ReviewDecision(identity=identity, response_digest=digest(examples), passed=passed)
        return task.id, row, option, decision

    def multiple_answers(self):
        return self.pending_review(examples=[
            {"input": {"prompt": ["Capital of France?"]}, "answer": {"text": "Paris"}},
            {"input": {"prompt": ["Name the French capital."]}, "answer": {"text": "It is Paris."}},
            {"input": {"prompt": ["Capital of Italy?"]}, "answer": {"text": "Rome"}},
        ])

    def test_review_retains_reasons_and_blocks_publication_for_one_rejection(self):
        # Arrange
        task, row, option, decision = self.multiple_answers()
        answers = [{"passed": True}, {"passed": False, "comment": "  Missing context  "}, {"passed": True}]
        review = workspace.ReviewDecision(**{**decision.model_dump(), "passed": False, "answers": answers})
        # Act
        result = workspace.decide(self.session, self.engineer, task, row.id, review)
        retry = workspace.decide(self.session, self.engineer, task, row.id, review)
        # Assert
        self.assertEqual(retry, result)
        self.assertEqual(result.result["answerDecisions"][1], {"passed": False, "comment": "Missing context"})
        self.assertNotIn("answerDecisions", result.result["report"])
        self.assertFalse(workspace.passing_evidence(option, result))
        review.answers[1].comment = "Changed"
        with self.assertRaises(ConflictError):
            workspace.decide(self.session, self.engineer, task, row.id, review)

    def test_equivalent_answers_can_pass_after_individual_review(self):
        # Arrange
        task, row, option, decision = self.multiple_answers()
        review = workspace.ReviewDecision(**{**decision.model_dump(), "answers": [{"passed": True}] * 3})
        # Act
        result = workspace.decide(self.session, self.engineer, task, row.id, review)
        # Assert
        self.assertEqual(len(result.result["answerDecisions"]), 3)
        self.assertTrue(workspace.passing_evidence(option, result))

    def test_incomplete_or_inconsistent_reviews_do_not_modify_the_run(self):
        # Arrange
        task, row, _, decision = self.multiple_answers()
        yes = {"passed": True}
        for passed, answers in [
            (True, []), (True, [yes]), (True, [yes] * 4),
            (True, [yes, yes, {"passed": False, "comment": "Incorrect"}]),
            (False, [yes, yes, {"passed": False, "comment": "  "}]),
            (False, [yes] * 3),
        ]:
            with self.subTest(passed=passed, answers=answers):
                review = workspace.ReviewDecision(**{**decision.model_dump(), "passed": passed, "answers": answers})
                # Act
                with self.assertRaises(ConflictError):
                    workspace.decide(self.session, self.engineer, task, row.id, review)
                # Assert
                self.assertEqual(row.result["report"]["status"], "awaiting_review")
                self.assertNotIn("answerDecisions", row.result)

    def test_pending_review_is_not_passing_evidence(self):
        # Arrange
        _, row, option, _ = self.pending_review()
        # Act
        passing = workspace.passing_evidence(option, workspace.dto(row))
        # Assert
        self.assertFalse(passing)

    def test_only_assignee_can_review_answers(self):
        # Arrange
        task, row, _, decision = self.pending_review()
        # Act
        with self.assertRaises(ForbiddenError):
            workspace.decide(self.session, self.admin, task, row.id, decision)
        # Assert
        self.assertEqual(row.result["report"]["status"], "awaiting_review")

    def test_missing_signing_key_keeps_review_open(self):
        # Arrange
        task, row, _, decision = self.pending_review()
        self.enterContext(patch.dict(os.environ, TRITON_VALIDATION_SIGNING_KEY_FILE=""))
        # Act
        with self.assertRaises(ConflictError) as failure:
            workspace.decide(self.session, self.engineer, task, row.id, decision)
        # Assert
        self.assertIn("signing key", failure.exception.detail)
        self.session.refresh(row)
        self.assertEqual(row.result["report"]["status"], "awaiting_review")

    def test_accepted_answers_unlock_publication(self):
        # Arrange
        task, row, option, decision = self.pending_review()
        # Act
        result = workspace.decide(self.session, self.engineer, task, row.id, decision)
        # Assert
        self.assertTrue(workspace.passing_evidence(option, result))
        self.assertIn("signature", result.result)
        self.assertEqual(result.result["report"]["engineerReview"]["reviewerId"], 2)

    def test_rejected_answers_remain_unpublishable(self):
        # Arrange
        task, row, option, decision = self.pending_review(False)
        # Act
        result = workspace.decide(self.session, self.engineer, task, row.id, decision)
        # Assert
        self.assertFalse(workspace.passing_evidence(option, result))
        self.assertNotIn("signature", result.result)
        self.assertEqual(result.result["report"]["engineerReview"]["reviewerId"], 2)

    def test_retry_repairs_missing_review_attestation(self):
        # Arrange
        task, row, _, decision = self.pending_review()
        initial = workspace.decide(self.session, self.engineer, task, row.id, decision)
        row.result = {k: v for k, v in row.result.items() if k not in {"envelope", "signature"}}
        self.session.add(row)
        self.session.commit()
        # Act
        retry = workspace.decide(self.session, self.engineer, task, row.id, decision)
        # Assert
        self.assertEqual(retry, initial)

    def test_repeating_a_rejection_is_idempotent(self):
        # Arrange
        task, row, _, decision = self.pending_review(False)
        initial = workspace.decide(self.session, self.engineer, task, row.id, decision)
        # Act
        retry = workspace.decide(self.session, self.engineer, task, row.id, decision)
        # Assert
        self.assertEqual(retry, initial)

    def test_previous_decision_cannot_be_reversed(self):
        # Arrange
        task, row, _, decision = self.pending_review()
        workspace.decide(self.session, self.engineer, task, row.id, decision)
        # Act
        with self.assertRaises(ConflictError):
            workspace.decide(self.session, self.engineer, task, row.id, decision.model_copy(update={"passed": False}))
        # Assert
        self.assertEqual(row.result["report"]["status"], "passed")

    def validation_api(self):
        task = preparation.create_task(self.session, self.admin, TaskCreate(title="Validate iris"))
        task = preparation.claim(self.session, self.engineer, task.id, TaskRevision(expected_revision=1))
        (self.source / "iris" / "1").rename(self.source / "iris" / "7")
        candidate = self.do_import(
            request(task_id=task.id, expected_task_revision=task.revision),
            store=S3ArtifactStore(MemoryS3(), "training"),
        )
        manifest, inputs = bound_manifest()
        profile = dict(
            label="Iris correctness",
            image=manifest.image,
            dataset=manifest.dataset,
            expected=manifest.expected_outputs,
            resources=manifest.startup.resources_per_replica,
            targets=manifest.supported_targets,
            criteria=manifest.criteria[:1],
        )
        evaluation = Evaluation.model_validate(profile)
        data = {
            "inputs.json": json.dumps(
                {
                    "claim": inputs.claim,
                    "test_secret": inputs.test_secret,
                    "storage": {"bucket": "training", "prefix": "candidate-imports", "secret_name": "readonly"},
                }
            ),
            "evaluations.json": "[" + evaluation.model_dump_json(by_alias=True) + "]",
        }
        ns = "tc94-api-" + uuid4().hex[:10]
        kubeconfig = os.getenv("MATERIALIZER_TEST_KUBECONFIG")
        if kubeconfig:
            config.load_kube_config(config_file=kubeconfig)
            api = self.enterContext(client.ApiClient())
            core = client.CoreV1Api(api)
            core.create_namespace({"metadata": {"name": ns}})
            self.addCleanup(core.delete_namespace, ns)
            core.create_namespaced_config_map(
                ns, {"metadata": {"name": "validation-defaults"}, "immutable": True, "data": data}
            )
            self.enterContext(patch.dict(os.environ, KUBERNETES_KUBECONFIG_PATH=kubeconfig))
        else:
            binding = SimpleNamespace(metadata=SimpleNamespace(name="validation-defaults"), immutable=True, data=data)
            self.enterContext(patch("app.services.candidate_validation.workspace.api_client"))
            self.enterContext(
                patch("app.services.candidate_validation.workspace.approved_binding", return_value=binding)
            )
        self.enterContext(patch.dict(os.environ, TRITON_VALIDATION_NAMESPACE=ns))
        self.enterContext(patch.dict(service.adapters, {VALIDATION_KIND: execution.ValidationAdapter()}))
        self.enterContext(patch("app.repositories.operations.now", lambda _: datetime.utcnow()))
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_session] = lambda: self.session
        app.dependency_overrides[get_claims] = lambda: self.engineer
        url = f"/api/preparation-tasks/{task.id}/workspace-validation"

        def change_criteria():
            changed = json.loads(data["evaluations.json"])
            changed[0]["criteria"][0]["threshold"] = "0.875"
            data["evaluations.json"] = json.dumps(changed)
            if kubeconfig:
                core.delete_namespaced_config_map("validation-defaults", ns)
                core.create_namespaced_config_map(
                    ns, {"metadata": {"name": "validation-defaults"}, "immutable": True, "data": data}
                )

        return SimpleNamespace(
            http=self.enterContext(TestClient(app)), app=app, url=url, candidate=candidate,
            change_criteria=change_criteria, headers={"Idempotency-Key": "same-click"},
        )

    def test_choices_expose_retained_candidate_and_versions(self):
        # Arrange
        api = self.validation_api()
        # Act
        state = api.http.get(api.url).json()
        # Assert
        self.assertEqual(state["missing"], [])
        choice, = state["choices"]
        self.assertEqual(choice["manifest"]["evaluator"]["name"], "perf-analyzer")
        self.assertEqual(choice["candidateDigest"], api.candidate.candidate_digest)
        self.assertEqual(choice["manifest"]["startup"]["models"], [{"name": "iris", "versions": ["7"]}])
        self.assertIsNone(choice["passingAttempt"])

    def test_submit_selects_exact_manifest(self):
        # Arrange
        api = self.validation_api()
        selection = {"identity": api.http.get(api.url).json()["choices"][0]["identity"]}
        # Act
        response = api.http.post(api.url, json=selection, headers=api.headers)
        # Assert
        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(response.json()["result"]["manifestDigest"], selection["identity"])

    def test_duplicate_submission_reopens_same_attempt(self):
        # Arrange
        api = self.validation_api()
        selection = {"identity": api.http.get(api.url).json()["choices"][0]["identity"]}
        run = api.http.post(api.url, json=selection, headers=api.headers).json()
        # Act
        duplicate = api.http.post(api.url, json=selection, headers=api.headers)
        # Assert
        self.assertEqual(duplicate.status_code, 202)
        self.assertEqual(duplicate.json()["id"], run["id"])
        self.assertEqual(api.http.get(api.url).json()["attempts"], [run])

    def test_resource_update_revises_selected_manifest(self):
        # Arrange
        api = self.validation_api()
        choice = api.http.get(api.url).json()["choices"][0]
        quotas = choice["manifest"]["startup"]["resourcesPerReplica"]
        quotas["limits"]["memory"] = "33Gi"
        # Act
        changed = api.http.put(api.url, json={"identity": choice["identity"], "resources": quotas})
        # Assert
        self.assertEqual(changed.status_code, 200, changed.text)
        revised = api.http.get(api.url).json()["choices"][0]
        self.assertEqual(revised["identity"], changed.json()["identity"])
        self.assertNotEqual(revised["identity"], choice["identity"])
        self.assertEqual(revised["manifest"]["startup"]["resourcesPerReplica"], quotas)
        self.assertIsNone(revised["passingAttempt"])

    def test_changed_criteria_keep_history_under_a_new_identity(self):
        # Arrange
        api = self.validation_api()
        selection = {"identity": api.http.get(api.url).json()["choices"][0]["identity"]}
        run = api.http.post(api.url, json=selection, headers=api.headers).json()
        api.change_criteria()
        # Act
        updated = api.http.get(api.url).json()
        # Assert
        self.assertNotEqual(updated["choices"][0]["identity"], selection["identity"])
        self.assertIsNone(updated["choices"][0]["passingAttempt"])
        self.assertEqual(updated["attempts"][0]["id"], run["id"])

    def test_changed_criteria_reject_stale_submission(self):
        # Arrange
        api = self.validation_api()
        selection = {"identity": api.http.get(api.url).json()["choices"][0]["identity"]}
        api.change_criteria()
        # Act
        response = api.http.post(api.url, json=selection, headers=api.headers)
        # Assert
        self.assertEqual(response.status_code, 409)

    def test_foreign_workspace_cannot_read_validation_choices(self):
        # Arrange
        api = self.validation_api()
        api.app.dependency_overrides[get_claims] = lambda: {**self.engineer, "build_task_id": str(uuid4())}
        # Act
        response = api.http.get(api.url)
        # Assert
        self.assertEqual(response.status_code, 403)

    def test_foreign_workspace_cannot_submit_validation(self):
        # Arrange
        api = self.validation_api()
        selection = {"identity": api.http.get(api.url).json()["choices"][0]["identity"]}
        api.app.dependency_overrides[get_claims] = lambda: {**self.engineer, "build_task_id": str(uuid4())}
        # Act
        response = api.http.post(api.url, json=selection, headers=api.headers)
        # Assert
        self.assertEqual(response.status_code, 403)
