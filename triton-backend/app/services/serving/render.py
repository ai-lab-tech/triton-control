"""Re-read the immutable publication, verify admission and render trusted workload inputs."""

import base64
import json
import os
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx
from botocore.exceptions import BotoCoreError, ClientError
from sqlmodel import Session

from app.db.entities import ServingTargetEntity
from app.exceptions import ConflictError
from app.repositories import community_serving as store
from app.schemas.materialization import StorageBinding
from app.schemas.serving_metadata import memory_value
from app.services import model_import
from app.services.candidates.artifacts import CaptureLimits
from app.services.gate_evidence import POLICY_FILE
from app.services.import_bindings import resolve
from app.services.local_bindings import ResolvedCredential
from app.services.materialization.kubernetes import direct_s3_pod
from app.services.publication.errors import PublicationError
from app.services.release_reader.published import read_published
from app.services.serving.admission import check_scope, memory_floor, pinned


@dataclass
class Workload:
    template: dict[str, Any]
    secrets: list[dict[str, Any]] = field(repr=False)


def credentials(name: str, storage: ResolvedCredential, pull: ResolvedCredential | None) -> list[dict[str, Any]]:
    values = {
        "AWS_ACCESS_KEY_ID": storage.username.get_secret_value(),
        "AWS_SECRET_ACCESS_KEY": storage.password.get_secret_value(),
    }
    if storage.scope.get("ca_certificate"):
        values["ca.crt"] = storage.scope["ca_certificate"]
    secrets: list[dict[str, Any]] = [{"metadata": {"name": name}, "immutable": True, "stringData": values}]
    if pull:
        auth = f"{pull.username.get_secret_value()}:{pull.password.get_secret_value()}"
        registry = {pull.scope["registry"]: {"auth": base64.b64encode(auth.encode()).decode()}}
        secrets.append(
            {
                "metadata": {"name": name + "-pull"},
                "immutable": True,
                "type": "kubernetes.io/dockerconfigjson",
                "stringData": {".dockerconfigjson": json.dumps({"auths": registry})},
            }
        )
    return secrets


def apply_memory_floor(pod: dict[str, Any], target: ServingTargetEntity) -> None:
    floor = memory_floor(target)
    if floor:
        server = next(c for c in pod["spec"]["containers"] if c["name"] == "triton")
        for key in ("requests", "limits"):
            quantities = server["resources"][key]
            if memory_value(quantities["memory"]) < memory_value(floor):
                quantities["memory"] = floor


def prepare(db: Session, target: ServingTargetEntity, digest: str, name: str) -> Workload:
    entry = pinned(db, target.catalog, digest)
    check_scope(db, target, entry)

    def profile(key: str) -> ResolvedCredential:
        row = store.binding(db, target.catalog, key)
        if not row or row.revision != target.profiles[key]:
            raise ConflictError("The publication profile changed. Review access before serving.")
        return resolve(row)

    publication = read_published(profile(entry["metadata"]), entry["link"], entry["object"]["content_hash"])
    release = publication.release
    if publication.digest != digest or publication.validation != entry["validation"]:
        raise ConflictError("The published release differs from the imported version.")
    if release.spec.security is not None or POLICY_FILE in os.environ:
        raise ConflictError("This release requires the governed approval workflow.")
    if release.spec.repository_access != "direct-s3":
        raise ConflictError("Publish a direct S3 release to serve this model.")
    storage = profile(target.storage)
    pull = profile(target.registry) if target.registry else None
    try:
        model_import.verify_files(storage, publication)
    except PublicationError:
        raise ConflictError("Model files changed. Check the published S3 versions and checksums.") from None
    except (ClientError, BotoCoreError, OSError):
        raise ConflictError("Cannot read the model files. Check the target's S3 read permissions and CA.") from None
    try:
        model_import.verify_image(release.spec.image, pull)
    except (httpx.HTTPError, ValueError):
        raise ConflictError("Cannot verify the pinned image. Check the target's registry pull access.") from None
    binding = StorageBinding(
        bucket=storage.scope["bucket"],
        prefix=urlsplit(release.spec.repository.uri).path.strip("/"),
        endpoint=storage.scope["endpoint"],
        region=storage.scope["region"],
        secret_name=name,
        ca_secret_name=name if storage.scope.get("ca_certificate") else None,
    )
    # Community follows the published Dev validation decision. Never infer approval for governed releases.
    pod = direct_s3_pod(release, publication.plan, binding, name, target.namespace, CaptureLimits(), None)
    apply_memory_floor(pod, target)
    # The worker can list pods but cannot read pods/log. Capture the last
    # failed run in Kubernetes status before the candidate is retired.
    for container in pod["spec"]["containers"] + pod["spec"].get("initContainers", []):
        container["terminationMessagePolicy"] = "FallbackToLogsOnError"
    if pull:
        pod["spec"]["imagePullSecrets"] = [{"name": name + "-pull"}]
    resources = release.spec.resources_per_replica
    if resources and resources.gpu_count and os.getenv("NVIDIA_RUNTIME_CLASS_NAME"):
        pod["spec"]["runtimeClassName"] = os.environ["NVIDIA_RUNTIME_CLASS_NAME"]
    template = {"metadata": {"annotations": pod["metadata"]["annotations"]}, "spec": pod["spec"]}
    return Workload(template, credentials(name, storage, pull))
