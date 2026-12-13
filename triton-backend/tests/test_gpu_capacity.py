"""Scheduler evidence and admission denials produce distinct, short-lived messages."""

import json
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from kubernetes import client  # type: ignore[import-untyped]
from kubernetes.client.rest import ApiException  # type: ignore[import-untyped]

from app.services import gpu_capacity
from app.services.development import kubernetes as workspaces


class CapacityTests(unittest.TestCase):
    def setUp(self):
        self.condition = {"type": "PodScheduled", "status": "False", "reason": "Unschedulable",
                          "message": "0/2 nodes are available: 2 Insufficient nvidia.com/gpu. preemption: 0/2 nodes."}
        self.pod = {"metadata": {"name": "workspace-0"},
                    "spec": {"containers": [{"name": "workspace", "resources": {"limits": {"nvidia.com/gpu": "1"}}}]},
                    "status": {"phase": "Pending", "conditions": [self.condition]}}

    def test_workspace_status_refresh_clears_gpu_wait(self):
        with client.ApiClient() as api, patch.object(workspaces, "api_client", return_value=api), \
                patch.object(client, "AppsV1Api"), patch.object(client, "CoreV1Api") as core:
            def observe():
                pod = api.deserialize(Mock(data=json.dumps(self.pod)), "V1Pod")
                core.return_value.list_namespaced_pod.return_value.items = [pod]
                return workspaces.read_status("test", "workspace")

            self.assertEqual(observe(), ("creating", "Waiting for a GPU. Your job needs 1 GPU and will start "
                                         "automatically when one becomes available."))
            self.condition["message"] = "0/2 nodes are available: 2 Insufficient memory."
            self.assertNotIn("GPU", observe()[1])
            self.pod["status"] = {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]}
            self.assertEqual(observe(), ("ready", "workspace-0: Running (Ready)"))

    def test_workspace_quota_only_while_latest_creation_failed(self):
        with client.ApiClient() as api, patch.object(workspaces, "api_client", return_value=api), \
                patch.object(client, "AppsV1Api") as apps, patch.object(client, "CoreV1Api") as core:
            controller = apps.return_value.read_namespaced_stateful_set.return_value
            controller.metadata.uid = "workspace-uid"
            controller.spec.template.spec = self.pod["spec"]
            core.return_value.list_namespaced_pod.return_value.items = []
            events = core.return_value.list_namespaced_event
            failure = client.CoreV1Event(
                metadata=client.V1ObjectMeta(),
                involved_object=client.V1ObjectReference(uid="workspace-uid"), reason="FailedCreate",
                message="exceeded quota: team, limited: requests.nvidia.com/gpu=1",
                last_timestamp=datetime(2026, 1, 1, 10, tzinfo=timezone.utc),
            )
            events.return_value.items = [failure]
            self.assertEqual(workspaces.read_status("test", "workspace"), ("creating", gpu_capacity.QUOTA_WAIT))
            events.assert_called_once_with(
                "test", field_selector="involvedObject.uid=workspace-uid", _request_timeout=5,
            )
            success = client.CoreV1Event(
                metadata=client.V1ObjectMeta(), involved_object=failure.involved_object, reason="SuccessfulCreate",
                last_timestamp=datetime(2026, 1, 1, 10, 1, tzinfo=timezone.utc),
            )
            events.return_value.items = [success, failure]
            fallback = ("creating", "Waiting for pod scheduling.")
            self.assertEqual(workspaces.read_status("test", "workspace"), fallback)
            events.side_effect = ApiException(status=403)
            self.assertEqual(workspaces.read_status("test", "workspace"), fallback)

    def test_counts_gpu_sidecar_in_validation_pod(self):
        self.pod["spec"]["containers"] = [{"name": "evaluator"}]
        self.pod["spec"]["initContainers"] = [
            {"name": "setup", "resources": {"limits": {"nvidia.com/gpu": "1"}}},
            {"name": "triton", "restartPolicy": "Always", "resources": {"requests": {"nvidia.com/gpu": "2"}}},
        ]
        self.assertIn("needs 2 GPUs", gpu_capacity.waiting_message(self.pod))

    def test_requires_current_scheduler_evidence_and_gpu_request(self):
        for key, value in (("type", "Ready"), ("status", "True"), ("reason", "SchedulingGated"),
                           ("message", "Insufficient nvidia.com/gpu.shared"), ("message", "Insufficient GPU memory")):
            with self.subTest(key=key, value=value), patch.dict(self.condition, {key: value}):
                self.assertEqual(gpu_capacity.waiting_message(self.pod), "")
        for phase in ("Running", "Failed", "Succeeded"):
            with patch.dict(self.pod["status"], phase=phase):
                self.assertEqual(gpu_capacity.waiting_message(self.pod), "")
        with patch.dict(self.pod["metadata"], deletionTimestamp="now"):
            self.assertEqual(gpu_capacity.waiting_message(self.pod), "")
        self.pod["spec"]["containers"] = []
        self.assertEqual(gpu_capacity.waiting_message(self.pod), "")

    def test_rejection_uses_reported_cause_only(self):
        error = ApiException(status=403)
        error.body = json.dumps({"message": "admission webhook denied the request: insufficient GPU capacity"})
        self.assertTrue(gpu_capacity.capacity_rejection(error))
        error.body = json.dumps({"message": "exceeded quota: team, requested: requests.nvidia.com/gpu=2, "
                                 "used: requests.nvidia.com/gpu=1, limited: requests.nvidia.com/gpu=2"})
        self.assertTrue(gpu_capacity.capacity_rejection(error))
        error.body = json.dumps({"message": "exceeded quota: team, requested: requests.nvidia.com/gpu=2, "
                                 "limited: requests.cpu=1"})
        self.assertFalse(gpu_capacity.capacity_rejection(error))
        error.body = json.dumps({"message": "not enough GPUs"})
        error.status = 503
        self.assertFalse(gpu_capacity.capacity_rejection(error))
        error.status = 403
        for body in ("not JSON", '{"message":"permission denied"}', '{"message":"Insufficient GPU memory"}'):
            error.body = body
            self.assertFalse(gpu_capacity.capacity_rejection(error))
