"""Opt-in real Triton test. Only uses a disposable namespace in the minikube context."""

import json
import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from kubernetes import client, config  # type: ignore[import-untyped]

from app.db.entities import UserEntity
from app.repositories import model_import
from app.services import production_rollout as rollout
from tests import test_model_import
from tests.rollout_publication import IMAGE, Publication, input_name
from tests.test_validation_contracts import data


@unittest.skipUnless(os.getenv("RUN_MINIKUBE_ROLLOUT") == "1", "requires Minikube with cached Triton")
class MinikubeRollout(unittest.TestCase):
    def test_same_service_breaking_change_and_rollback(self):
        # Arrange
        ns = "lineage-" + uuid4().hex[:10]
        with config.new_client_from_config(context="minikube") as kube:
            core = client.CoreV1Api(kube)
            apps = client.AppsV1Api(kube)
            core.create_namespace({"metadata": {"name": ns}})
            print(ns, flush=True)
            try:
                self.exercise(ns, core, apps)
            finally:
                core.delete_namespace(ns)

    def exercise(self, ns, core, apps):
        directory = Path(self.enterContext(TemporaryDirectory()))
        endpoint = os.environ["CANDIDATE_IMPORT_TEST_S3_ENDPOINT"]
        ca = Path(os.environ["AWS_CA_BUNDLE"]).read_text()
        credentials = {name: os.environ[name] for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY")}
        core.create_namespaced_secret(ns, {"metadata": {"name": "reader"}, "stringData": credentials})
        core.create_namespaced_secret(ns, {"metadata": {"name": "ca"}, "stringData": {"ca.crt": ca}})
        producer = Publication(directory, ns)
        self.addCleanup(producer.client.close)
        case = test_model_import.ImportTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.create_use_case()
        case.save({**case.binding, "users": [2, 3, 4], "target": "iris", "bucket": ns, "endpoint": endpoint, "ca": ca,
                   "username": credentials["AWS_ACCESS_KEY_ID"], "password": credentials["AWS_SECRET_ACCESS_KEY"]})
        # The digest is preloaded on the isolated node. Do not require external NGC credentials.
        self.enterContext(patch("app.services.model_import.verify_image",
                                side_effect=lambda image, _: self.assertEqual(image, IMAGE)))
        targets = {"iris": {"namespace": ns, "deployment": "iris", "image_prefix": IMAGE.partition("@")[0],
                            "runtime": data("manifest")["supportedTargets"][0],
                            "storage": {"bucket": ns, "prefix": "prod", "endpoint": endpoint,
                                        "secret_name": "reader", "ca_secret_name": "ca"}}}
        (directory / "targets.json").write_text(json.dumps(targets))
        self.enterContext(patch.dict(os.environ, TRITON_ROLLOUT_TARGETS_FILE=str(directory / "targets.json"),
                                     TRITON_GATE_POLICY_FILE=str(directory / "policy.json")))
        self.enterContext(patch.object(rollout.kubernetes_client, "api_client",
                                       side_effect=lambda: config.new_client_from_config(context="minikube")))
        case.session.add(UserEntity(id=5, name="Other group", role="member", email="5@example.org"))
        case.session.commit()
        releases = {}
        for version in (2, 3, 4):
            case.uid = 2
            request = {"target": "iris", "metadata": "releases", "link": producer.publish(version)}
            preview = case.api.post("/api/models/test", json=request)
            preview.raise_for_status()
            request["expected_hash"] = preview.json()["entry"]["object"]["content_hash"]
            imported = case.api.post("/api/models/import", json=request)
            self.assertEqual(imported.status_code, 200, imported.text)
            releases[version] = imported.json()["entry"]["digest"]
        case.uid = 4
        active = model_import.release(case.session, "iris", releases[2])
        original = rollout.render(case.session, {"email": "4@example.org"}, active, rollout.endpoint("iris"))
        original["metadata"]["labels"] = {"app": "iris"}
        original["spec"]["containers"][0]["ports"] = [{"name": "http", "containerPort": 8000}]
        apps.create_namespaced_deployment(ns, {
            "metadata": {"name": "iris", "annotations": {rollout.CURRENT: releases[2], rollout.TARGET: "iris"}},
            "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "iris"}}, "template": original},
        })
        service = core.create_namespaced_service(ns, {"metadata": {"name": "iris"}, "spec": {
            "selector": {"app": "iris"}, "ports": [{"port": 8000, "targetPort": "http"}],
        }})

        def verify(version):
            for _ in range(48):
                live = apps.read_namespaced_deployment("iris", ns)
                if rollout.status(live) == "ready":
                    try:
                        result = core.api_client.call_api(
                            f"/api/v1/namespaces/{ns}/services/iris:8000/proxy/v2/models/iris/infer", "POST",
                            body={"inputs": [{"name": input_name(version), "shape": [1],
                                              "datatype": "INT32", "data": [10]}]},
                            response_type="object", auth_settings=["BearerToken"], _return_http_data_only=True,
                        )
                    except client.ApiException:
                        time.sleep(2)
                        continue
                    self.assertEqual(result["outputs"][0]["data"], [10 + version])
                    self.assertEqual(service.metadata.uid, core.read_namespaced_service("iris", ns).metadata.uid)
                    catalog = case.api.get("/api/models")
                    catalog.raise_for_status()
                    self.assertEqual(catalog.json()["live"]["iris"], {"digest": releases[version], "status": "ready"})
                    print(service.spec.cluster_ip, version, result, flush=True)
                    return live
                time.sleep(2)
            self.fail(f"Timed out checking {ns} v{version}")

        verify(2)
        for version in (3, 2, 4):
            request = {"target": "iris", "digest": releases[version]}
            review = case.api.post("/api/models/review", json=request)
            self.assertEqual(review.status_code, 200, review.text)
            self.assertTrue(review.json()["breaking"])

            # Act
            payload = {**request, "review": review.json()["review"], "approve": True, "accept_breaking_change": True}
            for uid in (1, 2, 3, 5):
                case.uid = uid
                denied = case.api.post("/api/models/approve", json=payload)
                self.assertEqual(denied.status_code, 403, denied.text)
            case.uid = 4
            approval = case.api.post("/api/models/approve", json=payload)

            # Assert
            self.assertEqual(approval.status_code, 200, approval.text)
            live = verify(version)
            self.assertEqual(live.metadata.annotations["triton-control/approved-by"], "4")
