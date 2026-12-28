"""Opt-in, disposable Minikube and TLS S3. Exercise real Triton behind a stable Service."""

import json
import os
import subprocess
import time
import unittest
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import yaml  # type: ignore[import-untyped]
from kubernetes import client, config  # type: ignore[import-untyped]

from app.services.serving.worker import tick
from tests import test_model_import
from tests.serving_publication import IMAGE, Publication, input_name
from tests.test_validation_contracts import data


@unittest.skipUnless(os.getenv("RUN_COMMUNITY_MINIKUBE") == "1", "requires Minikube and disposable S3")
class CommunityMinikube(unittest.TestCase):
    def setUp(self):
        self.ns = "serving-" + uuid4().hex[:10]
        self.kube = self.enterContext(config.new_client_from_config(context="minikube"))
        self.core = client.CoreV1Api(self.kube)
        self.core.create_namespace({"metadata": {"name": self.ns}})
        self.addCleanup(self.core.delete_namespace, self.ns)
        self.worker = self.worker_client()
        self.enterContext(patch("app.services.serving.quota.api_client", return_value=nullcontext(self.kube)))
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
        docs = {obj["kind"]: obj for obj in yaml.safe_load_all(rendered)
                if obj and obj["metadata"]["name"].endswith("-serving")}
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

    def publish(self, version, **options):
        req = {"target": "iris", "metadata": "releases", "link": self.producer.publish(version, **options)}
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

    def infer(self, service, version, name="iris"):
        model_path = "iris" if name == "iris" else f"{name}/versions/{version}"
        result = self.kube.call_api(
            f"/api/v1/namespaces/{self.ns}/services/{service}:8000/proxy/v2/models/{model_path}/infer",
            "POST",
            body={"inputs": [{"name": input_name(version), "shape": [1], "datatype": "INT32", "data": [10]}]},
            response_type="object",
            auth_settings=["BearerToken"],
            _return_http_data_only=True,
        )
        return result["outputs"][0]["data"][0]

    def shared_fixture(self):
        manifest = data("manifest")
        envelope = data("evidence")
        settings = {
            "runtime": {**manifest["supportedTargets"][0], "tritonVersion": "2.70.0"},
            "capacity": {"cpu": "6", "memory": "12Gi"},
            "selector": {"kubernetes.io/hostname": "minikube"},
            "validation": {
                "identity": envelope["policy"],
                "issuers": {envelope["issuer"]: self.producer.key.public_key().public_bytes_raw().hex()},
                "evaluator": manifest["evaluator"], "requiredCriteria": manifest["criteria"],
                "maxValiditySeconds": 7200,
            },
        }
        self.enterContext(patch.dict(os.environ, TRITON_SHARED_MODELS=json.dumps({"iris": settings})))
        first = self.publish(1, name="fraud")
        churn = self.publish(3, name="churn")
        second = self.publish(2, name="fraud")
        self.post("targets", {"name": "iris", "catalog": "iris", "namespace": self.ns, "digest": first, "users": [2]})
        self.case.uid = 2
        return first, churn, second

    def change_models(self, revision, **kwargs):
        change = {"name": "iris", "revision": revision, **kwargs}
        review = self.post("targets/preview", change)
        self.post("targets/apply", {"change": change, "token": review["token"],
                                    "accept_interruption": change.get("strategy") == "pause"})

    def wait_for_models(self, expected="Ready", *, require_ready=False):
        phase = ""
        for _ in range(120):
            tick(self.case.session, self.worker, "iris")
            item = self.case.api.get("/api/models/targets").json()[0]
            if item["phase"] != phase:
                phase = item["phase"]
                print(self.ns, item["revision"], phase, item["detail"], flush=True)
            if phase == expected:
                if not require_ready or item["ready"] == item["replicas"]:
                    tick(self.case.session, self.worker, "iris")
                    return item
            else:
                self.assertNotEqual(phase, "Failed", item["detail"])
            time.sleep(1)
        self.fail(f"Timed out in {phase}")

    def test_local_paths_for_two_model_repositories(self):
        from tests.serving_publication import model

        def local_model(version):
            files = model(version)
            files["iris/config.pbtxt"] += (
                '\nparameters { key: "engine_dir" value: { string_value: "' + str(version) + '" } }'
            ).encode()
            files["iris/1/model.py"] = files["iris/1/model.py"].replace(
                b"    def execute", b"""    def initialize(self, args):
        import json, os
        path = json.loads(args["model_config"])["parameters"]["engine_dir"]["string_value"]
        if path != "/models/iris/" + args["model_version"] or not os.path.isfile(path + "/model.py"):
            raise ValueError("Missing local model")
    def execute""")
            return files

        # Arrange
        with patch("tests.serving_publication.model", local_model):
            first, churn, _ = self.shared_fixture()

        # Act
        self.change_models(0, releases=[first, churn])
        initial = self.wait_for_models()
        service = initial["endpoint"].split("//")[1].split(".")[0]

        # Assert
        self.assertEqual(self.infer(service, 1, "fraud"), 11)
        self.assertEqual(self.infer(service, 3, "churn"), 13)

    def test_shared_rollout_and_restore(self):
        first, churn, second = self.shared_fixture()
        self.change_models(0, releases=[first, churn])
        initial = self.wait_for_models()
        service = initial["endpoint"].split("//")[1].split(".")[0]
        self.assertEqual(self.infer(service, 1, "fraud"), 11)
        self.change_models(1, releases=[second])
        updated = self.wait_for_models()
        self.assertEqual(updated["ready"], 1)
        spec = client.AppsV1Api(self.kube).read_namespaced_deployment(service + "-2", self.ns).spec.template.spec
        self.assertEqual(len(spec.containers), 1)
        self.assertEqual(sum(a.startswith("--model-repository=s3://") for a in spec.containers[0].args), 2)
        self.assertFalse(any("materializ" in c.name for c in spec.init_containers or []))
        self.assertEqual(self.infer(service, 2, "fraud"), 12)
        self.assertEqual(self.infer(service, 3, "churn"), 13)
        self.change_models(2, restore=1)
        restored = self.wait_for_models()
        self.assertEqual(restored["endpoint"], initial["endpoint"])
        self.assertEqual(self.infer(service, 1, "fraud"), 11)
        self.assertEqual(self.infer(service, 3, "churn"), 13)

    def test_add_second_model_to_existing_instance(self):
        first, churn, _ = self.shared_fixture()
        self.change_models(0, releases=[first])
        initial = self.wait_for_models()
        self.core.create_namespaced_resource_quota(
            self.ns, {"metadata": {"name": "one-pod"}, "spec": {"hard": {"pods": "1"}}},
        )
        for _ in range(30):
            status = self.core.read_namespaced_resource_quota("one-pod", self.ns).status
            if status and status.used and status.used.get("pods") == "1":
                break
            time.sleep(1)
        blocked = self.case.api.post("/api/models/targets/preview", json={
            "name": "iris", "revision": 1, "releases": [churn],
        })
        self.assertEqual(blocked.status_code, 409, blocked.text)
        self.assertIn("pod quota", blocked.text)
        self.core.delete_namespaced_resource_quota("one-pod", self.ns)
        self.change_models(1, releases=[churn])
        updated = self.wait_for_models()
        self.assertEqual(updated["endpoint"], initial["endpoint"])
        service = updated["endpoint"].split("//")[1].split(".")[0]
        self.assertEqual(self.infer(service, 1, "fraud"), 11)
        self.assertEqual(self.infer(service, 3, "churn"), 13)

    def test_new_replica_rejects_changed_model_files(self):
        first, churn, _ = self.shared_fixture()
        self.change_models(0, releases=[first, churn])
        initial = self.wait_for_models()
        service = initial["endpoint"].split("//")[1].split(".")[0]
        store = self.producer.client
        files = store.list_objects_v2(Bucket=self.ns, Prefix="prod/models/")["Contents"]
        key = next(obj["Key"] for obj in files if obj["Key"].endswith("/churn/3/model.py"))
        store.put_object(Bucket=self.ns, Key=key, Body=b"changed after admission")
        apps = client.AppsV1Api(self.kube)
        apps.patch_namespaced_deployment_scale(service + "-1", self.ns, {"spec": {"replicas": 2}})
        for _ in range(60):
            pods = self.core.list_namespaced_pod(self.ns).items
            checks = [c for pod in pods for c in pod.status.init_container_statuses or [] if c.name == "check-models"]
            if any(c.state.terminated and c.state.terminated.exit_code for c in checks):
                break
            time.sleep(1)
        else:
            self.fail("New replica did not reject the changed repository")
        self.assertEqual(sum(p.status.phase == "Running" for p in pods), 1)
        self.assertEqual(self.infer(service, 3, "churn"), 13)

    def test_shared_startup_failure_and_recovery(self):
        first, churn, second = self.shared_fixture()
        self.case.uid = 1
        broken = self.publish(4, name="fraud", broken=True)
        self.case.uid = 2
        self.change_models(0, releases=[first, churn])
        initial = self.wait_for_models()
        service = initial["endpoint"].split("//")[1].split(".")[0]
        self.change_models(1, releases=[broken])

        failed = self.wait_for_models("Failed")

        self.assertEqual((failed["applied"], failed["ready"]), (1, 1))
        self.assertEqual(self.infer(service, 1, "fraud"), 11)
        self.assertEqual(self.infer(service, 3, "churn"), 13)
        self.change_models(2, releases=[second], strategy="pause")
        recovered = self.wait_for_models()
        self.assertEqual((recovered["applied"], recovered["ready"]), (3, 1))
        self.assertEqual(self.infer(service, 2, "fraud"), 12)
        self.assertEqual(self.infer(service, 3, "churn"), 13)

    def test_shared_pause_failure_restarts_previous_models(self):
        first, churn, second = self.shared_fixture()
        self.case.uid = 1
        broken = self.publish(4, name="fraud", broken=True)
        self.case.uid = 2
        self.change_models(0, releases=[first, churn])
        initial = self.wait_for_models()
        service = initial["endpoint"].split("//")[1].split(".")[0]
        self.change_models(1, releases=[broken], strategy="pause")
        failed = self.wait_for_models("Failed", require_ready=True)
        self.assertEqual((failed["ready"], failed["applied"]), (1, 1))
        self.assertEqual(self.infer(service, 1, "fraud"), 11)
        self.assertEqual(self.infer(service, 3, "churn"), 13)
        self.change_models(2, releases=[second])
        self.wait_for_models()
        self.assertEqual(self.infer(service, 2, "fraud"), 12)

    def test_unavailable_previous_model_allows_repair(self):
        # Arrange
        first, _, second = self.shared_fixture()
        self.case.uid = 1
        broken = self.publish(4, name="fraud", broken=True)
        self.change_models(0, releases=[first])
        initial = self.wait_for_models()
        self.change_models(1, releases=[broken], strategy="pause")
        self.wait_for_models("Pausing")

        # Act: the old replica can no longer load its published files.
        storage = self.producer.client
        files = storage.list_objects_v2(Bucket=self.ns, Prefix="prod/models/")["Contents"]
        key = next(obj["Key"] for obj in files if obj["Key"].endswith("/fraud/1/model.py"))
        storage.put_object(Bucket=self.ns, Key=key, Body=b"changed after admission")
        failed = self.wait_for_models("Failed")

        # Assert
        self.assertEqual((failed["ready"], failed["applied"]), (0, 1))
        self.assertIn("unavailable", failed["detail"])
        self.post("targets/manage", {"name": "iris", "revision": 2, "token": failed["token"], "action": "rebind"})
        self.change_models(2, releases=[second])
        repaired = self.wait_for_models()
        self.assertEqual(repaired["endpoint"], initial["endpoint"])
        service = repaired["endpoint"].split("//")[1].split(".")[0]
        self.assertEqual(self.infer(service, 2, "fraud"), 12)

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
