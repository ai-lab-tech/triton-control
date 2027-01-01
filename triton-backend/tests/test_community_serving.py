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

from app.db.entities import CatalogReleaseEntity, LocalBindingPolicyEntity, ServingTargetEntity, UseCaseEntity
from app.db.schema import create_tables
from app.exceptions import ConflictError
from app.repositories import community_serving as store
from app.schemas.community_serving import ServeRelease, TargetStatus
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

    def assign_case(self, users=(2, 4)):
        response = self.api.post("/api/access-groups", json={
            "name": "Production", "use_case": "production",
            "user_ids": list(users), "endpoints": {"iris": "team"},
        })
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def monitoring_request(self):
        options = self.api.get("/api/access-groups/instance-options?include_serving=true").json()
        return {"name": "Support", "use_case": "support", "user_ids": [4],
                "serving_ids": [option["id"] for option in options]}

    def assign_monitors(self):
        self.api.post("/api/models/targets", json={**CREATE, "name": "west", "users": []}).raise_for_status()
        self.submit().raise_for_status()
        response = self.api.post("/api/access-groups", json=self.monitoring_request())
        response.raise_for_status()
        return response.json()

    def assign_production(self):
        request = {**self.monitoring_request(), "use_case": "production", "name": "Production"}
        response = self.api.post("/api/access-groups", json=request)
        response.raise_for_status()
        return response.json()

    def test_model_list_uses_group_name_without_changing_release_identity(self):
        # Arrange
        request = {**self.monitoring_request(), "use_case": "production", "name": "prod1"}
        self.api.post("/api/access-groups", json=request).raise_for_status()
        self.case.uid = 4
        # Act
        models = self.api.get("/api/models").json()
        targets = self.api.get("/api/models/targets").json()

        # Assert
        self.assertEqual(models["group_names"], {"production": "prod1"})
        self.assertEqual({e["target"] for e in models["entries"]}, {"production"})
        self.assertTrue(models["targets"][0]["writable"])
        self.assertEqual(targets[0]["group_name"], "prod1")
    def test_direct_grant_shows_group_label_without_granting_membership(self):
        # Arrange
        self.assign_production()
        for uid in (2, 3):
            with self.subTest(uid=uid):
                self.case.uid = uid

                # Act
                models = self.api.get("/api/models").json()

                # Assert
                self.assertEqual(models["group_names"], {"production": "Production"})
                self.assertEqual(models["targets"][0]["group_name"], "Production")
                self.assertEqual(models["use_cases"], [])
                self.assertEqual(models["bindings"], [])

    def test_review_group_without_assignments_has_no_instances(self):
        # Arrange
        self.api.post("/api/access-groups", json={
            "name": "External", "use_case": "external", "user_ids": [4],
        }).raise_for_status()
        self.enterContext(patch.object(admission, "review_targets", return_value={"external"}))

        # Act
        summary = self.api.get("/api/models/access").json()["4"]

        # Assert
        self.assertEqual(summary["groups"], ["external"])
        self.assertEqual(summary["endpoints"], [])
        self.assertEqual(summary["group_endpoints"], {})

    def test_group_assignment_allows_deploy_without_individual_grant(self):
        # Arrange
        self.assign_production()
        self.case.uid = 4

        # Act
        result = self.submit()

        # Assert
        self.assertEqual(result.status_code, 202, result.text)

    def test_group_member_can_stop_but_cannot_manage_grants_or_delete_history(self):
        # Arrange
        self.active_target()
        self.assign_production()
        self.case.uid = 4

        # Act
        target, = self.api.get("/api/models/targets").json()
        access = self.manage("access", users=[4])
        delete = self.manage("delete")
        stop = self.manage("stop")

        # Assert
        self.assertTrue(target["can_stop"])
        self.assertEqual((access.status_code, delete.status_code), (403, 403))
        self.assertEqual(stop.json()["phase"], "Stopping")
        self.assertFalse(stop.json()["can_stop"])

    def test_unassigning_instance_revokes_stop_even_with_previous_token(self):
        # Arrange
        self.active_target()
        group = self.assign_production()
        self.case.uid = 4
        target, = self.api.get("/api/models/targets").json()

        # Act
        self.case.uid = 1
        self.api.put("/api/access-groups/" + group["id"], json={**group, "serving_ids": []}).raise_for_status()
        self.case.uid = 4
        stop = self.api.post("/api/models/targets/manage", json={
            "name": "iris", "revision": 1, "token": target["token"], "action": "stop",
        })

        # Assert
        self.assertEqual(stop.status_code, 403)
        self.assertEqual(self.api.get("/api/models/targets").json(), [])

    def test_removing_legacy_team_assignment_preserves_individual_grants(self):
        # Arrange
        self.assign_case()
        group, = self.api.get("/api/access-groups").json()
        self.assertEqual(len(group["serving_ids"]), 1)
        group.pop("endpoints")

        # Act
        self.api.put("/api/access-groups/" + group["id"], json={**group, "serving_ids": []}).raise_for_status()
        self.case.uid = 4
        team = self.submit()
        self.case.uid = 2
        individual = self.submit()

        # Assert
        self.assertEqual(team.status_code, 403)
        self.assertEqual(individual.status_code, 202)

    def test_serving_options_match_production_instances(self):
        # Arrange
        self.assign_monitors()

        # Act
        options = self.api.get("/api/access-groups/instance-options?include_serving=true").json()
        targets = self.api.get("/api/models/targets").json()
        group, = self.api.get("/api/access-groups").json()

        # Assert
        self.assertEqual(self.api.get("/api/access-groups/instance-options").json(), [])
        self.assertCountEqual([row["name"] for row in options], [t["name"] for t in targets])
        self.assertCountEqual(group["serving_ids"], [row["id"] for row in options])

    def test_assigned_instances_allow_monitoring_only(self):
        # Arrange
        self.assign_monitors()
        self.case.uid = 4

        # Act
        targets = self.api.get("/api/models/targets").json()
        pods = self.api.get("/api/models/targets/iris/1/pods")
        submit = self.submit()
        catalog = self.api.get("/api/models").json()

        # Assert
        self.assertCountEqual([row["name"] for row in targets], ["iris", "west"])
        self.assertTrue(all(not row["writable"] and not row["token"] for row in targets))
        self.assertFalse(any(row["can_view_releases"] for row in targets))
        self.assertEqual(pods.status_code, 200)
        self.assertEqual(submit.status_code, 403)
        self.assertEqual(catalog["bindings"], [])
        self.assertEqual(catalog["entries"], [])
        self.assertEqual([TargetStatus.model_validate(t) for t in catalog["targets"]],
                         [TargetStatus.model_validate(t) for t in targets])

    def test_assigned_member_with_matching_group_membership_can_deploy(self):
        # Arrange
        self.assign_monitors()
        self.case.create_use_case("production", (4,))
        self.case.uid = 4

        # Act
        targets = self.api.get("/api/models").json()["targets"]
        result = self.submit(name="west")

        # Assert
        self.assertCountEqual([row["name"] for row in targets if row["writable"]], ["west", "iris"])
        self.assertEqual(result.status_code, 202, result.text)

    def test_revoked_group_leaves_assigned_instances_read_only(self):
        # Arrange
        self.assign_monitors()
        self.case.create_use_case("production", (4,))

        # Act
        group = self.case.group
        self.api.put(f"/api/access-groups/{group['id']}", json={**group, "user_ids": [2]}).raise_for_status()
        self.case.uid = 4
        targets = self.api.get("/api/models/targets").json()

        # Assert
        self.assertCountEqual([row["name"] for row in targets], ["west", "iris"])
        self.assertFalse(any(row["writable"] for row in targets))
        self.assertEqual(self.submit(name="west").status_code, 403)

    def test_catalog_grant_alone_does_not_allow_serving(self):
        # Arrange
        self.case.create_use_case("production", (4,))
        self.case.uid = 4

        # Act
        result = self.submit()

        # Assert
        self.assertEqual(result.status_code, 403)

    def test_profile_catalog_is_not_a_second_group(self):
        # Arrange
        self.assign_monitors()
        self.case.save({**self.case.binding, "name": "other"})
        self.case.save({**self.case.binding, "name": "another"})

        # Act
        summary = self.api.get("/api/models/access").json()["4"]

        # Assert
        self.assertEqual(summary["groups"], ["support"])
        self.assertEqual(summary["profile_catalogs"], [])
        self.assertCountEqual(summary["endpoints"], ["iris", "west"])

    def test_access_summary_reports_read_only_group_instances(self):
        # Arrange
        group = self.assign_monitors()

        # Act
        access = self.api.get("/api/models/access").json()["4"]

        # Assert
        self.assertCountEqual(access["endpoints"], ["iris", "west"])
        self.assertCountEqual(access["group_endpoints"][group["id"]], ["iris", "west"])
        self.assertEqual(access["direct_endpoints"], [])

    def test_access_summary_keeps_overlapping_sources_without_double_counting(self):
        # Arrange
        group = self.assign_case()

        # Act
        access = self.api.get("/api/models/access").json()["2"]

        # Assert
        self.assertEqual(access["endpoints"], ["iris"])
        self.assertEqual(access["direct_endpoints"], ["iris"])
        self.assertEqual(access["group_endpoints"][group["id"]], ["iris"])

    def test_revoking_one_instance_preserves_the_other(self):
        # Arrange
        group = self.assign_monitors()
        west = store.get(self.db, "west")

        # Act
        self.api.put("/api/access-groups/" + group["id"], json={
            **group, "serving_ids": ["instance:" + west.identity.hex],
        }).raise_for_status()
        summary = self.api.get("/api/models/access").json()["4"]
        self.case.uid = 4
        targets = self.api.get("/api/models/targets").json()
        pods = self.api.get("/api/models/targets/iris/1/pods")

        # Assert
        self.assertEqual(summary["endpoints"], ["west"])
        self.assertEqual([row["name"] for row in targets], ["west"])
        self.assertEqual(pods.status_code, 404)

    def restrict_catalog(self, name):
        binding = {"provider": "s3", "profile_id": 1, "endpoint": "https://s3.example.org", "bucket": "metadata"}
        capacity = {"cpu": "1", "memory": "1Gi", "gpu": 0}
        self.db.merge(LocalBindingPolicyEntity(payload={
            "source_read": {"reader": binding}, "model_storage": {"files": binding},
            "sources": {"release": {"location": {"type": "s3", "bucket": "metadata", "key": "release.json"},
                                    "read_binding": "reader"}},
            "registry_pull": {"pull": {"provider": "registry", "credential": "registry"}},
            "hardware": {"cpu": {"architecture": "amd64"}},
            "targets": {name: {"source_ids": ["release"], "user_ids": [2], "model_storage": ["files"],
                               "registry_pull": ["pull"], "hardware": ["cpu"], "per_replica": capacity,
                               "total": capacity, "max_replicas": 1}},
        }))
        self.db.commit()

    def test_policy_blocks_monitor_assignment_on_either_catalog(self):
        for name in ("support", "production"):
            with self.subTest(catalog=name):
                # Arrange
                self.restrict_catalog(name)

                # Act
                response = self.api.post("/api/access-groups", json=self.monitoring_request())

                # Assert
                self.assertEqual(response.status_code, 403, response.text)

    def test_policy_change_hides_monitored_instances_on_either_catalog(self):
        # Arrange
        self.assign_monitors()
        for name in ("support", "production"):
            with self.subTest(catalog=name):
                # Act
                self.restrict_catalog(name)
                self.case.uid = 1
                summary = self.api.get("/api/models/access").json()
                self.case.uid = 4
                targets = self.api.get("/api/models/targets").json()
                pods = self.api.get("/api/models/targets/iris/1/pods")

                # Assert
                self.assertEqual(summary.get("4", {}).get("endpoints", []), [])
                self.assertEqual(targets, [])
                self.assertEqual(pods.status_code, 404)

    def test_replaced_instance_does_not_inherit_grants(self):
        # Arrange
        url = "/api/access-groups"
        option, = self.api.get(url + "/instance-options?include_serving=true").json()
        data = {"name": "Ops", "use_case": "ops", "user_ids": [4], "serving_ids": [option["id"]]}
        group = self.api.post(url, json=data).json()
        target = store.get(self.db, "iris")
        # Act
        target.identity = uuid4()
        self.db.commit()
        update = self.api.put(url + "/" + group["id"], json=group)

        # Assert
        self.assertEqual(update.status_code, 409)
        self.case.uid = 4
        self.assertEqual(self.api.get("/api/models/targets").json(), [])

    def _assign_governed_instance(self):
        self.enterContext(patch.object(admission, "review_targets", return_value={"external"}))
        endpoint = self.enterContext(patch("app.services.production_rollout.endpoint"))
        self.enterContext(patch("app.services.production_rollout.live_releases", return_value={}))
        endpoint.return_value.namespace = "serve"
        endpoint.return_value.deployment = "blue"
        options = self.api.get("/api/access-groups/instance-options?include_serving=true").json()
        key = next(row["id"] for row in options if row["name"] == "external")
        self.api.post("/api/access-groups", json={
            "name": "Ops", "use_case": "ops", "user_ids": [4], "serving_ids": [key],
        }).raise_for_status()
        return endpoint.return_value

    def test_governed_instance_assignment_grants_monitoring_without_catalog_access(self):
        # Arrange
        self._assign_governed_instance()
        self.case.uid = 4

        # Act
        target, = self.api.get("/api/models/targets").json()
        initial = self.api.get("/api/models").json()

        # Assert
        self.assertEqual([TargetStatus.model_validate(t) for t in initial["targets"]],
                         [TargetStatus.model_validate(target)])
        self.assertFalse(target["can_view_releases"])
        self.assertNotIn("external", initial["review_targets"])
        self.assertEqual(target["name"], "external")
        self.assertFalse(target["writable"])
        self.assertNotIn("external", initial["use_cases"])

    def test_explicit_governed_assignment_counts_once(self):
        # Arrange
        self._assign_governed_instance()

        # Act
        summary = self.api.get("/api/models/access").json()["4"]

        # Assert
        self.assertEqual(summary["endpoints"], ["external"])

    def test_replacement_governed_instance_does_not_inherit_grants(self):
        # Arrange
        endpoint = self._assign_governed_instance()
        self.case.uid = 4

        # Act
        endpoint.deployment = "green"
        targets = self.api.get("/api/models/targets").json()

        # Assert
        self.assertEqual(targets, [])

    def test_single_team_member_can_deploy_own_import(self):
        self.assign_case(users=(4,))
        row = store.release(self.db, "production", FIRST)
        row.actor_id = 4
        self.db.add(row)
        self.db.commit()
        self.case.uid = 4

        response = self.submit()

        self.assertEqual(response.status_code, 202, response.text)
        self.assertNotIn("peer_review", response.json())

    def test_community_rejects_removed_approval_options(self):
        group = self.api.post("/api/access-groups", json={
            "name": "Production", "use_case": "production",
            "user_ids": [2, 4], "endpoints": {"iris": "review"},
        })
        self.assertEqual(group.status_code, 422)
        self.assertEqual(self.submit(approve_deployment=True).status_code, 422)

    def test_legacy_review_assignment_does_not_grant_direct_team_access(self):
        group = self.assign_case()
        case = self.db.get(UseCaseEntity, "production")
        case.endpoints = {key: "review" for key in case.endpoints}
        self.db.add(case)
        self.db.commit()

        listed = self.api.get("/api/access-groups").json()
        self.assertEqual(next(g for g in listed if g["id"] == group["id"])["endpoints"], {})
        self.case.uid = 4
        self.assertEqual(self.submit().status_code, 403)

        self.case.uid = 1
        self.api.put("/api/access-groups/" + group["id"], json=group).raise_for_status()
        self.case.uid = 4
        self.assertEqual(self.submit().status_code, 202)

    access_path = "/api/models/targets/iris/access"
    internal = {"access_mode": "internal"}
    access_result = {**internal, "url": "http://iris", "internal_url": "http://iris"}

    def arrange_access(self, *, retiring=0, serving_ids=False):
        target, _ = self.active_target()
        target.service_uid = "service-id"
        target.retiring = retiring
        store.save(self.db, target)
        group = self.assign_production() if serving_ids else self.assign_case()
        self.case.uid = 4
        return group

    def test_serving_id_assignment_enables_network_controls(self):
        # Arrange
        self.arrange_access(serving_ids=True)

        # Act
        target, = self.api.get("/api/models/targets").json()

        # Assert
        self.assertTrue(target["can_manage_access"])

    def test_serving_id_assignment_allows_access_update(self):
        # Arrange
        self.arrange_access(serving_ids=True)
        apply = self.enterContext(patch.object(admission.access, "apply_access", return_value=self.access_result))

        # Act
        result = self.api.put(self.access_path, json=self.internal)

        # Assert
        self.assertEqual(result.status_code, 200, result.text)
        apply.assert_called_once()

    def test_direct_grant_viewer_and_admin_cannot_manage_group_network(self):
        # Arrange
        self.arrange_access(serving_ids=True)
        for uid in (1, 2, 3):
            with self.subTest(uid=uid):
                self.case.uid = uid

                # Act
                result = self.api.put(self.access_path, json=self.internal)

                # Assert
                self.assertEqual(result.status_code, 403)

    def test_access_requires_an_assigned_member(self):
        # Arrange
        self.arrange_access()
        for uid in (1, 3):
            with self.subTest(uid=uid):
                self.case.uid = uid

                # Act
                result = self.api.put(self.access_path, json=self.internal)

                # Assert
                self.assertEqual(result.status_code, 403)

    def test_member_cannot_choose_another_hostname(self):
        # Arrange
        self.arrange_access()

        # Act
        result = self.api.put(self.access_path, json={"ingress_host": "another"})

        # Assert
        self.assertEqual(result.status_code, 400)

    def test_member_can_manage_access_while_an_old_revision_retires(self):
        # Arrange
        self.arrange_access(retiring=2)
        apply = self.enterContext(patch.object(admission.access, "apply_access", return_value=self.access_result))
        lock = self.enterContext(patch.object(store, "lock", wraps=store.lock))

        # Act
        result = self.api.put(self.access_path, json=self.internal)

        # Assert
        self.assertEqual(result.status_code, 200, result.text)
        lock.assert_called_once()
        apply.assert_called_once()
        self.assertEqual(apply.call_args.args[2].service_uid, "service-id")

    def test_access_read_during_cleanup_does_not_lock_the_target(self):
        # Arrange
        self.arrange_access(retiring=2)
        lock = self.enterContext(patch.object(store, "lock", wraps=store.lock))
        self.enterContext(patch.object(admission.access, "read_instance_access", return_value=self.access_result))

        # Act
        result = self.api.get(self.access_path)

        # Assert
        self.assertEqual(result.status_code, 200, result.text)
        lock.assert_not_called()

    def test_access_status_remains_editable_while_draining(self):
        # Arrange
        self.arrange_access(retiring=2)

        # Act
        status = self.api.get("/api/models/targets").json()[0]

        # Assert
        self.assertTrue(status["can_manage_access"])

    def arrange_stop(self):
        self.arrange_access()
        self.case.uid = 1
        token = self.api.get("/api/models/targets").json()[0]["token"]
        self.api.post("/api/models/targets/manage", json={
            "name": "iris", "revision": 1, "action": "stop", "token": token,
        }).raise_for_status()
        self.case.uid = 4

    def test_stop_blocks_access_edits_before_service_deletion(self):
        # Arrange
        self.arrange_stop()
        apply = self.enterContext(patch.object(admission.access, "apply_access"))

        # Act
        result = self.api.put(self.access_path, json=self.internal)

        # Assert
        self.assertEqual(result.status_code, 409)
        apply.assert_not_called()

    def test_stopping_endpoint_does_not_offer_access_edits(self):
        # Arrange
        self.arrange_stop()

        # Act
        status = self.api.get("/api/models/targets").json()[0]

        # Assert
        self.assertFalse(status["can_manage_access"])

    def test_revocation_removes_model_access(self):
        # Arrange
        group = self.arrange_access()
        self.case.uid = 1
        self.api.put("/api/access-groups/" + group["id"], json={
            **group, "user_ids": [2],
        }).raise_for_status()
        self.case.uid = 4
        for method, data in (("GET", None), ("PUT", self.internal)):
            with self.subTest(method=method):
                # Act
                result = self.api.request(method, self.access_path, json=data)

                # Assert
                self.assertEqual(result.status_code, 403)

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

    def active_target(self):
        self.submit().raise_for_status()
        target = store.lock(self.db, "iris")
        target.applied = target.ready = 1
        change = store.operation(self.db, "iris", 1)
        change.phase, change.workload_uid, change.generation = "Ready", "uid", 1
        store.save(self.db, target, change)
        return target, change

    def test_scale_rejects_viewer_missing_grant_wrong_target_and_governed_writes(self):
        # Arrange
        target, _ = self.active_target()
        token = self.api.get("/api/models/targets").json()[0]["token"]
        body = dict(name="iris", revision=1, action="scale", replicas=3, token=token)
        path = "/api/models/targets/manage"

        # Act
        self.case.uid = 3
        viewer = self.api.post(path, json=body)
        self.case.uid = 4
        unassigned = self.api.post(path, json=body)
        self.case.uid = 2
        unknown = self.api.post(path, json={**body, "name": "other"})
        override = self.api.post(path, json={**body, "deployment": "other"})
        forbidden = self.api.post(path, json={**body, "action": "stop"})
        self.case.uid = 1
        with patch.dict(os.environ, TRITON_ENTERPRISE_TARGETS="iris"):
            governed = self.api.post(path, json=body)
        target.writer = "enterprise"
        store.save(self.db, target)
        private = self.api.post(path, json=body)

        # Assert
        for result in (viewer, unassigned, unknown, forbidden, governed, private):
            self.assertEqual(result.status_code, 403, result.text)
        self.assertEqual(override.status_code, 422)
        self.assertEqual(store.lock(self.db, "iris").replicas, 1)

    def test_scale_requires_current_generation_bounded_count_and_declared_models(self):
        # Arrange
        target, change = self.active_target()
        self.case.uid = 2
        status = self.api.get("/api/models/targets").json()[0]
        change.generation += 1
        store.save(self.db, target, change)

        # Act
        stale = self.manage("scale", replicas=3, token=status["token"])
        invalid = [self.manage("scale", replicas=n) for n in (0, 33, True, 2.5, "2")]
        entry = release(FIRST).snapshot
        entry["release"]["spec"]["models"] = []
        with patch.object(admission, "pinned", return_value=entry):
            empty = self.manage("scale", replicas=3)

        # Assert
        self.assertIsNone(status["users"])
        self.assertIsNone(status["rotations"])
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(empty.status_code, 409)
        self.assertTrue(all(result.status_code == 422 for result in invalid))
        self.assertEqual(store.lock(self.db, "iris").replicas, 1)

    def test_member_scale_conflict_and_partial_scheduling_preserve_active_release(self):
        # Arrange
        target, change = self.active_target()
        self.case.uid = 2
        engine = executor.Executor(MagicMock(), target)
        engine.apps = MagicMock()
        engine.core = MagicMock()
        obj = engine.apps.read_namespaced_deployment.return_value
        obj.metadata.labels = obj.spec.selector.match_labels = engine.selector(1)
        obj.metadata.annotations = {executor.RELEASE: FIRST}
        obj.metadata.uid, obj.metadata.generation = "uid", 2
        obj.spec.replicas, obj.status.ready_replicas = 3, 2

        # Act
        accepted = self.manage("scale", replicas=3)
        self.case.uid = 1
        conflict = self.manage("scale", replicas=2)
        self.db.expire_all()
        engine.reconcile(self.db, change)
        store.save(self.db, target, change)
        observed = self.api.get("/api/models/targets").json()[0]

        # Assert
        self.assertEqual(accepted.json()["phase"], "Scaling")
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual((observed["phase"], observed["ready"], observed["replicas"]), ("Degraded", 2, 3))
        resources = release(FIRST).snapshot["release"]["spec"]["resourcesPerReplica"]
        self.assertEqual(observed["cpu_request"], resources["requests"]["cpu"])
        self.assertEqual(observed["memory_request"], resources["requests"]["memory"])
        self.assertEqual(observed["gpu_request"], resources["gpuCount"])
        self.assertIn("capacity", observed["detail"])
        self.assertEqual((observed["active"], observed["applied"]), (FIRST, 1))
        engine.apps.patch_namespaced_deployment_scale.assert_not_called()
        self.assertEqual(engine.core.mock_calls, [])

    def serving_worker(self, target):
        engine = executor.Executor(MagicMock(), target)
        self.enterContext(patch.object(worker, "Executor", return_value=engine))
        engine.apps = MagicMock()
        engine.core = MagicMock()
        engine.core.read_namespaced_service.return_value = None
        obj = engine.apps.read_namespaced_deployment.return_value
        obj.metadata.labels = obj.spec.selector.match_labels = engine.selector(1)
        obj.metadata.annotations = {executor.RELEASE: FIRST}
        obj.metadata.uid, obj.metadata.generation = "uid", 2
        obj.spec.replicas = obj.status.ready_replicas = 1
        return engine, obj

    def test_generation_conflict_returns_to_live_state_and_allows_reviewed_retry(self):
        # Arrange
        target, change = self.active_target()
        engine, obj = self.serving_worker(target)
        obj.spec.replicas = obj.status.ready_replicas = 2
        self.manage("scale", replicas=3).raise_for_status()

        # Act
        worker.tick(self.db, MagicMock(), "iris")
        worker.tick(self.db, MagicMock(), "iris")
        observed = self.api.get("/api/models/targets").json()[0]
        retry = self.manage("scale", replicas=3)

        # Assert
        engine.apps.patch_namespaced_deployment_scale.assert_not_called()
        self.assertEqual((observed["phase"], observed["ready"], observed["replicas"]), ("Ready", 2, 2))
        self.assertIn("generation changed", observed["detail"])
        self.assertEqual(change.generation, 2)
        self.assertEqual(retry.json()["phase"], "Scaling")

    def test_scale_worker_rejects_replacement_before_recovering_generation(self):
        # Arrange
        target, change = self.active_target()
        engine, obj = self.serving_worker(target)
        obj.metadata.uid = "replacement"
        self.manage("scale", replicas=3).raise_for_status()

        # Act
        worker.tick(self.db, MagicMock(), "iris")

        # Assert
        engine.apps.patch_namespaced_deployment_scale.assert_not_called()
        self.assertEqual((change.workload_uid, change.generation), ("uid", 1))
        self.assertIn("replaced", change.detail)

    def test_member_scales_live_revision_after_failed_candidate_without_losing_failure(self):
        # Arrange
        target, active = self.active_target()
        active.generation = None
        store.save(self.db, target, active)
        self.submit(digest=SECOND, revision=1).raise_for_status()
        candidate = store.operation(self.db, "iris", 2)
        candidate.phase, candidate.detail = "Failed", "Startup failed."
        store.save(self.db, target, candidate)
        engine, obj = self.serving_worker(target)
        self.case.uid = 2

        # Act
        worker.tick(self.db, MagicMock(), "iris")
        before = self.api.get("/api/models/targets").json()[0]
        accepted = self.manage("scale", replicas=3)
        concurrent = self.submit(digest=SECOND, revision=2)
        stale = self.submit(digest=FIRST, revision=1)
        self.case.uid = 1
        stop = self.manage("stop")
        worker.tick(self.db, MagicMock(), "iris")
        obj.spec.replicas = obj.status.ready_replicas = 3
        obj.metadata.generation = 3
        worker.tick(self.db, MagicMock(), "iris")
        observed = self.api.get("/api/models/targets").json()[0]

        # Assert
        self.assertTrue(before["token"])
        self.assertEqual(before["memory_floor"], "128Mi")
        self.assertEqual(accepted.json()["phase"], "Scaling")
        self.assertEqual((concurrent.status_code, stale.status_code, stop.status_code), (409, 409, 409))
        engine.apps.patch_namespaced_deployment_scale.assert_called_once()
        self.assertEqual(engine.apps.patch_namespaced_deployment_scale.call_args.args[0], f"{engine.name}-1")
        self.assertEqual((observed["active"], observed["applied"], observed["ready"]), (FIRST, 1, 3))
        self.assertEqual((observed["phase"], observed["detail"]), ("Failed", "Startup failed."))
        self.assertEqual((active.generation, candidate.generation), (3, None))

    def test_scale_stop_and_delete_require_worker_cleanup(self):
        target, change = self.active_target()
        self.case.uid = 2
        self.manage("scale", replicas=3).raise_for_status()
        self.case.uid = 1
        self.db.expire_all()
        engine = executor.Executor(MagicMock(), target)
        engine.apps = MagicMock()
        obj = engine.apps.read_namespaced_deployment.return_value
        obj.metadata.labels = obj.spec.selector.match_labels = engine.selector(1)
        obj.metadata.annotations = {executor.RELEASE: FIRST}
        obj.metadata.uid = "uid"
        obj.metadata.generation = 1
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

    def record_version(self, version, parent=None, *, breaking=False, origin=None):
        key = "sha256:" + str(version) * 64
        row = store.release(self.db, "production", key) or release(key)
        row.snapshot = {**row.snapshot, "lineage": {
            "origin": {"record_id": str(origin or version)},
            "replaces_release": {"record_id": str(parent)} if parent else None,
            "handoff": {"breaking_api_change": breaking},
        }}
        self.db.add(row)
        self.db.commit()
        return key

    def live_version(self, key):
        self.submit(digest=key).raise_for_status()
        target = store.lock(self.db, "iris")
        target.applied = 1
        operation = store.operation(self.db, "iris", 1)
        operation.phase = "Ready"
        store.save(self.db, target, operation)

    def test_legacy_breaking_update_requires_explicit_acknowledgement(self):
        # Arrange
        self.active_target()
        entry = store.release(self.db, "production", SECOND)
        entry.snapshot = {**entry.snapshot, "lineage": {"handoff": {"breaking_api_change": True}}}
        self.db.add(entry)
        self.db.commit()

        # Act
        result = self.submit(revision=1, digest=SECOND)

        # Assert
        self.assertEqual(result.status_code, 409)

    def test_restore_requires_consent(self):
        # Arrange
        self.record_version(1)
        self.record_version(2, 1, breaking=True)
        self.live_version(SECOND)

        # Act
        result = self.submit(revision=1, digest=FIRST)

        # Assert
        self.assertEqual(result.status_code, 409)

    def test_restore_with_consent_is_accepted(self):
        # Arrange
        self.record_version(1)
        self.record_version(2, 1, breaking=True)
        self.live_version(SECOND)

        # Act
        result = self.submit(revision=1, digest=FIRST, accept_breaking_change=True)

        # Assert
        self.assertEqual(result.status_code, 202, result.text)

    def test_breaking_boundary_in_either_direction_and_across_sibling_branches(self):
        # Arrange
        root = self.record_version(1)
        changed = self.record_version(2, 1, breaking=True)
        hotfix = self.record_version(3, 2)
        patch_a = self.record_version(4, 1)
        patch_b = self.record_version(5, 1)
        other = self.record_version(6, 1, breaking=True)
        target = store.lock(self.db, "iris")

        # Act
        paths = {key: admission.changes_for(self.db, target, key).paths
                 for key in (root, changed, hotfix, patch_a)}

        # Assert
        self.assertEqual(paths[root][hotfix], [changed])
        self.assertEqual(paths[hotfix][root], [changed])
        self.assertEqual(paths[changed][patch_a], [changed])
        self.assertEqual(paths[patch_a][hotfix], [changed])
        self.assertEqual(paths[hotfix][other], [changed, other])
        self.assertNotIn(patch_b, paths[patch_a])
        self.assertNotIn(changed, paths[hotfix])

    def test_target_status_includes_the_crossed_release_for_the_restore_note(self):
        # Arrange
        self.record_version(1)
        self.record_version(2, 1, breaking=True)
        self.live_version(SECOND)

        # Act
        status = self.api.get("/api/models/targets").json()[0]

        # Assert
        self.assertEqual(status["breaking_releases"], [FIRST])
        self.assertEqual(status["breaking_paths"], {FIRST: [SECOND]})

    def test_submit_cannot_bypass_consent_on_a_different_branch(self):
        # Arrange
        self.record_version(1)
        self.record_version(2, 1, breaking=True)
        patch_version = self.record_version(3, 1)
        self.live_version(SECOND)

        # Act
        result = self.submit(revision=1, digest=patch_version)

        # Assert
        self.assertEqual(result.status_code, 409)
        self.assertIn("breaking", result.json()["detail"])

    def test_missing_intermediate_release_blocks_even_an_acknowledged_switch(self):
        # Arrange
        self.record_version(1)
        third = self.record_version(3, 2)
        self.live_version(FIRST)

        # Act
        result = self.submit(revision=1, digest=third, accept_breaking_change=True)

        # Assert
        self.assertEqual(result.status_code, 409)
        self.assertIn(third, self.api.get("/api/models/targets").json()[0]["blocked_releases"])

    def test_duplicate_origin_cannot_resolve_a_predecessor(self):
        # Arrange
        self.record_version(1)
        self.record_version(2, 1, breaking=True)
        self.record_version(3, 1, origin=2)
        fourth = self.record_version(4, 2)
        self.live_version(FIRST)

        # Act
        result = self.submit(revision=1, digest=fourth, accept_breaking_change=True)

        # Assert
        self.assertEqual(result.status_code, 409)

    def test_cycle_is_not_a_valid_path(self):
        # Arrange
        self.record_version(1, 2)
        self.record_version(2, 1)
        self.live_version(FIRST)

        # Act
        result = self.submit(revision=1, digest=SECOND)

        # Assert
        self.assertEqual(result.status_code, 409)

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
        self.assertTrue(response["targets"][0]["can_view_releases"])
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
    def setUp(self):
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
        self.engine = engine

    def test_concurrent_scaling_has_one_writer(self):
        # Arrange
        with Session(self.engine) as db:
            admission.submit(db, {}, ServeRelease(name="iris", digest=FIRST, revision=0))
            target = store.lock(db, "iris")
            target.applied = 1
            change = store.operation(db, "iris", 1)
            change.phase, change.workload_uid, change.generation = "Ready", "uid", 1
            store.save(db, target, change)
            token = admission.management(db, target)["token"]
        gate = Barrier(2)

        def scale(count):
            request = admission.ManageTarget(name="iris", revision=1, action="scale", replicas=count, token=token)
            with Session(self.engine) as db:
                gate.wait(timeout=10)
                try:
                    return admission.manage(db, {}, request).phase
                except ConflictError:
                    return "Conflict"

        # Act
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(scale, [2, 3]))

        # Assert
        self.assertCountEqual(outcomes, ["Scaling", "Conflict"])

    def test_concurrent_releases_have_one_writer(self):
        # Arrange
        engine = self.engine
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
