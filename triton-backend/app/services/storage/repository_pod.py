"""Pin the installed backend for S3 checks. No extra image or model volume."""

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from kubernetes import client  # type: ignore[import-untyped]

from app.schemas.materialization import MaterializationPlan, StorageBinding
from app.services.kubernetes_client import api_client
from app.services.snapshots.runtime import actual_image
from app.services.storage import repository_check

CHECK_SCRIPT = Path(repository_check.__file__).read_text()


@lru_cache(maxsize=1)
def installed_image(namespace: str, pod: str, container: str) -> str:
    with api_client() as api:
        status = client.CoreV1Api(api).read_namespaced_pod_status(pod, namespace, _request_timeout=5).status
    for item in status.container_statuses or []:
        if item.name == container:
            # Kubelet may expose a non-pullable local ID. A configured
            # repository:tag@digest still provides an immutable registry reference.
            reference, _, digest = item.image.partition("@")
            if ":" in reference.rsplit("/", 1)[-1]:
                reference = reference.rsplit(":", 1)[0]
            image = actual_image(item.image_id) or actual_image(reference + "@" + digest)
            if image:
                return image
    raise ValueError("Pin the installed backend image by registry digest for S3 checks")


def verifier_image() -> str:
    configured = os.environ.get("TRITON_VALIDATION_BACKEND_IMAGE")
    if configured:
        pinned = actual_image(configured)
        if pinned:
            return pinned
        raise ValueError("Use a registry digest for the S3 verifier image")
    namespace, pod = os.getenv("POD_NAMESPACE"), os.getenv("POD_NAME")
    if not namespace or not pod:
        raise ValueError("Cannot identify the installed backend for S3 checks")
    return installed_image(namespace, pod, os.getenv("TRITON_BACKEND_CONTAINER", "app"))


def repository(plan: MaterializationPlan, binding: StorageBinding, *, verify_bytes: bool = False) -> dict[str, Any]:
    versions = {obj.path: obj.version_id for obj in plan.objects}
    versioned = all(versions.values())
    if not versioned and any(versions.values()):
        raise ValueError("The S3 model folder mixes versioned and unversioned objects")
    rows = [(f.path, f.size, versions[f.path] or f.digest) for f in plan.source_inventory.files]
    if verify_bytes and versioned:
        rows.extend((f.path, f.size, f.digest) for f in plan.source_inventory.files)
    return {"bucket": binding.bucket, "prefix": binding.prefix, "identity": repository_check.identity(rows),
            "versioned": versioned, "verify_bytes": verify_bytes, "count": len(versions),
            "files": [], "directories": []}


def add_check(spec: dict[str, Any], server: dict[str, Any], repositories: list[dict[str, Any]],
              endpoint: str | None) -> None:
    env = [v for v in server["env"] if v["name"].startswith("AWS_")]
    if endpoint:
        env.append({"name": "S3_ENDPOINT", "value": endpoint})
    env.append({"name": "REPOSITORIES", "value": json.dumps(repositories)})
    spec.setdefault("initContainers", []).append({
        "name": "check-models", "image": verifier_image(),
        "command": ["python3", "-I", "-B", "-c", CHECK_SCRIPT],
        "env": env, "securityContext": server["securityContext"],
        "resources": {"requests": {"cpu": "50m", "memory": "64Mi"}, "limits": {"cpu": "1", "memory": "256Mi"}},
        "volumeMounts": [m for m in server["volumeMounts"] if m["name"] == "s3-ca-bundle"],
    })
