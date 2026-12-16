"""Resolve runtime images using deterministic registry and Kubernetes responses."""

import hashlib
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import publish_destinations_api as api
from app.services.publication import images


class ProductionImagesTests(unittest.TestCase):
    def test_ngc_resolves_running_config_to_platform_manifest_digest(self):
        # Arrange
        images.ngc_manifest.cache_clear()
        self.addCleanup(images.ngc_manifest.cache_clear)
        config = "sha256:" + "1" * 64
        responses = [
            httpx.Response(401, headers={"WWW-Authenticate": 'Bearer realm="https://nvcr.io/token"'}),
            httpx.Response(200, json={"token": "test-token"}),
            httpx.Response(200, json={"config": {"digest": config}}),
        ]
        for response in responses:
            response.request = httpx.Request("GET", "https://registry.invalid")
        pinned = images.NGC_TRITON + "@sha256:" + hashlib.sha256(responses[-1].content).hexdigest()
        registry = self.enterContext(patch.object(images.httpx, "Client")).return_value.__enter__.return_value
        registry.get.side_effect = responses

        # Act
        result = images.ngc_manifest("test-tag", config)

        # Assert
        self.assertEqual(result, pinned)
        self.assertEqual(registry.get.call_args.args[0], "https://nvcr.io/v2/nvidia/tritonserver/manifests/test-tag")

    def test_workspace_runtime_uses_running_container_manifest(self):
        # Arrange
        configured = "registry.invalid/runtime:tag"
        pinned = "registry.invalid/runtime@sha256:" + "2" * 64
        association = SimpleNamespace(workspace_id=1, recovery_reason=None, configuration={"image": configured})
        self.enterContext(patch.object(images.task_workspaces, "get", return_value=association))
        server = SimpleNamespace(statefulset_name="workspace", namespace="development")
        self.enterContext(patch.object(images.developments, "find_by_id", return_value=server))
        self.enterContext(patch.object(images, "api_client"))
        kube = self.enterContext(patch.object(images.client, "CoreV1Api")).return_value
        pod = MagicMock()
        pod.spec.containers = [SimpleNamespace(name="code-server", image=configured)]
        pod.status.container_statuses = [SimpleNamespace(name="code-server", image_id="docker-pullable://" + pinned,
                                                       state=SimpleNamespace(running=True))]
        kube.read_namespaced_pod.return_value = pod

        # Act
        result = images.workspace_runtime(Mock(), uuid4())

        # Assert
        self.assertEqual(result, (configured, pinned))
        kube.read_namespaced_pod.assert_called_once_with("workspace-0", "development", _request_timeout=(3, 5))

    def test_images_route_returns_task_builds_after_authorizing_workspace(self):
        # Arrange
        app = FastAPI()
        app.include_router(api.router)
        session, claims, task = Mock(), {"build_task_id": "workspace"}, uuid4()
        app.dependency_overrides[api.get_session] = lambda: session
        app.dependency_overrides[api.get_claims] = lambda: claims
        choices = self.enterContext(patch.object(api.service, "choices"))
        image = "registry.invalid/task@sha256:" + "3" * 64
        self.enterContext(patch.object(images, "workspace_runtime", return_value=None))
        self.enterContext(patch.object(images.builds, "published_image_labels", return_value={image: "Build 1"}))
        client = self.enterContext(TestClient(app))

        # Act
        response = client.get(f"/api/publish-destinations/tasks/{task}/images")

        # Assert
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [{"label": "Build 1", "source": "Task build", "image": image}])
        choices.assert_called_once_with(session, claims, task)
