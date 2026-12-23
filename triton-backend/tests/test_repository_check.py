"""Regression checks for direct S3 validation and replica startup."""

import base64
import hashlib
import io
import os
import unittest
from time import monotonic
from unittest.mock import Mock, patch

from app.services.candidates.artifacts import CaptureLimits
from app.services.storage import repository_check as check
from app.services.storage import repository_pod as pod
from tests.test_candidate_validation import bound_manifest


class RepositoryChecks(unittest.TestCase):
    def setUp(self):
        _, inputs = bound_manifest()
        self.plan, self.binding = inputs.plan, inputs.storage
        self.client = Mock()
        self.pages = self.client.get_paginator.return_value.paginate
        self.pages.return_value = [{"Contents": [
            {"Key": self.binding.prefix + "/" + f.path} for f in self.plan.source_inventory.files
        ]}]
        self.heads = {self.binding.prefix + "/" + f.path: {"VersionId": "v1", "ContentLength": f.size}
                      for f in self.plan.source_inventory.files}
        self.client.head_object.side_effect = lambda **kwargs: self.heads[kwargs["Key"]]

    def test_post_load_rejects_replaced_object_even_at_same_size(self):
        repo = pod.repository(self.plan, self.binding)
        check.verify(self.client, repo, monotonic() + 10)
        next(iter(self.heads.values()))["VersionId"] = "v2"
        with self.assertRaises(ValueError):
            check.verify(self.client, repo, monotonic() + 10)
        self.client.get_object.assert_not_called()

    def test_extra_missing_and_expired(self):
        repo = pod.repository(self.plan, self.binding)
        with self.assertRaises(TimeoutError):
            check.verify(self.client, repo, 0)
        files = self.pages.return_value[0]["Contents"]
        files.append({"Key": self.binding.prefix + "/unexpected"})
        with self.assertRaises(ValueError):
            check.verify(self.client, repo, monotonic() + 10)
        files.clear()
        with self.assertRaises(ValueError):
            check.verify(self.client, repo, monotonic() + 10)

    def test_native_sha256_or_conditional_stream(self):
        sha = hashlib.sha256(b"model")
        head = {"ChecksumSHA256": base64.b64encode(sha.digest()).decode(), "ETag": "etag"}
        self.assertEqual(check.checksum(self.client, {}, head, monotonic() + 10), "sha256:" + sha.hexdigest())
        self.client.get_object.assert_not_called()
        head["ChecksumType"] = "COMPOSITE"
        self.client.get_object.return_value = {"Body": io.BytesIO(b"model")}
        self.assertEqual(check.checksum(self.client, {}, head, monotonic() + 10), "sha256:" + sha.hexdigest())
        self.client.get_object.assert_called_once_with(IfMatch="etag")

    def test_direct_load_accepts_workspace_larger_than_ten_gib(self):
        self.assertGreaterEqual(CaptureLimits.direct().max_file_bytes, 50 * 1024**3)

    def test_uses_running_backend_digest_and_rejects_mutable_override(self):
        pin = "example.org/control@sha256:" + "1" * 64
        self.addCleanup(pod.installed_image.cache_clear)
        with patch.dict(os.environ, {"POD_NAME": "test", "POD_NAMESPACE": "hub"}, clear=True), (
            patch.object(pod, "api_client")
        ), patch.object(pod.client, "CoreV1Api") as core:
            status = core.return_value.read_namespaced_pod_status.return_value.status
            app = Mock(image_id="docker-pullable://" + pin, image="example.org/control:v1")
            app.name = "app"
            status.container_statuses = [app]
            self.assertEqual(pod.verifier_image(), pin)
            app.image_id = "containerd://sha256:" + "2" * 64
            app.image = pin.replace("@", ":v1@")
            self.assertEqual(pod.installed_image("hub", "test2", "app"), pin)
            os.environ["TRITON_VALIDATION_BACKEND_IMAGE"] = "example.org/control:latest"
            with self.assertRaises(ValueError):
                pod.verifier_image()
