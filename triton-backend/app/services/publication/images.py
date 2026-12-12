"""Resolve task-owned runtime images to pullable manifests before publishing."""

import hashlib
import re
from functools import lru_cache
from uuid import UUID

import httpx
from kubernetes import client  # type: ignore[import-untyped]
from kubernetes.client.rest import ApiException  # type: ignore[import-untyped]
from kubernetes.config.config_exception import ConfigException  # type: ignore[import-untyped]
from sqlmodel import Session
from urllib3.exceptions import HTTPError

from app.repositories import builds, developments, task_workspaces
from app.schemas.publish_destinations import ProductionImage
from app.services.kubernetes_client import api_client
from app.services.snapshots.runtime import actual_image

NGC_TRITON = "nvcr.io/nvidia/tritonserver"
MANIFEST_TYPES = ", ".join((
    "application/vnd.docker.distribution.manifest.list.v2+json", "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json", "application/vnd.oci.image.manifest.v1+json",
))


@lru_cache(maxsize=64)
def ngc_manifest(tag: str, config_digest: str) -> str:
    """Docker reports a config digest. Match it to a platform manifest in NVIDIA's public Triton repository."""
    with httpx.Client(base_url="https://nvcr.io", timeout=5) as registry:
        auth = registry.get("/token", params={"service": "registry", "scope": "repository:nvidia/tritonserver:pull"})
        auth.raise_for_status()
        headers = {"Authorization": "Bearer " + auth.json()["token"], "Accept": MANIFEST_TYPES}
        refs = [tag]
        for ref in refs:
            response = registry.get("/v2/nvidia/tritonserver/manifests/" + ref, headers=headers)
            response.raise_for_status()
            manifest = response.json()
            identity = "sha256:" + hashlib.sha256(response.content).hexdigest()
            if ref != tag and ref != identity:
                continue
            if manifest.get("config", {}).get("digest") == config_digest:
                return NGC_TRITON + "@" + identity
            if ref == tag:
                refs.extend(m["digest"] for m in manifest.get("manifests", [])[:16]
                            if re.fullmatch(r"sha256:[0-9a-f]{64}", m["digest"]))
    raise ValueError("The tag no longer identifies the running workspace image")


def workspace_runtime(session: Session, task: UUID) -> tuple[str, str] | None:
    association = task_workspaces.get(session, task)
    if not association or not association.workspace_id or association.recovery_reason:
        return None
    configured = association.configuration.get("image", "")
    pinned = actual_image(configured)
    if pinned:
        return configured, pinned
    server = developments.find_by_id(session, association.workspace_id)
    if not server:
        return None
    try:
        with api_client() as api:
            pod = client.CoreV1Api(api).read_namespaced_pod(server.statefulset_name + "-0", server.namespace,
                                                            _request_timeout=(3, 5))
        if not any(c.name == "code-server" and c.image == configured for c in pod.spec.containers):
            return None
        for container in pod.status.container_statuses or []:
            if container.name != "code-server" or not container.state.running:
                continue
            observed = container.image_id or ""
            pinned = actual_image(observed)
            if pinned:
                return configured, pinned
            tag = re.fullmatch(re.escape(NGC_TRITON) + r":([A-Za-z0-9_.-]+)", configured)
            config = re.fullmatch(r"(?:docker://|containerd://)?(sha256:[0-9a-f]{64})", observed)
            if tag and config:
                return configured, ngc_manifest(tag[1], config[1])
    except (ApiException, ConfigException, HTTPError, httpx.HTTPError, KeyError, ValueError):
        return None
    return None


def task_images(session: Session, task: UUID) -> list[str]:
    images = builds.validation_images(session, str(task))
    runtime = workspace_runtime(session, task)
    return list(dict.fromkeys([runtime[1], *images])) if runtime else images


def production_images(session: Session, task: UUID) -> list[ProductionImage]:
    runtime = workspace_runtime(session, task)
    result = [ProductionImage(image=runtime[1], label=runtime[0], source="Workspace")] if runtime else []
    result.extend(ProductionImage(image=image, label=label, source="Task build")
                  for image, label in builds.published_image_labels(session, str(task)).items()
                  if not runtime or image != runtime[1])
    return result
