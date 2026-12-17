"""Opt-in, disposable Minikube and TLS S3. Exercise real Triton behind a stable Service."""

import os
import subprocess
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import yaml  # type: ignore[import-untyped]
from kubernetes import client, config  # type: ignore[import-untyped]

from app.services.serving.worker import tick
from tests import test_model_import
from tests.serving_publication import IMAGE, Publication, input_name


@unittest.skipUnless(os.getenv("RUN_COMMUNITY_MINIKUBE") == "1", "requires Minikube and disposable S3")
class CommunityMinikube(unittest.TestCase):
    def setUp(self):
        self.ns = "serving-" + uuid4().hex[:10]
        self.kube = self.enterContext(config.new_client_from_config(context="minikube"))
        self.core = client.CoreV1Api(self.kube)
        self.core.create_namespace({"metadata": {"name": self.ns}})
        self.addCleanup(self.core.delete_namespace, self.ns)
        self.worker = self.worker_client()
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, TRITON_SERVING_NAMESPACE=self.ns))
        self.enterContext(
            patch("app.services.model_import.verify_image", side_effect=lambda image, _: self.assertEqual(image, IMAGE))
        )
        self.case = test_model_import.ImportTests()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.case.save(
            {
                **self.case.binding,
                "target": "iris",
                "bucket": self.ns,
                "endpoint": os.environ["CANDIDATE_IMPORT_TEST_S3_ENDPOINT"],
                "ca": Path(os.environ["AWS_CA_BUNDLE"]).read_text(),
                "username": os.environ["SERVING_TEST_READER"],
                "password": os.environ["SERVING_TEST_PASSWORD"],
            }
        )
        self.producer = Publication(directory, self.ns)
        self.addCleanup(self.producer.client.close)

    def worker_client(self):
        """Install the chart's exact worker rules in the temporary namespace."""
        chart = Path(__file__).resolve().parents[2] / "charts/triton-control"
        rendered = subprocess.check_output(
            [
                "helm",
                "template",
                "test",
                str(chart),
                "-f",
                str(chart / "values-production.yaml"),
                "--set",
                "app.generateSigningSecrets=true",
                "--set",
                "communityServing.namespace=" + self.ns,
                "--show-only",
                "templates/serving-worker.yaml",
            ]
        )
        docs = {obj["kind"]: obj for obj in yaml.safe_load_all(rendered) if obj}
        role = docs["Role"]
        binding = docs["RoleBinding"]
        binding["subjects"][0]["namespace"] = self.ns
        name = binding["subjects"][0]["name"]
        self.core.create_namespaced_service_account(self.ns, {"metadata": {"name": name}})
        rbac = client.RbacAuthorizationV1Api(self.kube)
        rbac.create_namespaced_role(self.ns, role)
        rbac.create_namespaced_role_binding(self.ns, binding)
        token = self.core.create_namespaced_service_account_token(
            name,
            self.ns,
            {"spec": {"expirationSeconds": 600}},
        )
        cfg = client.Configuration()
        cfg.host = self.kube.configuration.host
        cfg.ssl_ca_cert = self.kube.configuration.ssl_ca_cert
        cfg.api_key = {"authorization": "Bearer " + token.status.token}
        return self.enterContext(client.ApiClient(cfg))

    def post(self, path, body):
        result = self.case.api.post("/api/models/" + path, json=body)
        self.assertTrue(result.is_success, result.text)
        return result.json()

    def publish(self, version):
        req = {"target": "iris", "metadata": "releases", "link": self.producer.publish(version)}
        preview = self.post("test", req)
        result = self.post("import", {**req, "expected_hash": preview["entry"]["object"]["content_hash"]})
        return result["entry"]["digest"]

    def deploy(self, digest, revision):
        self.post("serve", {"name": "iris", "digest": digest, "revision": revision})
        for _ in range(60):
            tick(self.case.session, self.worker, "iris")
            item = self.case.api.get("/api/models").json()["targets"][0]
            self.assertNotEqual(item["phase"], "Failed", item["detail"])
            if item["phase"] == "Ready":
                self.assertEqual(item["active"], digest)
                tick(self.case.session, self.worker, "iris")
                return item["endpoint"].split("//")[1].split(".")[0]
            time.sleep(2)
        self.fail(f"Timed out waiting for {item}")

    def infer(self, service, version):
        result = self.kube.call_api(
            f"/api/v1/namespaces/{self.ns}/services/{service}:8000/proxy/v2/models/iris/infer",
            "POST",
            body={"inputs": [{"name": input_name(version), "shape": [1], "datatype": "INT32", "data": [10]}]},
            response_type="object",
            auth_settings=["BearerToken"],
            _return_http_data_only=True,
        )
        return result["outputs"][0]["data"][0]

    def test_restore_keeps_the_endpoint(self):
        # Arrange
        first, second = self.publish(2), self.publish(3)
        self.post("targets", {"name": "iris", "catalog": "iris", "namespace": self.ns, "digest": first, "users": [2]})
        self.case.uid = 2

        # Act
        results = []
        for revision, (digest, version) in enumerate(((first, 2), (second, 3), (first, 2))):
            service = self.deploy(digest, revision)
            uid = self.core.read_namespaced_service(service, self.ns).metadata.uid
            results.append((uid, self.infer(service, version)))
            print(results[-1], flush=True)

        # Assert
        self.assertEqual(len({uid for uid, _ in results}), 1)
        self.assertEqual([value for _, value in results], [12, 13, 12])
