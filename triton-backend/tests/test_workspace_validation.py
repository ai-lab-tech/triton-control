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
from app.core.security import get_claims
from app.db.database import get_session
from app.repositories.operations import VALIDATION_KIND
from app.schemas.preparation import TaskCreate, TaskRevision
from app.services import preparation
from app.services.candidate_validation import execution, workspace
from app.services.candidate_validation.workspace import Evaluation
from app.services.candidates.artifacts import S3ArtifactStore
from app.services.operations import service
from tests.test_candidate_import import CandidateFixture, request
from tests.test_candidate_s3 import MemoryS3
from tests.test_candidate_validation import bound_manifest


class WorkspaceValidationTests(CandidateFixture, unittest.TestCase):
    def test_missing_namespace_explains_whether_publishing_is_blocked(self):
        task = preparation.create_task(self.session, self.admin, TaskCreate(title="Publish iris"))
        self.enterContext(patch.dict(service.adapters, {VALIDATION_KIND: execution.ValidationAdapter()}))
        self.enterContext(patch.object(workspace, "validation_namespace", side_effect=ValueError))
        for required, expected in [(True, "Publishing is blocked"), (False, "optional test")]:
            with self.subTest(required=required), patch.object(
                workspace, "effective", return_value=SimpleNamespace(require_model_validation=required)
            ):
                options, messages = workspace.choices(self.session, self.admin, task.id)
                self.assertEqual(options, {})
                self.assertIn(expected, messages[0])
                if required:
                    self.assertIn("Settings → Model preparation", messages[0])

    def test_missing_handoff_data_identifies_who_can_supply_it(self):
        handoff = SimpleNamespace(payload={"dataset": None, "baseline": None})
        with patch.object(workspace.handoffs, "for_tasks", return_value=[handoff]):
            options, missing = workspace.available(self.session, uuid4(), None)
        self.assertFalse(options)
        self.assertEqual(missing, ["Ask the submitter to add test data and expected outputs to this handoff."])

    def test_current_passing_report_outside_recent_history_is_included_once(self):
        older = SimpleNamespace(id="older", payload_hash="a")
        recent = [SimpleNamespace(id=str(i), payload_hash=str(i)) for i in range(25)]
        rows = [older, recent[0]]
        options = {"sha256:" + row.payload_hash: SimpleNamespace(
            label="profile", candidate="candidate", manifest=bound_manifest()[0]
        ) for row in rows}
        with (
            patch.object(workspace, "choices", return_value=(options, [])),
            patch.object(workspace.attempts, "history", return_value=recent.copy()),
            patch.object(workspace.operations, "latest_validation_results", return_value=rows),
            patch.object(workspace, "passing_evidence", return_value=True),
            patch.object(workspace, "dto", side_effect=lambda row: row),
        ):
            result = workspace.overview(self.session, self.engineer, uuid4())
        self.assertEqual(result["attempts"], [*recent, older])
        self.assertEqual({choice["passingAttempt"] for choice in result["choices"]}, {"older", "0"})

    def test_reopen_duplicate_stale_and_foreign_workspace(self):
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
            criteria=manifest.criteria,
        )
        evaluation = Evaluation.model_validate(profile)
        data = {
            "inputs.json": json.dumps(
                {
                    "evaluator": inputs.evaluator.model_dump(by_alias=True),
                    "claim": inputs.claim,
                    "policy": inputs.policy.model_dump(),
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
        with TestClient(app) as http:
            state = http.get(url).json()
            self.assertEqual(state["missing"], [])
            (choice,) = state["choices"]
            self.assertEqual(choice["candidateDigest"], candidate.candidate_digest)
            self.assertEqual(choice["manifest"]["startup"]["models"], [{"name": "iris", "versions": ["7"]}])
            self.assertIsNone(choice["passingAttempt"])
            headers = {"Idempotency-Key": "same-click"}
            selection = {"identity": choice["identity"]}
            run = http.post(url, json=selection, headers=headers)
            self.assertEqual(run.status_code, 202, run.text)
            self.assertEqual(http.post(url, json=selection, headers=headers).json()["id"], run.json()["id"])
            self.assertEqual(run.json()["result"]["manifestDigest"], choice["identity"])
            self.assertEqual(http.get(url).json()["attempts"], [run.json()])
            changed = json.loads(data["evaluations.json"])
            changed[0]["criteria"][0]["threshold"] = "0.875"
            data["evaluations.json"] = json.dumps(changed)
            if kubeconfig:
                core.delete_namespaced_config_map("validation-defaults", ns)
                core.create_namespaced_config_map(
                    ns, {"metadata": {"name": "validation-defaults"}, "immutable": True, "data": data}
                )
            updated = http.get(url).json()
            self.assertNotEqual(updated["choices"][0]["identity"], choice["identity"])
            self.assertIsNone(updated["choices"][0]["passingAttempt"])
            self.assertEqual(updated["attempts"][0]["id"], run.json()["id"])
            self.assertEqual(http.post(url, json=selection, headers=headers).status_code, 409)
            app.dependency_overrides[get_claims] = lambda: {**self.engineer, "build_task_id": str(uuid4())}
            self.assertEqual(http.get(url).status_code, 403)
            self.assertEqual(http.post(url, json=selection, headers=headers).status_code, 403)
