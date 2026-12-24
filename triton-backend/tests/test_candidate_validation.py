"""Validation execution, runner ownership and exact input binding regressions."""

import io
import json
import os
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from kubernetes.client.rest import ApiException  # type: ignore[import-untyped]
from sqlmodel import Session

from app.api.preparation_api import router
from app.core.canonical import inventory_digest
from app.core.security import get_claims
from app.db.database import get_session
from app.db.entities import OperationEntity, UserEntity
from app.exceptions import ForbiddenError, UnprocessableEntityError
from app.repositories.operations import VALIDATION_KIND, validation_attempts
from app.schemas.materialization import MaterializationPlan, StorageBinding
from app.schemas.operations import OperationRequest
from app.schemas.validation import ValidationManifest
from app.services.candidate_validation import execution
from app.services.candidate_validation.workload import Inputs, perf_evaluator, render
from app.services.operations import OperationService, OperationWorker
from app.services.operations import service as registered_service
from app.services.validation import artifact_subjects, document_digest
from tests.materialization_fixtures import FILES, inventory
from tests.test_preparation import PreparationFixture

FIXTURES = Path(__file__).resolve().parents[2] / "contracts/validation/v1alpha1/fixtures"


def fixture(name):
    return json.loads((FIXTURES / (name + ".json")).read_bytes())


def direct_plan(objects=None):
    files = inventory(objects if objects is not None else {"iris/" + key: body for key, body in FILES.items()})
    return MaterializationPlan.model_validate({
        "materializer_image": None, "source_inventory": files, "prepared_inventory": files,
        "objects": [{"path": entry.path, "version_id": "v1"} for entry in files.files],
    })


def bound_manifest():
    manifest = ValidationManifest.model_validate(fixture("manifest"))
    expected = direct_plan()
    repo = manifest.repository.model_copy(
        update={
            "materializer_image": expected.materializer_image,
            "inventory_digest": inventory_digest(expected.source_inventory),
            "prepared_inventory_digest": inventory_digest(expected.prepared_inventory),
        }
    )
    manifest = manifest.model_copy(update={"repository": repo})
    inputs = Inputs(
        evaluator=manifest.evaluator,
        claim="verified-inputs",
        plan=expected,
        test_secret="test-reader",
        storage=StorageBinding(bucket="synthetic-models", prefix="toy/r1", secret_name="read-only"),
    )
    return manifest, inputs


class ValidationTests(unittest.TestCase):
    def setUp(self):
        image = "example.org/backend@sha256:" + "1" * 64
        self.enterContext(patch.dict(os.environ, TRITON_VALIDATION_BACKEND_IMAGE=image))
        self.manifest, _ = bound_manifest()
        self.core = Mock()
        self.job = NS(metadata=NS(uid="job-uid"))
        self.pod = NS(
            metadata=NS(
                name="runner", uid="pod-uid", owner_references=[NS(kind="Job", uid="job-uid", controller=True)]
            ),
            status=NS(
                phase="Succeeded",
                init_container_statuses=[],
                container_statuses=[
                    NS(
                        name="evaluator",
                        restart_count=0,
                        state=NS(
                            terminated=NS(
                                exit_code=0,
                                started_at=datetime.fromisoformat("2026-01-01T00:00:00+00:00"),
                                finished_at=datetime.fromisoformat("2026-01-01T00:01:00+00:00"),
                            )
                        ),
                    )
                ],
            ),
            spec=NS(
                containers=[NS(image=self.manifest.evaluator.image)],
                init_containers=[NS(name="triton", image=self.manifest.image),
                                 NS(name="check-models", image=execution.verifier_image()),
                                 NS(name="verify-inputs", image=execution.verifier_image())],
            ),
        )
        self.core.list_namespaced_pod.return_value = NS(items=[self.pod])
        self.core.read_namespaced_pod.return_value = self.pod

    def report(self, outcome):
        report = fixture("report-" + outcome)
        report.update(
            manifestDigest=document_digest(self.manifest),
            subjects=artifact_subjects(self.manifest).model_dump(mode="json", by_alias=True),
        )
        return report

    def read(self, report):
        self.core.read_namespaced_pod_log.return_value = io.BytesIO(json.dumps(report).encode())
        return execution.read_result(self.core, self.job, "isolated", self.manifest)

    def test_supported_failed_and_unsupported_reports_keep_distinct_outcomes(self):
        for outcome in ("passed", "failed", "unsupported", "error"):
            with self.subTest(outcome=outcome):
                self.assertEqual(self.read(self.report(outcome)).status, outcome)

    def test_incomplete_metrics_and_different_subject_rejected(self):
        raw = self.report("passed")
        raw["metrics"].pop()
        with self.assertRaises(ValueError):
            self.read(raw)
        raw = self.report("passed")
        raw["manifestDigest"] = "sha256:" + "a" * 64
        with self.assertRaises(ValueError):
            self.read(raw)

    def test_old_report_from_same_subject_is_rejected(self):
        report = self.report("passed")
        report["startedAt"] = "2025-12-31T20:00:00Z"
        with self.assertRaisesRegex(ValueError, "report-outside-runner-lifetime"):
            self.read(report)

    def test_foreign_owner_restarted_candidate_and_replaced_pod_rejected(self):
        self.pod.metadata.owner_references[0].uid = "another-job"
        with self.assertRaises(ValueError):
            self.read(self.report("passed"))
        self.core.read_namespaced_pod_log.assert_not_called()
        self.pod.metadata.owner_references[0].uid = self.job.metadata.uid
        self.pod.status.init_container_statuses.append(NS(restart_count=1))
        with self.assertRaises(ValueError):
            self.read(self.report("passed"))
        self.pod.status.init_container_statuses.clear()
        self.core.read_namespaced_pod.return_value = NS(metadata=NS(uid="replacement"))
        with self.assertRaises(ValueError):
            self.read(self.report("passed"))

    def test_shared_readiness_and_digest_scoped_mounts(self):
        manifest, inputs = bound_manifest()
        config, job = render(manifest, inputs, "candidate", "isolated")
        spec = job["spec"]["template"]["spec"]
        verify, server, check = spec["initContainers"]
        self.assertEqual(check["name"], "check-models")
        self.assertEqual([verify["name"], server["name"]], ["verify-inputs", "triton"])
        self.assertEqual(server["startupProbe"]["exec"], server["readinessProbe"]["exec"])
        self.assertIn("--model-repository=s3://synthetic-models/toy/r1", server["args"])
        self.assertNotIn("/models", json.dumps(spec["volumes"]))
        self.assertIsNone(manifest.repository.materializer_image)
        self.assertTrue(config["immutable"])
        self.assertFalse(spec["automountServiceAccountToken"])
        runner = spec["containers"][0]
        self.assertEqual(runner["image"], manifest.evaluator.image)
        self.assertTrue(all(mount["readOnly"] for mount in runner["volumeMounts"]))
        self.assertNotIn("secret", json.dumps(runner))
        changed = manifest.evaluator.model_copy(update={"version": "another"})
        with self.assertRaises(ValueError):
            render(manifest.model_copy(update={"evaluator": changed}), inputs, "candidate", "isolated")

    def test_only_the_input_check_can_read_expected_answers(self):
        manifest, inputs = bound_manifest()
        inputs = inputs.model_copy(update={"evaluation_keys": {"expected": "handoff/expected"}})
        _, job = render(manifest, inputs, "candidate", "isolated")
        spec = job["spec"]["template"]["spec"]
        verify, server, check = spec["initContainers"]
        self.assertEqual(check["name"], "check-models")
        self.assertIn("test-reader", json.dumps(verify))
        self.assertNotIn("test-reader", json.dumps(server))
        self.assertNotIn("test-reader", json.dumps(spec["containers"]))
        with self.assertRaisesRegex(ValueError, "separate"):
            render(manifest, inputs.model_copy(update={"test_secret": inputs.storage.secret_name}),
                   "candidate", "isolated")

    def test_existing_profile_ignores_obsolete_helper_without_mutating_the_binding(self):
        manifest, inputs = bound_manifest()
        profile = inputs.model_dump(mode="json")
        profile["policy"] = {"image": manifest.image}
        profile["plan"]["materializer_image"] = manifest.image
        direct = Inputs.model_validate(profile)
        _, job = render(manifest, direct, "candidate", "isolated")
        self.assertIsNone(direct.plan.materializer_image)
        self.assertNotIn("policy", direct.model_dump())
        self.assertEqual(profile["plan"]["materializer_image"], manifest.image)
        self.assertNotIn("materialize-models", json.dumps(job))

    def test_rejects_rewrites_or_missing_versions(self):
        manifest, inputs = bound_manifest()
        plan = inputs.plan
        for invalid in (
            plan.model_copy(update={"materializer_image": manifest.image}),
            plan.model_copy(update={"objects": tuple(o.model_copy(update={"version_id": None}) for o in plan.objects)}),
        ):
            with self.assertRaises(ValueError):
                render(manifest, inputs.model_copy(update={"plan": invalid}), "candidate", "isolated")

    def test_review_with_unmeasured_performance_criterion_is_rejected_before_job_creation(self):
        manifest, inputs = bound_manifest()
        manifest = manifest.model_copy(update={
            "expected_outputs": manifest.expected_outputs.model_copy(update={"uri": "builtin/engineer-review"})
        })
        with self.assertRaisesRegex(ValueError, "single human-review criterion"):
            render(manifest, inputs, "candidate", "isolated")

    def test_gpu_measurement_resources_and_pod_identity(self):
        manifest, inputs = bound_manifest()
        evaluator = perf_evaluator()
        resources = manifest.startup.resources_per_replica.model_copy(update={"gpu_count": 1})
        self.manifest = manifest.model_copy(update={
            "evaluator": evaluator, "startup": manifest.startup.model_copy(update={"resources_per_replica": resources}),
        })
        _, job = render(self.manifest, inputs.model_copy(update={"evaluator": evaluator}), "candidate", "isolated")
        measure = next(c for c in job["spec"]["template"]["spec"]["initContainers"] if c["name"] == "measure-gpu")
        for field in ("requests", "limits"):
            self.assertEqual(set(measure["resources"][field]), {"cpu", "memory", "nvidia.com/gpu"})
            self.assertEqual(measure["resources"][field]["nvidia.com/gpu"], "1")
        self.pod.spec.containers[0].image = evaluator.image
        self.pod.spec.init_containers[1].image = execution.verifier_image()
        raw = self.report("passed")
        raw["evaluator"] = evaluator.model_dump(mode="json", by_alias=True)
        for additions in ([], [NS(name="measure-gpu", image="wrong")],
                          [NS(name="measure-gpu", image=evaluator.image), NS(name="extra", image=evaluator.image)]):
            with patch.object(self.pod.spec, "init_containers", [*self.pod.spec.init_containers, *additions]):
                with self.assertRaisesRegex(ValueError, "images differ"):
                    self.read(raw)
        self.pod.spec.init_containers.append(NS(name="measure-gpu", image=evaluator.image))
        self.assertEqual(self.read(raw).status, "passed")

    def test_large_handoff_has_space_for_test_data_and_evaluator(self):
        manifest, inputs = bound_manifest()
        handoff_size = 12 * 1024**3
        inputs = inputs.model_copy(update={"handoff_input_bytes": handoff_size})
        _, job = render(manifest, inputs, "candidate", "isolated")
        spec = job["spec"]["template"]["spec"]
        verified = next(v for v in spec["volumes"] if v["name"] == "verified")
        stage = next(c for c in spec["initContainers"] if c["name"] == "verify-inputs")
        limit = int(verified["emptyDir"]["sizeLimit"])
        self.assertGreater(limit, handoff_size)
        self.assertIn({"name": "VERIFIED_BYTES", "value": str(limit)}, stage["env"])

    def test_lost_create_response_recovers_only_the_suspended_job_and_retains_uid(self):
        manifest, inputs = bound_manifest()
        row = OperationEntity(
            id=uuid4().hex,
            target=str(uuid4()),
            result={"namespace": "isolated"},
            payload=manifest.model_dump(mode="json", by_alias=True),
        )
        core, batch, ctx = Mock(), Mock(), Mock()
        core.read_namespaced_config_map.return_value = NS(
            immutable=True, metadata=NS(uid="binding", name="validation-inputs-" + row.target.replace("-", "")),
            data={"inputs.json": inputs.model_dump_json()}
        )
        batch.read_namespaced_job.side_effect = ApiException(status=404)
        row.result = execution.reconcile(row, ctx, core, batch).result
        batch.create_namespaced_job.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            execution.reconcile(row, ctx, core, batch)
        body = batch.create_namespaced_job.call_args.args[1]
        batch.read_namespaced_job.side_effect = None
        job = NS(metadata=NS(uid="owned", annotations=body["metadata"]["annotations"]), spec=NS(suspend=True))
        batch.read_namespaced_job.return_value = job
        row.result = execution.reconcile(row, ctx, core, batch).result
        self.assertEqual(row.result["jobUID"], "owned")
        batch.create_namespaced_job.assert_called_once()
        job.metadata.uid = "replaced"
        self.assertEqual(execution.reconcile(row, ctx, core, batch).state, "failed")
        batch.delete_namespaced_job.assert_not_called()


    def test_gpu_capacity_rejection_at_job_creation_is_terminal(self):
        manifest, inputs = bound_manifest()
        row = OperationEntity(id=uuid4().hex, target=str(uuid4()), result={"namespace": "isolated"},
                              payload=manifest.model_dump(mode="json", by_alias=True))
        self.core.read_namespaced_config_map.return_value = NS(
            immutable=True, metadata=NS(uid="binding", name="validation-inputs"),
            data={"inputs.json": inputs.model_dump_json()},
        )
        batch = Mock()
        batch.read_namespaced_job.side_effect = ApiException(status=404)
        row.result = execution.reconcile(row, Mock(), self.core, batch).result
        rejection = ApiException(status=403)
        rejection.body = json.dumps({"message": "Admission denied: insufficient GPU capacity"})
        batch.create_namespaced_job.side_effect = rejection
        outcome = execution.reconcile(row, Mock(), self.core, batch)
        self.assertEqual(outcome.state, "failed")
        self.assertNotIn("jobUID", outcome.result)
        self.assertEqual(outcome.message, "Your job could not start because there is insufficient GPU capacity. "
                         "Try again later.")

    def test_owned_gpu_job_waits_and_clears_message_on_next_observation(self):
        payload = self.manifest.model_dump(mode="json", by_alias=True)
        payload["startup"]["resourcesPerReplica"]["gpuCount"] = 2
        payload["supportedTargets"][0].update(gpuCount=2, gpuModel="fixture", driverVersion="1", cudaVersion="1")
        row = OperationEntity(id=uuid4().hex, target=str(uuid4()), payload=payload,
                              result={"namespace": "isolated", "jobUID": self.job.metadata.uid})
        self.job.metadata.annotations = {execution.OWNER: row.id}
        self.job.spec, self.job.status = NS(suspend=False), NS(conditions=[])
        batch = Mock()
        batch.read_namespaced_job.return_value = self.job
        pod = {"spec": {"containers": [{"resources": {"limits": {"nvidia.com/gpu": "2"}}}]},
               "status": {"phase": "Pending", "conditions": [{"type": "PodScheduled", "status": "False",
                          "reason": "Unschedulable", "message": "1 Insufficient nvidia.com/gpu"}]}}
        with patch.object(self.core.list_namespaced_pod.return_value, "items", []):
            self.core.list_namespaced_event.return_value.items = [NS(
                reason="FailedCreate", series=None, last_timestamp=1,
                message="exceeded quota: team, limited: requests.nvidia.com/gpu=1",
            )]
            outcome = execution.reconcile(row, Mock(), self.core, batch)
            self.assertEqual(outcome.state, "pending")
            self.assertIn("GPU quota", outcome.message)
            self.core.list_namespaced_event.assert_called_once_with(
                "isolated", field_selector=f"involvedObject.uid={self.job.metadata.uid}", _request_timeout=5,
            )
        self.core.api_client.sanitize_for_serialization.return_value = pod
        outcome = execution.reconcile(row, Mock(), self.core, batch)
        self.assertEqual(outcome.state, "pending")
        self.assertIn("needs 2 GPUs", outcome.message)
        pod["status"]["phase"] = "Running"
        self.assertEqual(execution.reconcile(row, Mock(), self.core, batch).message, "")
        batch.create_namespaced_job.assert_not_called()

    def test_completed_job_with_missing_evaluator_logs_cannot_publish_a_report(self):
        # Arrange
        row = OperationEntity(
            id=uuid4().hex, target=str(uuid4()), payload=self.manifest.model_dump(mode="json", by_alias=True),
            result={"namespace": "isolated", "jobUID": self.job.metadata.uid},
        )
        self.job.metadata.annotations = {execution.OWNER: row.id}
        self.job.spec = NS(suspend=False)
        self.job.status = NS(conditions=[NS(type="Complete", status="True")])
        batch = Mock()
        batch.read_namespaced_job.return_value = self.job
        self.core.read_namespaced_pod_log.side_effect = ApiException(status=404)

        # Act
        with self.assertRaisesRegex(execution.MetadataError, "completed-runner-evidence-missing"):
            execution.reconcile(row, Mock(), self.core, batch)

        # Assert
        batch.delete_namespaced_job.assert_not_called()

    def test_cleanup_observes_completion_when_the_owned_job_disappears_before_delete(self):
        # Arrange
        row = OperationEntity(
            id=uuid4().hex, target=str(uuid4()), payload=self.manifest.model_dump(mode="json", by_alias=True),
            result={"namespace": "isolated", "jobUID": "owned", "finishedState": "succeeded", "outcome": "passed"},
        )
        batch = Mock()
        batch.read_namespaced_job.return_value = NS(metadata=NS(uid="owned", annotations={execution.OWNER: row.id}))
        batch.delete_namespaced_job.side_effect = ApiException(status=404)

        # Act
        result = execution.reconcile(row, Mock(), self.core, batch)

        # Assert
        self.assertEqual(result.state, "succeeded")
        self.assertEqual(result.result, row.result)
        self.assertEqual(batch.delete_namespaced_job.call_args.kwargs["body"]["preconditions"], {"uid": "owned"})


class ValidationAccessTests(PreparationFixture, unittest.TestCase):
    def test_submission_rejects_the_application_namespace_before_reserving_work(self):
        # Arrange
        task = self.claim(self.create())
        service = OperationService()
        service.register(VALIDATION_KIND, execution.ValidationAdapter())
        request = OperationRequest(kind=VALIDATION_KIND, target=str(task.id), payload=fixture("manifest"))

        # Act
        with patch.dict(os.environ, POD_NAMESPACE="control", TRITON_VALIDATION_NAMESPACE="control"):
            with self.assertRaises(UnprocessableEntityError):
                service.submit(self.session, self.engineer, request, "unsafe-namespace")

        # Assert
        self.assertEqual(validation_attempts(self.session, task.id, 10, 0), [])

    def test_only_assignee_can_submit_and_failed_attempt_cannot_be_overwritten(self):
        if self.engine.dialect.name == "sqlite":
            self.enterContext(patch("app.repositories.operations.now", lambda _: datetime.utcnow()))
        task = self.claim(self.create())
        service = OperationService()
        service.register(VALIDATION_KIND, execution.ValidationAdapter())
        request = OperationRequest(kind=VALIDATION_KIND, target=str(task.id), payload=fixture("manifest"))
        with patch.dict(os.environ, TRITON_VALIDATION_NAMESPACE="isolated"):
            with self.assertRaises(ForbiddenError):
                service.submit(self.session, self.claims(3), request, "validation")
            accepted = service.submit(self.session, self.engineer, request, "validation")
            row = self.session.get(OperationEntity, accepted.id)
            row.state, row.result = "failed", {"outcome": "failed"}
            self.session.commit()
            with self.assertRaises(UnprocessableEntityError):
                service.retry(self.session, self.engineer, row.id)
            self.assertEqual(service.read(self.session, self.engineer, accepted.id).result, {"outcome": "failed"})
            another = service.submit(self.session, self.engineer, request, "validation-2")
            self.assertNotEqual(another.id, accepted.id)

    def test_task_api_returns_status_url_and_authorized_history(self):
        if self.engine.dialect.name == "sqlite":
            self.enterContext(patch("app.repositories.operations.now", lambda _: datetime.utcnow()))
        task = self.claim(self.create())
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_session] = lambda: self.session
        app.dependency_overrides[get_claims] = lambda: self.engineer
        url = f"/api/preparation-tasks/{task.id}/validations"
        self.enterContext(patch.dict(registered_service.adapters, {VALIDATION_KIND: execution.ValidationAdapter()}))
        self.enterContext(patch.dict(os.environ, TRITON_VALIDATION_NAMESPACE="isolated"))
        with TestClient(app) as http:
            response = http.post(url, json=fixture("manifest"), headers={"Idempotency-Key": "new-run"})
            self.assertEqual(response.status_code, 202, response.text)
            self.assertEqual(response.headers["Location"], response.json()["status_url"])
            self.assertEqual(http.get(url).json(), [response.json()])
            app.dependency_overrides[get_claims] = lambda: self.claims(3)
            self.assertEqual(http.get(url).status_code, 403)

    def test_admin_cancellation_completes_after_submitter_deactivation(self):
        if self.engine.dialect.name == "sqlite":
            self.enterContext(patch("app.repositories.operations.now", lambda _: datetime.utcnow()))
        self.enterContext(patch.dict(os.environ, TRITON_VALIDATION_NAMESPACE="isolated"))
        service = OperationService()
        service.register(VALIDATION_KIND, execution.ValidationAdapter())
        task = self.claim(self.create())
        request = OperationRequest(kind=VALIDATION_KIND, target=str(task.id), payload=fixture("manifest"))
        run = service.submit(self.session, self.engineer, request, "cancelled-before-launch")
        self.session.get(UserEntity, 2).is_active = False
        self.session.commit()
        service.cancel(self.session, self.admin, run.id)
        with patch.object(execution, "api_client", side_effect=AssertionError("nothing to remove")):
            self.assertTrue(OperationWorker(service, lambda: Session(self.engine)).run_once())
        self.assertEqual(service.read(self.session, self.admin, run.id).state, "cancelled")
