"""Small catalog and pod fixtures for isolated rollout tests."""

from app.db.entities import CatalogReleaseEntity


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
