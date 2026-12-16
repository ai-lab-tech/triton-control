"""Opt-in real Triton test. Only uses a disposable namespace in the minikube context."""

import os
import time
import unittest
from uuid import uuid4

from app.db.entities import CatalogReleaseEntity
from app.exceptions import ConflictError
from app.schemas.model_import import RolloutApproval, RolloutReview
from app.services.production_rollout import CURRENT, TARGET, Endpoint, status, transition


def entry(version):
    origin = {"installation_id": "lab", "record_id": f"r{version}"}
    return CatalogReleaseEntity(target="iris", digest="sha256:" + str(version) * 64, actor_id=2, snapshot={
        "release": {"metadata": {"name": f"iris-v{version}"}},
        "lineage": {"origin": origin, "replaces_release": {**origin, "record_id": f"r{version-1}"},
                    "handoff": {"breaking_api_change": version == 3}},
    })


def template(version):
    return {"metadata": {"labels": {"app": "iris"}}, "spec": {
        "automountServiceAccountToken": False,
        "containers": [{
            "name": "triton", "image": "nvcr.io/nvidia/tritonserver:26.06-py3", "imagePullPolicy": "IfNotPresent",
            "command": ["tritonserver", "--model-repository=/models"],
            "readinessProbe": {"httpGet": {"path": "/v2/health/ready", "port": 8000}, "periodSeconds": 2},
            "volumeMounts": [{"name": "model", "mountPath": "/models/iris", "readOnly": True}],
        }],
        "volumes": [{"name": "model", "configMap": {"name": f"iris-{version}", "items": [
            {"key": "config", "path": "config.pbtxt"}, {"key": "python", "path": "1/model.py"},
        ]}}],
    }}


@unittest.skipUnless(os.getenv("RUN_MINIKUBE_ROLLOUT") == "1", "requires Minikube with cached Triton")
class MinikubeRollout(unittest.TestCase):
    def test_same_service_breaking_change_and_rollback(self):
        from kubernetes import client, config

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
        from kubernetes import client

        config = Endpoint.model_construct(namespace=ns, deployment="iris")
        for version in (2, 3):
            core.create_namespaced_config_map(ns, {"metadata": {"name": f"iris-{version}"}, "data": {
                "config": f'''name: "iris"
backend: "python"
max_batch_size: 0
input [{{ name: "X{version}" data_type: TYPE_INT32 dims: [1] }}]
output [{{ name: "Y" data_type: TYPE_INT32 dims: [1] }}]
instance_group [{{ kind: KIND_CPU }}]''',
                "python": f'''import triton_python_backend_utils as pb
class TritonPythonModel:
    def execute(self, requests):
        return [pb.InferenceResponse(output_tensors=[pb.Tensor("Y",
                pb.get_input_tensor_by_name(r, "X{version}").as_numpy() + {version})]) for r in requests]
''',
            }})
        original = template(2)
        original["spec"]["containers"][0]["ports"] = [{"name": "http", "containerPort": 8000}]
        apps.create_namespaced_deployment(ns, {
            "metadata": {"name": "iris", "annotations": {CURRENT: entry(2).digest, TARGET: "iris"}},
            "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "iris"}}, "template": original},
        })
        service = core.create_namespaced_service(ns, {"metadata": {"name": "iris"}, "spec": {
            "selector": {"app": "iris"}, "ports": [{"port": 8000, "targetPort": "http"}],
        }})

        def verify(version):
            for _ in range(90):
                live = apps.read_namespaced_deployment("iris", ns)
                if status(live) == "ready":
                    try:
                        result = core.api_client.call_api(
                            f"/api/v1/namespaces/{ns}/services/iris:8000/proxy/v2/models/iris/infer", "POST",
                            body={"inputs": [{"name": f"X{version}", "shape": [1],
                                              "datatype": "INT32", "data": [10]}]},
                            response_type="object", auth_settings=["BearerToken"], _return_http_data_only=True,
                        )
                    except client.ApiException:
                        time.sleep(2)
                        continue
                    self.assertEqual(result["outputs"][0]["data"], [10 + version])
                    self.assertEqual(service.metadata.uid, core.read_namespaced_service("iris", ns).metadata.uid)
                    print(service.spec.cluster_ip, version, result, flush=True)
                    return live
                time.sleep(2)
            self.fail(f"Timed out checking {ns} v{version}")

        live = verify(2)
        for before, after in ((2, 3), (3, 2)):
            data = RolloutReview(target="iris", digest=entry(after).digest)

            def apply(request):
                return transition(apps, config, request, 1, template(after), live, entry(before), entry(after))

            review = apply(data)
            approval = RolloutApproval(**data.model_dump(), review=review["review"], approve=True)
            with self.assertRaises(ConflictError):
                apply(approval)
            apply(approval.model_copy(update={"accept_breaking_change": True}))
            live = verify(after)
