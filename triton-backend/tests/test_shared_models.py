"""Community shared-model admission through the production API."""

import base64
import hashlib
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.exceptions import ConflictError
from app.repositories import community_serving as store
from app.schemas.serving_metadata import Resources
from app.services import model_import
from app.services.publication.errors import PublicationError
from app.services.serving import executor, model_sets, shared_inputs, shared_workload, worker
from tests import test_community_serving as community

PATH = "/api/models/targets/"
CHANGE = {"name": "iris", "revision": 1, "releases": [community.SECOND]}


class DirectStorageTests(unittest.TestCase):
    def setUp(self):
        storage = Mock(provider="s3", scope={"bucket": "models", "prefix": "prod"})
        publication = Mock()
        publication.release.spec.repository.uri = "s3://models/prod/release/"
        publication.release.spec.repository_access = "direct-s3"
        checksum = hashlib.sha256(b"weights")
        path = "fraud/2/weights"
        publication.plan.objects = [Mock(path=path, version_id="v1")]
        publication.plan.source_inventory.files = [Mock(path=path, size=7, digest="sha256:" + checksum.hexdigest())]
        self.storage = storage
        self.publication = publication
        self.client = self.enterContext(patch.object(model_import, "open_client")).return_value
        self.client.head_object.return_value = {
            "VersionId": "v1", "ContentLength": 7, "ChecksumSHA256": base64.b64encode(checksum.digest()).decode(),
        }
        self.pages = self.client.get_paginator.return_value.paginate
        self.pages.return_value = [{"Contents": [{"Key": "prod/release/" + path}]}]

    def test_check_published_version_and_checksum_without_downloading_weights(self):
        # Act
        model_import.verify_files(self.storage, self.publication)
        # Assert
        self.client.head_object.assert_called_once_with(Bucket="models", Key="prod/release/fraud/2/weights",
                                                        ChecksumMode="ENABLED")
        self.client.get_object.assert_not_called()

    def test_wrong_version(self):
        self.client.head_object.return_value["VersionId"] = "v2"
        with self.assertRaises(PublicationError):
            model_import.verify_files(self.storage, self.publication)
        self.client.get_object.assert_not_called()

    def test_timeout(self):
        now = model_import.monotonic()
        with patch.object(model_import, "monotonic", side_effect=[now, now + 301]), self.assertRaises(TimeoutError):
            model_import.verify_files(self.storage, self.publication)

    def test_unpublished_file(self):
        self.pages.return_value[0]["Contents"].append({"Key": "prod/release/fraud/2/unpublished.py"})
        with self.assertRaises(PublicationError):
            model_import.verify_files(self.storage, self.publication)


class SharedModels(unittest.TestCase):
    def setUp(self):
        fixture = community.CommunityTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.fixture = fixture
        self.api = fixture.api
        self.db = fixture.db
        self.target, self.live = fixture.active_target()
        self.replace(community.FIRST, [("fraud", "1"), ("churn", "3")])
        self.replace(community.SECOND, [("fraud", "2")])
        fixture.case.uid = 2
        q = {"cpu": "1", "memory": "1Gi"}
        resources = Resources.model_validate({"requests": q, "limits": q, "gpuCount": 0})
        self.enterContext(patch.object(model_sets, "resolve_inputs", return_value=SimpleNamespace(resources=resources)))
        spec = {"containers": [{"resources": {"requests": q, "limits": q}}]}
        self.enterContext(patch.object(model_sets, "assemble")).return_value.template = {"spec": spec}
        self.enterContext(patch.object(model_sets.quota, "api_client"))
        core = self.enterContext(patch.object(model_sets.quota.client, "CoreV1Api")).return_value
        self.core = core
        self.quotas = core.list_namespaced_resource_quota.return_value
        self.quotas.items = []
        self.binding = self.enterContext(patch.object(model_sets, "fingerprint", return_value="verified"))

    def replace(self, key, models, runtime=community.FIRST):
        row = store.release(self.db, "production", key)
        snapshot = community.release(key).snapshot
        snapshot["release"]["spec"].update(
            models=[{"name": name, "versions": [version]} for name, version in models],
            image="registry.example.org/team/iris@" + runtime,
        )
        row.snapshot = snapshot
        self.db.add(row)
        self.db.commit()

    def preview(self, **kwargs):
        change = {**CHANGE, **kwargs}
        result = self.api.post(PATH + "preview", json=change)
        self.assertEqual(result.status_code, 200, result.text)
        review = result.json()
        return review, {"change": change, "token": review["token"]}

    def test_shared_target_reports_combined_requests_for_scaling(self):
        # Arrange
        _, request = self.preview()
        response = self.api.post(PATH + "apply", json=request)
        self.assertEqual(response.status_code, 202, response.text)
        target = store.lock(self.db, "iris")
        target.applied = 2
        change = store.operation(self.db, "iris", 2)
        change.phase, change.workload_uid, change.generation = "Ready", "uid2", 1
        store.save(self.db, target, change)

        # Act
        observed = self.api.get(PATH.rstrip("/")).json()[0]

        # Assert
        self.assertTrue(observed["shared"])
        self.assertEqual(observed["cpu_request"], "1")
        self.assertEqual(observed["memory_request"], "1Gi")
        self.assertEqual(observed["gpu_request"], 0)

    def test_keep_does_not_repeat_breaking_warning(self):
        # Arrange
        old = store.release(self.db, self.target.catalog, community.FIRST)
        old.snapshot = {**old.snapshot, "lineage": {"handoff": {"breaking_api_change": True}}}
        self.db.add(old)
        self.db.commit()
        # Act
        review, _ = self.preview()
        # Assert
        self.assertFalse(review["breaking"])

    def test_partial_release_rejected_before_fetching_files(self):
        # Arrange
        models = model_sets.composition.models(self.db, self.target, self.live)
        entry = store.release(self.db, self.target.catalog, community.FIRST).snapshot
        image = entry["release"]["spec"]["image"]
        # Act and assert
        with patch.object(shared_inputs, "environment"), self.assertRaisesRegex(ConflictError, "complete release"):
            shared_inputs.resolve_inputs(self.db, self.target, models[:1], image)

    def test_wrong_version_policy(self):
        # Arrange
        model = model_sets.composition.models(self.db, self.target, self.live)[0]
        name = model.name
        config = f'name: "{name}" backend: "python" version_policy {{ specific {{ versions: 42 }} }}'.encode()
        source = Mock()
        source.publication.release.spec.repository.uri = "s3://models/published"
        plan = source.publication.plan
        path = name + "/config.pbtxt"
        plan.objects = [Mock(path=path, version_id="v1")]
        plan.source_inventory.files = [Mock(path=path, digest="config"), Mock(path=name + "/42/model.py")]
        # Act and assert
        with patch.object(shared_inputs, "read_object") as read:
            read.return_value.data = config
            read.return_value.identity.content_hash = "config"
            with self.assertRaisesRegex(ConflictError, "version settings"):
                shared_inputs.check_config(source, model, Mock(triton_version="2.70.0"), Mock())

    def test_quota_without_hard_limits(self):
        self.quotas.items = [SimpleNamespace(spec=SimpleNamespace(hard=None, scopes=[], scope_selector=None),
                                             status=None)]
        self.preview()

    def test_pause_frees_one_running_pod(self):
        # Arrange
        self.quotas.items = [SimpleNamespace(spec=SimpleNamespace(hard={"pods": "1"}, scopes=[], scope_selector=None),
                                             status=SimpleNamespace(used={"pods": "1"}))]
        self.core.list_namespaced_pod.return_value.items = [Mock(status=Mock(phase="Running"))]
        # Act
        review, _ = self.preview(strategy="pause")
        # Assert
        self.assertEqual(review["continuing"], 0)
        self.assertEqual(self.api.post(PATH + "preview", json=CHANGE).status_code, 409)

    def test_missing_verifier_returns_conflict(self):
        with patch.object(model_sets, "assemble", shared_workload.assemble), (
            patch.object(shared_workload, "direct_spec", side_effect=ValueError("missing image"))
        ):
            response = self.api.post(PATH + "preview", json=CHANGE)
        self.assertEqual(response.status_code, 409)
        self.assertIn("registry digest", response.text)

    def test_error_after_candidate_creation_allows_admin_stop_during_recovery(self):
        # Arrange
        _, request = self.preview(strategy="pause")
        self.api.post(PATH + "apply", json={**request, "accept_interruption": True}).raise_for_status()
        target = store.lock(self.db, "iris")
        candidate = store.current_operation(self.db, target)
        candidate.phase, candidate.workload_uid = "Pausing", "candidate"
        store.save(self.db, target, candidate)

        # Act
        with patch.object(executor.Executor, "reconcile", side_effect=ConflictError("startup failed")):
            worker.tick(self.db, Mock(), "iris")

        # Assert
        self.assertEqual((candidate.phase, target.retiring), ("Recovering", 2))
        self.fixture.case.uid = 1
        self.assertEqual(self.fixture.manage("rebind").status_code, 409)
        self.fixture.manage("stop").raise_for_status()
        stop = store.current_operation(self.db, target)
        self.assertEqual(stop.phase, "Stopping")
        control = executor.Executor(Mock(), target)
        control.apps = Mock()
        control.core.read_namespaced_service.return_value = None
        with patch.object(control, "deployment", return_value=Mock()) as deployment:
            control.reconcile(self.db, stop)
        deployment.assert_called_once_with(self.live, allow_zero=True)
        control.apps.delete_namespaced_deployment.assert_called_once()

    def test_pause_recovery_blocks_until_generation_is_current(self):
        # Arrange
        _, request = self.preview(strategy="pause")
        self.api.post(PATH + "apply", json={**request, "accept_interruption": True})
        target = store.lock(self.db, "iris")
        change = store.current_operation(self.db, target)
        change.phase = "Recovering"
        live = SimpleNamespace(spec=SimpleNamespace(replicas=0), metadata=SimpleNamespace(generation=2),
                               status=SimpleNamespace(ready_replicas=0, observed_generation=2))
        control = executor.Executor(Mock(), target)
        service = Mock()
        service.spec.selector = control.selector(1)
        self.enterContext(patch.object(executor, "read", return_value=service))
        self.enterContext(patch.object(executor, "require_owned"))
        self.enterContext(patch.object(control, "deployment", return_value=live))
        self.enterContext(patch.object(control, "resize"))
        # Act
        control.reconcile(self.db, change)
        control.reconcile(self.db, change)
        self.assertEqual(change.detail.count("Restarting"), 1)
        store.save(self.db, target, change)
        self.assertEqual(self.api.post(PATH + "preview", json={**CHANGE, "revision": 2}).status_code, 409)
        live.spec.replicas = 1
        live.metadata.generation = 3
        control.reconcile(self.db, change)
        self.assertEqual(change.phase, "Recovering")
        live.status.observed_generation = 3
        control.reconcile(self.db, change)
        store.save(self.db, target, change)
        # Assert
        preview, retry = self.preview(revision=2)
        self.assertEqual(preview["continuing"], 0)
        response = self.api.post(PATH + "apply", json=retry)
        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(store.operation(self.db, "iris", 3).model_set["base_generation"], 3)

    def test_quota_rechecked_before_apply(self):
        quota = SimpleNamespace(spec=SimpleNamespace(hard={"requests.cpu": "2"}, scopes=[], scope_selector=None),
                                status=SimpleNamespace(used={"requests.cpu": "1"}))
        self.quotas.items = [quota]
        _, request = self.preview()
        quota.status.used["requests.cpu"] = "1500m"
        response = self.api.post(PATH + "apply", json=request)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("CPU quota", response.text)

    def test_keep_and_pause(self):
        review, request = self.preview()
        self.assertEqual((review["continuing"], review["extra_replicas"]), (1, 1))
        self.assertEqual([(r["action"], r["before"], r["after"]) for r in review["changes"]],
                         [("Keep", ["3"], ["3"]), ("Update", ["1"], ["2"])])
        pause, request = self.preview(strategy="pause")
        self.assertEqual((pause["continuing"], pause["extra_replicas"]), (0, 0))
        self.assertIn("Updating fraud will also interrupt churn.", pause["warnings"])
        self.assertEqual(self.api.post(PATH + "apply", json=request).status_code, 409)
        result = self.api.post(PATH + "apply", json={**request, "accept_interruption": True})
        self.assertEqual(result.status_code, 202, result.text)
        self.assertEqual([m["versions"] for m in result.json()["requested_models"]], [["3"], ["2"]])
        self.assertEqual(result.json()["applied"], 1)

    def test_removal_requires_confirmation_even_for_legacy_target(self):
        self.assertEqual(self.fixture.submit(revision=1, digest=community.SECOND).status_code, 409)
        review, request = self.preview(remove=["churn"])
        self.assertEqual(review["changes"][0]["action"], "Remove")
        self.assertEqual(self.api.post(PATH + "apply", json=request).status_code, 409)
        self.assertEqual(self.api.post(PATH + "apply", json={**request, "confirm_removal": True}).status_code, 202)

    def test_stale_settings_and_concurrent_edit(self):
        _, request = self.preview()
        self.binding.return_value = "rotated"
        self.assertEqual(self.api.post(PATH + "apply", json=request).status_code, 409)
        self.binding.return_value = "verified"
        _, other = self.preview(releases=[], remove=["churn"])
        self.assertEqual(self.api.post(PATH + "apply", json={**other, "confirm_removal": True}).status_code, 202)
        self.assertEqual(self.api.post(PATH + "apply", json=request).status_code, 409)

    def test_governed_or_viewer_cannot_confirm(self):
        _, request = self.preview()
        with patch.dict(os.environ, TRITON_ENTERPRISE_TARGETS="iris"):
            self.assertEqual(self.api.post(PATH + "apply", json=request).status_code, 403)
            self.assertEqual(self.api.post(PATH + "preview", json=CHANGE).status_code, 403)
        self.fixture.case.uid = 3
        self.assertEqual(self.api.post(PATH + "apply", json=request).status_code, 403)

    def test_non_direct_release_is_rejected_before_rollout(self):
        row = store.release(self.db, "production", community.SECOND)
        snapshot = community.release(community.SECOND).snapshot
        snapshot["release"]["spec"].pop("repositoryAccess")
        row.snapshot = snapshot
        self.db.add(row)
        self.db.commit()
        result = self.api.post(PATH + "preview", json=CHANGE)
        self.assertEqual(result.status_code, 409)
        self.assertIn("direct S3", result.text)

    def test_runtime_conflict_and_duplicate_names(self):
        self.replace(community.SECOND, [("fraud", "2")], community.SECOND)
        result = self.api.post(PATH + "preview", json=CHANGE)
        self.assertEqual(result.status_code, 409)
        self.assertIn("churn", result.text)
        duplicate = {**CHANGE, "releases": [community.FIRST, community.SECOND]}
        self.assertEqual(self.api.post(PATH + "preview", json=duplicate).status_code, 409)

    def test_capacity_counts_only_release_resources_and_shared_gpu(self):
        q = {"cpu": "1", "memory": "1Gi"}
        resources = Resources.model_validate({"requests": q, "limits": q, "gpuCount": 1})
        settings = Mock(runtime=Mock(gpu_count=1), capacity=Mock(cpu="2000m", memory="3Gi"))
        combined = shared_inputs.total([resources, resources], settings)
        self.assertEqual((combined.gpu_count, combined.limits.cpu), (1, "2000m"))
        settings.capacity.cpu = "1999m"
        with self.assertRaises(ConflictError):
            shared_inputs.total([resources, resources], settings)

    def test_ensemble_dependencies(self):
        models = model_sets.composition.models(self.db, self.target, self.live)
        source = Mock(spec=shared_inputs.Source, storage=None, selected=models)
        with patch.object(shared_inputs, "open_client"), patch.object(shared_inputs, "check_config") as check:
            check.side_effect = [{("churn", 4)}, set()]
            with self.assertRaises(ConflictError):
                shared_inputs.verify_dependencies([source], models, None)
            check.side_effect = [{("churn", 3)}, {("fraud", -1)}]
            with self.assertRaises(ConflictError):
                shared_inputs.verify_dependencies([source], models, None)
            check.side_effect = [{("churn", 3)}, set()]
            shared_inputs.verify_dependencies([source], models, None)
