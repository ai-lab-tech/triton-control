"""Pod contract for direct-S3 releases; no cluster required."""

import json
import unittest

from app.core.canonical import inventory_digest
from app.schemas.materialization import MaterializationPlan, StorageBinding
from app.schemas.serving_metadata import ServingRelease
from app.services.materialization.kubernetes import manifests
from tests.materialization_fixtures import FILES, LIMITS, inventory, serving_release


class DirectS3Tests(unittest.TestCase):
    def setUp(self):
        files = inventory({"iris/" + path: content for path, content in FILES.items()})
        self.plan = MaterializationPlan.model_validate({
            "source_inventory": files, "prepared_inventory": files, "materializer_image": None,
            "objects": [{"path": entry.path, "version_id": None} for entry in files.files],
        })
        checksum = inventory_digest(files)
        self.prefix = "models/" + checksum[7:]
        release = serving_release().model_dump(mode="json", by_alias=True)
        release["spec"].update(
            repositoryAccess="direct-s3",
            repository={"uri": "s3://models/" + self.prefix, "inventoryDigest": checksum},
            validation={"status": "not_tested"}, security=None,
            models=[{"name": "iris", "versions": ["1", "3"]}],
        )
        self.release = ServingRelease.model_validate(release)

    def render(self, **kwargs):
        binding = StorageBinding(bucket="models", prefix=self.prefix, secret_name="reader", **kwargs)
        pod, = manifests(self.release, self.plan, None, binding, name="iris", namespace="test", limits=LIMITS)
        return pod["spec"]

    def test_custom_http_endpoint_uses_port_80_by_default(self):
        # Arrange
        endpoint = "http://minio.storage.svc"
        # Act
        spec = self.render(endpoint=endpoint, allow_http=True)
        # Assert
        self.assertIn(f"--model-repository=s3://{endpoint}:80/models/{self.prefix}", spec["containers"][0]["args"])

    def test_custom_https_endpoint_preserves_explicit_port(self):
        # Arrange
        endpoint = "https://minio.storage.svc:8443"
        # Act
        spec = self.render(endpoint=endpoint)
        # Assert
        self.assertIn(f"--model-repository=s3://{endpoint}/models/{self.prefix}", spec["containers"][0]["args"])

    def test_private_ca_extends_the_runtime_image_bundle(self):
        # Arrange
        endpoint = "https://minio.storage.svc"
        system_bundle = "/etc/ssl/certs/ca-certificates.crt"
        # Act
        spec = self.render(endpoint=endpoint, ca_secret_name="storage-ca")
        # Assert
        server, = spec["containers"]
        init, = spec["initContainers"]
        self.assertEqual(init["image"], server["image"])
        projected, = [v["secret"] for v in spec["volumes"] if "secret" in v]
        self.assertEqual(projected, {"secretName": "storage-ca", "items": [{"key": "ca.crt", "path": "s3-ca.crt"}]})
        self.assertIn(system_bundle, [mount["mountPath"] for mount in server["volumeMounts"]])
        self.assertIn({"name": "AWS_CA_BUNDLE", "value": system_bundle}, server["env"])
        self.assertNotIn("SSL_CERT_FILE", {entry["name"] for entry in server["env"]})
        self.assertIn(f"--model-repository=s3://{endpoint}:443/models/{self.prefix}", server["args"])

    def test_only_release_models_load_and_exact_versions_gate_readiness(self):
        # Arrange
        expected_versions = [["iris", "1"], ["iris", "3"]]
        # Act
        spec = self.render()
        # Assert
        server, = spec["containers"]
        self.assertIn("--model-control-mode=explicit", server["args"])
        self.assertEqual([arg for arg in server["args"] if arg.startswith("--load-model=")], ["--load-model=iris"])
        self.assertEqual(json.loads(server["readinessProbe"]["exec"]["command"][-1]), expected_versions)
        self.assertNotIn("initContainers", spec)
