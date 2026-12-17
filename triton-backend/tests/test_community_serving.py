"""API admission, ownership and recovery, independent of the Kubernetes cluster."""

import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import MagicMock, patch
from uuid import uuid4

from sqlalchemy import text
from sqlmodel import Session, create_engine

from app.db.entities import CatalogReleaseEntity, ServingTargetEntity
from app.db.schema import create_tables
from app.exceptions import ConflictError
from app.repositories import community_serving as store
from app.schemas.community_serving import ServeRelease
from app.services.import_bindings import resolve
from app.services.serving import admission, executor, render, worker
from tests import test_model_import
from tests.materialization_fixtures import serving_release

FIRST = "sha256:" + "1" * 64
SECOND = "sha256:" + "2" * 64
CREATE = {"name": "iris", "namespace": "serve", "catalog": "production", "digest": FIRST, "users": [2, 3]}
START = {"name": "iris", "digest": FIRST, "revision": 0}
DATABASE = os.getenv("PREPARATION_TEST_DATABASE_URL", "")


def release(digest, repository="registry.example.org/team/iris"):
    document = serving_release().model_dump(mode="json", by_alias=True)
    spec = document["spec"]
    spec.pop("lineage", None)
    spec.update(repositoryAccess="direct-s3", image=repository + "@" + digest,
                validation={"status": "not_tested"}, security=None,
                repository={"uri": "s3://models/repository", "inventoryDigest": digest})
    return CatalogReleaseEntity(
        target="production",
        digest=digest,
        actor_id=1,
        snapshot={
            "release": document,
            "link": "s3://models/release.json",
            "commit": None,
            "object": {"content_hash": digest, "path": "release.json", "version_id": None},
            "endpoint": "https://s3.example.org",
            "storage_endpoint": "https://s3.example.org",
            "versions": {},
            "validation": "passed",
            "digest": digest,
            "target": "production",
            "storage": "releases",
            "registry": None,
            "metadata": "releases",
            "revisions": {"releases": 1},
        },
    )


class CommunityTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, TRITON_SERVING_NAMESPACE="serve", TRITON_ENTERPRISE_TARGETS=""))
        self.case = test_model_import.ImportTests()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.case.save({**self.case.binding, "users": []})
        self.db = self.case.session
        self.api = self.case.api
        self.db.add_all([release(FIRST), release(SECOND)])
        self.db.commit()
        self.api.post("/api/models/targets", json=CREATE).raise_for_status()

    def submit(self, **overrides):
        return self.api.post("/api/models/serve", json={**START, **overrides})

    def test_monitor_requires_target_grant_and_owned_revision(self):
        self.submit().raise_for_status()
        self.case.uid = 4
        for path in ("pods", "pod-logs"):
            self.assertEqual(self.api.get(f"/api/models/targets/iris/1/{path}").status_code, 404)
        self.case.uid = 3
        self.assertEqual(self.api.get("/api/models/targets/iris/9/pods").status_code, 404)
        result = self.api.get("/api/models/targets/iris/1/pods")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertIn("unavailable", result.json()["message"])
        with patch.dict(os.environ, TRITON_ENTERPRISE_TARGETS="iris"):
            self.assertEqual(self.api.get("/api/models/targets/iris/1/pods").status_code, 404)

    def test_monitor_checks_recorded_uid_before_metrics_or_logs(self):
        self.submit().raise_for_status()
        change = store.operation(self.db, "iris", 1)
        change.workload_uid = "expected"
        self.db.add(change)
        self.db.commit()
        self.case.uid = 2
        base = "/api/models/targets/iris/1/"
        with (
            patch("app.services.serving.monitor.api_client"),
            patch("app.services.deployment.pods.api_client"),
            patch("app.services.deployment.pod_provider.PodProvider") as factory,
            patch("app.services.serving.monitor.kubernetes.read_workload_usage") as metrics,
        ):
            from app.schemas.pods import DeploymentState

            deployment = DeploymentState(uid="wrong", name="d", generation=1, stale=False,
                                         desired=1, updated=1, ready=1, available=1)
            provider = factory.return_value
            provider.workload_snapshot.return_value = (deployment, [], {})
            provider.snapshot.return_value = (deployment, [])
            self.assertEqual(self.api.get(base + "pods").status_code, 409)
            self.assertEqual(self.api.get(base + "pod-logs").status_code, 409)
            provider.logs.assert_not_called()
            metrics.assert_not_called()
            deployment.uid = "expected"
            metrics.return_value = {"cpu_millicores": 250, "memory_bytes": 2048}
            data = self.api.get(base + "pods").json()
            self.assertEqual(data["cpu_millicores"], 250)
            self.assertEqual(data["memory_bytes"], 2048)
            self.assertIn("triton-control/revision=1", metrics.call_args.kwargs["selector"])

    def manage(self, action, **kwargs):
        target = self.api.get("/api/models/targets").json()[0]
        body = {"name": "iris", "revision": target["revision"], "token": target["token"], "action": action}
        return self.api.post("/api/models/targets/manage", json={**body, **kwargs})

    def test_admin_can_review_rotation_and_revoke_access(self):
        token = self.api.get("/api/models/targets").json()[0]["token"]
        self.case.save({**self.case.binding, "users": [], "revision": 1, "password": "rotated"})
        self.assertEqual(self.submit().status_code, 409)
        self.assertEqual(self.manage("rebind", token=token).status_code, 409)
        self.case.uid = 2
        self.assertEqual(self.manage("rebind", token=token).status_code, 403)
        self.case.uid = 1
        self.manage("rebind").raise_for_status()
        self.manage("access", users=[3]).raise_for_status()
        self.case.uid = 2
        self.assertEqual(self.submit().status_code, 403)
        self.case.uid = 1
        self.submit().raise_for_status()

    def test_scale_stop_and_delete_require_worker_cleanup(self):
        self.submit().raise_for_status()
        target = store.lock(self.db, "iris")
        target.applied = 1
        change = store.operation(self.db, "iris", 1)
        change.phase, change.workload_uid = "Ready", "uid"
        store.save(self.db, target, change)
        self.manage("scale", replicas=3).raise_for_status()
        self.db.expire_all()
        engine = executor.Executor(MagicMock(), target)
        engine.apps = MagicMock()
        obj = engine.apps.read_namespaced_deployment.return_value
        obj.metadata.labels = obj.spec.selector.match_labels = engine.selector(1)
        obj.metadata.annotations = {executor.RELEASE: FIRST}
        obj.metadata.uid = "uid"
        obj.spec.replicas = 1
        engine.reconcile(self.db, change)
        engine.apps.patch_namespaced_deployment_scale.assert_called_once()
        obj.spec.replicas = obj.status.ready_replicas = 3
        engine.reconcile(self.db, change)
        store.save(self.db, target, change)
        self.assertEqual(self.manage("delete").status_code, 409)
        self.manage("stop").raise_for_status()
        self.db.expire_all()
        stop = store.operation(self.db, "iris", 2)
        engine.core = MagicMock()
        engine.core.read_namespaced_service.return_value = None
        engine.reconcile(self.db, stop)
        engine.apps.delete_namespaced_deployment.assert_called_once()
        engine.apps.read_namespaced_deployment.return_value = None
        engine.reconcile(self.db, stop)
        store.save(self.db, target, stop)
        self.assertEqual(stop.phase, "Stopped")
        self.manage("delete").raise_for_status()
        self.assertEqual(self.api.get("/api/models/targets").json(), [])

    def test_breaking_update_requires_explicit_acknowledgement(self):
        self.submit().raise_for_status()
        target = store.lock(self.db, "iris")
        target.applied = 1
        first = store.operation(self.db, "iris", 1)
        first.phase = "Ready"
        store.save(self.db, target, first)
        entry = store.release(self.db, "production", SECOND)
        entry.snapshot = {**entry.snapshot, "lineage": {"handoff": {"breaking_api_change": True}}}
        self.db.add(entry)
        self.db.commit()
        self.assertEqual(self.submit(revision=1, digest=SECOND).status_code, 409)
        self.submit(revision=1, digest=SECOND, accept_breaking_change=True).raise_for_status()

    def test_admin_sees_new_governed_target_before_first_import(self):
        with patch.object(admission, "review_targets", return_value={"new"}):
            result = self.api.get("/api/models").json()
            self.assertEqual(result["review_targets"], ["new"])
            self.assertTrue(result["entries"][0]["imported_by_self"])
            self.case.uid = 3
            result = self.api.get("/api/models").json()
            self.assertEqual(result["review_targets"], [])
            self.assertFalse(result["entries"][0]["imported_by_self"])

    def test_governed_capacity_visible_to_admin_without_saved_import_binding(self):
        with (
            patch.object(admission, "review_targets", return_value={"external"}),
            patch("app.services.production_rollout.endpoint") as endpoint,
            patch("app.services.production_rollout.live_releases") as live,
        ):
            endpoint.return_value.namespace = "governed"
            endpoint.return_value.deployment = "external-service"
            live.return_value = {"external": {"digest": FIRST, "status": "ready", "ready": "2", "replicas": "2"}}
            targets = self.api.get("/api/models/targets").json()
            governed, = [t for t in targets if t["governed"]]
            self.assertFalse(governed["writable"])
            self.assertEqual(governed["ready"], 2)
            self.case.uid = 3
            self.assertFalse(any(t["governed"] for t in self.api.get("/api/models/targets").json()))

    def test_governed_monitor_enforces_grants_and_enrollment(self):
        path = "/api/models/targets/production/0/pods"
        with (
            patch.object(admission, "review_targets", return_value={"production"}),
            patch("app.services.production_rollout.endpoint") as endpoint,
            patch("app.services.serving.monitor.api_client"),
            patch("app.services.deployment.pod_provider.PodProvider") as factory,
            patch("app.services.serving.monitor.kubernetes.read_workload_usage", return_value={}),
        ):
            from app.schemas.pods import DeploymentState

            endpoint.return_value.namespace = "serve"
            endpoint.return_value.deployment = "enrolled"
            self.case.uid = 4
            self.assertEqual(self.api.get(path).status_code, 404)
            factory.assert_not_called()
            self.case.uid = 1
            provider = factory.return_value
            obj = {"metadata": {"uid": "a", "annotations": {}}, "spec": {"selector": {"matchLabels": {"x": "y"}}}}
            provider.deployment.return_value = obj
            self.assertEqual(self.api.get(path).status_code, 409)
            obj["metadata"]["annotations"] = {"triton-control/production-target": "production",
                                              "triton-control/release-digest": FIRST}
            state = DeploymentState(uid="b", name="enrolled", generation=1, stale=False,
                                    desired=1, updated=1, ready=1, available=1)
            provider.workload_snapshot.return_value = (state, [], {})
            self.assertEqual(self.api.get(path).status_code, 409)
            state.uid = "a"
            self.api.get(path).raise_for_status()

    def test_profile_usage_and_endpoint_grants(self):
        body = {"target": "production", "metadata": "releases", "revision": 1}
        self.assertEqual(self.api.post("/api/models/bindings/remove", json=body).status_code, 409)
        self.assertEqual(self.api.get("/api/models/access").json()["2"]["endpoints"], ["iris"])
        self.case.uid = 2
        self.assertEqual(self.api.get("/api/models/access").status_code, 403)
        self.case.uid = 1
        self.case.save({**self.case.binding, "name": "temporary", "storage_only": True})
        body["metadata"] = "temporary"
        with patch("app.services.model_import.open_client") as client:
            self.api.post("/api/models/bindings/test", json=body).raise_for_status()
            client.return_value.list_objects_v2.assert_called_once()
        self.api.post("/api/models/bindings/remove", json=body).raise_for_status()
        self.assertIsNone(store.binding(self.db, "production", "temporary"))

    def test_member_can_start_and_persist_the_pinned_release(self):
        # Arrange
        self.case.uid = 2

        # Act
        result = self.submit()

        # Assert
        self.assertEqual(result.status_code, 202)
        self.assertEqual(result.json()["phase"], "Queued")
        self.assertEqual(store.operation(self.db, "iris", 1).digest, FIRST)

    def test_viewer_can_inspect_granted_releases_without_credentials(self):
        # Arrange
        self.case.uid = 3

        # Act
        response = self.api.get("/api/models").json()

        # Assert
        self.assertEqual(len(response["entries"]), 2)
        self.assertFalse(response["targets"][0]["writable"])
        self.assertEqual(response["bindings"], [])

    def test_viewer_cannot_start(self):
        # Arrange
        self.case.uid = 3

        # Act
        result = self.submit()

        # Assert
        self.assertEqual(result.status_code, 403)

    def test_ungranted_member_cannot_start(self):
        # Arrange
        self.case.uid = 4

        # Act
        result = self.submit()

        # Assert
        self.assertEqual(result.status_code, 403)

    def test_only_admins_create_targets(self):
        # Arrange
        self.case.uid = 2

        # Act
        result = self.api.post("/api/models/targets", json={**CREATE, "name": "other"})

        # Assert
        self.assertEqual(result.status_code, 403)

    def test_other_namespace_is_forbidden(self):
        # Arrange
        body = {**CREATE, "namespace": "default", "name": "other"}

        # Act
        result = self.api.post("/api/models/targets", json=body)

        # Assert
        self.assertEqual(result.status_code, 403)

    def test_enterprise_enrollment_blocks_all_release_selections_without_extension(self):
        # Arrange
        target = self.db.get(ServingTargetEntity, "iris")
        target.writer = "enterprise"
        store.save(self.db, target)
        for digest in (FIRST, SECOND):
            with self.subTest(digest=digest):
                # Act
                result = self.submit(digest=digest)

                # Assert
                self.assertEqual(result.status_code, 403)

    def test_review_target_cannot_be_started_or_aliased(self):
        with patch.dict(os.environ, TRITON_ROLLOUT_TARGETS_FILE="targets.json"), patch(
            "app.services.serving.admission.Path.read_text", return_value='{"production": {}}'
        ):
            self.assertEqual(self.submit().status_code, 403)
            response = self.api.post("/api/models/targets", json={**CREATE, "name": "alias"})
            self.assertEqual(response.status_code, 403)

    def test_reserved_catalog_cannot_be_aliased(self):
        # Arrange
        self.enterContext(patch.dict(os.environ, TRITON_ENTERPRISE_TARGETS="production"))

        # Act
        result = self.api.post("/api/models/targets", json={**CREATE, "name": "alias"})

        # Assert
        self.assertEqual(result.status_code, 403)

    def test_arbitrary_workload_rejected(self):
        # Arrange
        body = {"manifest": {"kind": "Deployment"}}

        # Act
        result = self.submit(**body)

        # Assert
        self.assertEqual(result.status_code, 422)

    def test_repeat_after_lost_response_reuses_revision(self):
        # Arrange
        self.submit().raise_for_status()

        # Act
        result = self.submit()

        # Assert
        self.assertEqual(result.json()["revision"], 1)
        self.assertIsNone(store.operation(self.db, "iris", 2))

    def test_conflicting_update_during_preparation_is_rejected(self):
        # Arrange
        self.submit().raise_for_status()

        # Act
        result = self.submit(digest=SECOND, revision=1)

        # Assert
        self.assertEqual(result.status_code, 409)

    def test_dev_publication_without_optional_tests_can_start(self):
        # Arrange
        digest = "sha256:" + "5" * 64
        published = release(digest)
        published.snapshot["validation"] = "not_tested"
        self.db.add(published)
        self.db.commit()

        # Act
        result = self.submit(digest=digest)

        # Assert
        self.assertEqual(result.status_code, 202)
        self.assertEqual(result.json()["requested"], digest)

    def test_member_cannot_substitute_a_different_release_source(self):
        # Arrange
        digest = "sha256:" + "6" * 64
        published = release(digest)
        published.snapshot["metadata"] = "another-source"
        self.db.add(published)
        self.db.commit()
        self.case.uid = 2

        # Act
        result = self.submit(digest=digest)

        # Assert
        self.assertEqual(result.status_code, 403)

    def test_cannot_grant_a_future_user_access(self):
        # Arrange
        body = {**CREATE, "name": "unknown", "users": [9999]}

        # Act
        result = self.api.post("/api/models/targets", json=body)

        # Assert
        self.assertEqual(result.status_code, 409)

    def test_local_repository_cannot_be_submitted(self):
        # Arrange
        digest = "sha256:" + "4" * 64
        old = release(digest)
        del old.snapshot["release"]["spec"]["repositoryAccess"]
        self.db.add(old)
        self.db.commit()

        # Act
        result = self.submit(digest=digest)

        # Assert
        self.assertEqual(result.status_code, 409)
        self.assertIn("direct S3", result.json()["detail"])

    def test_unapproved_image_repository_rejected(self):
        # Arrange
        third = "sha256:" + "3" * 64
        self.db.add(release(third, "registry.example.org/team/iris-other"))
        self.db.commit()

        # Act
        result = self.submit(digest=third)

        # Assert
        self.assertEqual(result.status_code, 403)

    def test_changed_storage_binding_blocks_start(self):
        # Arrange
        self.case.save({**self.case.binding, "revision": 1, "bucket": "another-bucket"})

        # Act
        result = self.submit()

        # Assert
        self.assertEqual(result.status_code, 409)

    def test_registry_credentials_are_isolated_from_model_storage(self):
        # Arrange
        self.case.save(
            dict(
                target="production",
                name="pull",
                provider="registry",
                endpoint="https://registry.example.org",
                prefix="team/iris",
                username="reader",
                password="registry-only",
            )
        )
        files = resolve(store.binding(self.db, "production", "releases"))
        pull = resolve(store.binding(self.db, "production", "pull"))

        # Act
        storage, registry = render.credentials("iris-1", files, pull)

        # Assert
        auths = json.loads(registry["stringData"][".dockerconfigjson"])["auths"]
        self.assertEqual(list(auths), ["registry.example.org"])
        self.assertEqual(registry["type"], "kubernetes.io/dockerconfigjson")
        self.assertEqual(storage["stringData"]["AWS_SECRET_ACCESS_KEY"], "secret-token")
        self.assertNotIn(".dockerconfigjson", storage["stringData"])

    def test_crash_diagnostic_survives_candidate_cleanup_without_raw_logs(self):
        self.submit().raise_for_status()
        target = store.lock(self.db, "iris")
        change = store.operation(self.db, "iris", 1)
        change.phase, change.workload_uid = "Loading model", "uid"
        store.save(self.db, target, change)
        core = self.enterContext(patch.object(executor.client, "CoreV1Api")).return_value
        apps = self.enterContext(patch.object(executor.client, "AppsV1Api")).return_value
        core.read_namespaced_service.return_value = None
        candidate = apps.read_namespaced_deployment.return_value
        labels = {executor.OWNER: target.identity.hex, executor.REVISION: "1"}
        candidate.metadata.labels = candidate.spec.selector.match_labels = labels
        candidate.metadata.annotations = {executor.RELEASE: FIRST}
        candidate.metadata.uid = "uid"
        candidate.spec.replicas = 1
        candidate.status.ready_replicas = 0
        pod = MagicMock()
        container = MagicMock()
        container.name = "triton"
        container.state.waiting.reason = "CrashLoopBackOff"
        terminated = container.last_state.terminated
        terminated.exit_code = 1
        terminated.reason = "Error"
        terminated.message = "AccessDenied private-token failed to load all models"
        pod.status.init_container_statuses = []
        pod.status.container_statuses = [container]
        core.list_namespaced_pod.return_value.items = [pod]

        worker.tick(self.db, MagicMock(), "iris")
        worker.tick(self.db, MagicMock(), "iris")

        apps.delete_namespaced_deployment.assert_called_once()
        status = self.api.get("/api/models/targets").json()[0]
        self.assertEqual(status["phase"], "Failed")
        self.assertIn("code 1", status["detail"])
        self.assertIn("S3", status["detail"])
        self.assertNotIn("private-token", status["detail"])
        core.read_namespaced_pod_log.assert_not_called()

    def test_startup_failure_distinguishes_oom_from_unknown_exit(self):
        container = MagicMock()
        container.name = "triton"
        terminated = container.last_state.terminated
        terminated.exit_code = 137
        terminated.reason = "OOMKilled"
        terminated.message = "sensitive"
        self.assertIn("OOMKilled", executor.startup_failure(container))
        terminated.reason = "Error"
        detail = executor.startup_failure(container)
        self.assertIn("code 137", detail)
        self.assertNotIn("OOMKilled", detail)
        self.assertNotIn("sensitive", detail)

    def test_invalid_memory_floor_returns_a_safe_configuration_error(self):
        for raw in ("private-invalid-json", '{"iris":"4GB"}', '{"iris":"4Ti"}', '{"iris":"0Gi"}', '[]'):
            with self.subTest(raw=raw), patch.dict(os.environ, TRITON_SERVING_MEMORY_FLOORS=raw):
                for path in ("/api/models", "/api/models/targets"):
                    response = self.api.get(path)
                    self.assertEqual(response.status_code, 409)
                    self.assertIn("TRITON_SERVING_MEMORY_FLOORS", response.json()["detail"])
                    self.assertNotIn(raw, response.text)

    def test_memory_floor_is_target_specific_and_never_reduces_the_release(self):
        target = store.lock(self.db, "iris")
        resources = {"requests": {"memory": "1Gi", "cpu": "1"}, "limits": {"memory": "1Gi", "cpu": "1"}}
        pod = {"spec": {"containers": [{"name": "triton", "resources": resources}]}}
        with patch.dict(os.environ, TRITON_SERVING_MEMORY_FLOORS='{"other":"4Gi"}'):
            render.apply_memory_floor(pod, target)
            self.assertEqual(resources["requests"]["memory"], "1Gi")
            self.assertEqual(resources["limits"]["memory"], "1Gi")
        with patch.dict(os.environ, TRITON_SERVING_MEMORY_FLOORS='{"iris":"4Gi"}'):
            render.apply_memory_floor(pod, target)
            self.assertEqual(resources["requests"], {"memory": "4Gi", "cpu": "1"})
            self.assertEqual(resources["limits"], {"memory": "4Gi", "cpu": "1"})
            self.assertEqual(self.api.get("/api/models/targets").json()[0]["memory_floor"], "4Gi")
            resources["limits"]["memory"] = "8192Mi"
            render.apply_memory_floor(pod, target)
            self.assertEqual(resources["limits"]["memory"], "8192Mi")

    def test_denied_worker_access_explains_the_missing_permission(self):
        # Arrange
        self.submit().raise_for_status()
        core = self.enterContext(patch.object(executor.client, "CoreV1Api")).return_value
        core.read_namespaced_service.side_effect = executor.ApiException(status=403)

        # Act
        worker.tick(self.db, MagicMock(), "iris")

        # Assert
        self.assertIn("RoleBinding", store.operation(self.db, "iris", 1).detail)
        core.create_namespaced_service.assert_not_called()

    def test_worker_stops_when_ownership_changes_after_admission(self):
        # Arrange
        self.submit().raise_for_status()
        target = store.lock(self.db, "iris")
        target.writer = "enterprise"
        store.save(self.db, target)
        execute = self.enterContext(patch.object(worker, "Executor"))

        # Act
        worker.tick(self.db, MagicMock(), "iris")

        # Assert
        execute.assert_not_called()

    def test_unowned_service_is_not_adopted(self):
        # Arrange
        self.submit().raise_for_status()
        core = self.enterContext(patch.object(executor.client, "CoreV1Api")).return_value
        core.read_namespaced_service.return_value.metadata.labels = {}

        # Act
        worker.tick(self.db, MagicMock(), "iris")

        # Assert
        self.assertEqual(store.operation(self.db, "iris", 1).phase, "Failed")
        core.patch_namespaced_service.assert_not_called()

    def test_uncertain_service_write_recovers_without_reapplying(self):
        # Arrange
        self.submit().raise_for_status()
        target = store.lock(self.db, "iris")
        change = store.operation(self.db, "iris", 1)
        change.phase, change.workload_uid = "Loading model", "uid"
        store.save(self.db, target, change)
        engine = executor.Executor(MagicMock(), target)
        engine.core = MagicMock()
        service = engine.core.read_namespaced_service.return_value
        service.metadata.labels = engine.owner
        service.metadata.uid = "service-uid"
        service.spec.selector = engine.selector(1)
        engine.apps = MagicMock()
        candidate = engine.apps.read_namespaced_deployment.return_value
        candidate.metadata.labels = candidate.spec.selector.match_labels = engine.selector(1)
        candidate.metadata.annotations = {executor.RELEASE: FIRST}
        candidate.metadata.uid = "uid"
        candidate.spec.replicas = candidate.status.ready_replicas = 1

        # Act
        engine.reconcile(self.db, change)

        # Assert
        self.assertEqual(target.applied, 1)
        self.assertEqual(target.service_uid, "service-uid")
        engine.core.patch_namespaced_service.assert_not_called()

    def test_failed_preparation_keeps_working_version(self):
        # Arrange
        self.submit().raise_for_status()
        target = store.lock(self.db, "iris")
        target.applied = 1
        first = store.operation(self.db, "iris", 1)
        first.phase = "Ready"
        store.save(self.db, target, first)
        self.submit(digest=SECOND, revision=1).raise_for_status()
        self.enterContext(patch.object(executor.Executor, "reconcile", side_effect=ConflictError("hash mismatch")))

        # Act
        worker.tick(self.db, MagicMock(), "iris")

        # Assert
        status = self.api.get("/api/models/targets").json()[0]
        self.assertEqual(status["active"], FIRST)
        self.assertEqual(status["phase"], "Failed")
        self.assertEqual(status["detail"], "hash mismatch")


@unittest.skipUnless(DATABASE, "Set PREPARATION_TEST_DATABASE_URL for PostgreSQL")
class PostgresTests(unittest.TestCase):
    def test_concurrent_releases_have_one_writer(self):
        # Arrange
        schema = "serving_" + uuid4().hex
        admin = create_engine(DATABASE)
        self.addCleanup(admin.dispose)
        with admin.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))

        def cleanup():
            with admin.begin() as conn:
                conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))

        self.addCleanup(cleanup)
        engine = create_engine(DATABASE, connect_args={"options": f"-csearch_path={schema}"})
        self.addCleanup(engine.dispose)
        create_tables(engine)
        self.enterContext(patch.dict(os.environ, TRITON_SERVING_NAMESPACE="serve"))
        self.enterContext(patch.object(admission, "actor", return_value=(1, "admin")))
        with Session(engine) as db:
            db.add_all([release(FIRST), release(SECOND)])
            db.commit()
            self.enterContext(patch.object(admission, "check_scope"))
            admission.create(db, {}, admission.CreateTarget(**{**CREATE, "users": []}))
        gate = Barrier(2)

        def start(digest):
            with Session(engine) as db:
                gate.wait(timeout=10)
                try:
                    return admission.submit(db, {}, ServeRelease(name="iris", digest=digest, revision=0)).phase
                except ConflictError:
                    return "Conflict"

        # Act
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(start, [FIRST, SECOND]))

        # Assert
        self.assertCountEqual(outcomes, ["Queued", "Conflict"])
