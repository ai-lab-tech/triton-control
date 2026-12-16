"""Independently reviewed changes to explicitly enrolled Kubernetes Deployments."""

import os
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pydantic import TypeAdapter
from sqlmodel import Session

from app.core.canonical import digest
from app.db.entities import CatalogReleaseEntity
from app.exceptions import AppError, BadGatewayError, ConflictError, ForbiddenError, NotFoundError
from app.schemas.lineage import Contract, Digest
from app.schemas.materialization import StorageBinding
from app.schemas.model_import import RolloutApproval, RolloutReview
from app.schemas.serving_metadata import Name
from app.schemas.validation import HardwareRuntime
from app.services import kubernetes_client, model_import
from app.services.candidates.artifacts import CaptureLimits
from app.services.contract_io import MetadataError
from app.services.gate_evidence import verify_release_evidence
from app.services.import_bindings import Claims, actor, authorize, resolve
from app.services.materialization.kubernetes import ReleaseApproval, manifests
from app.services.release_reader.published import read_published
from app.services.storage.s3_client import s3_prefix_contains

TARGET = "triton-control/production-target"
CURRENT = "triton-control/release-digest"
PREVIOUS = "triton-control/previous-digest"


class Endpoint(Contract):
    namespace: Name
    deployment: Name
    runtime: HardwareRuntime
    storage: StorageBinding
    image_prefix: str
    pull_secret: Name | None = None


def endpoint(target: str) -> Endpoint:
    try:
        path = Path(os.environ["TRITON_ROLLOUT_TARGETS_FILE"])
        return TypeAdapter(dict[Name, Endpoint]).validate_json(path.read_bytes())[target]
    except (OSError, KeyError, ValueError):
        raise ForbiddenError("Configure this production target in TRITON_ROLLOUT_TARGETS_FILE.") from None


def render(session: Session, claims: Claims, row: CatalogReleaseEntity, config: Endpoint) -> dict[str, Any]:
    snapshot = row.snapshot

    def credential(name: str) -> Any:
        profile = authorize(session, claims, row.target, name)
        if profile.revision != snapshot["revisions"][name]:
            raise ConflictError("Import profile changed. Review access before deploying.")
        return resolve(profile)

    source = credential(snapshot["metadata"])
    published = read_published(source, snapshot["link"], snapshot["object"]["content_hash"])
    release = published.release
    if published.digest != row.digest or not published.archive:
        raise ConflictError("A pinned release with signed validation evidence is required.")
    uri = urlsplit(release.spec.repository.uri)
    prefix = uri.path.strip("/")
    binding = config.storage
    storage = credential(snapshot["storage"])
    if (binding.bucket != uri.netloc or not s3_prefix_contains(binding.prefix, prefix)
            or binding.allow_http or binding.endpoint != storage.scope["endpoint"]
            or not config.image_prefix.strip("/")
            or not release.spec.image.startswith(config.image_prefix.rstrip("/") + "/")):
        raise ForbiddenError("Release is outside the configured model storage or image scope.")
    if release.spec.repository_access != "direct-s3":
        raise ConflictError("This rollout requires a direct S3 release.")
    evidence = verify_release_evidence(release, published.archive, target=config.runtime)
    model_import.verify_files(storage, published)
    model_import.verify_image(release.spec.image, credential(snapshot["registry"]) if snapshot["registry"] else None)
    pod, = manifests(
        release, published.plan, None, binding.model_copy(update={"prefix": prefix}),
        name=config.deployment, namespace=config.namespace, limits=CaptureLimits(),
        approval=ReleaseApproval(published.archive, config.runtime, evidence),
    )
    if config.pull_secret:
        pod["spec"]["imagePullSecrets"] = [{"name": config.pull_secret}]
    return {"metadata": {"annotations": {**pod["metadata"]["annotations"], CURRENT: row.digest,
                                         "triton-control/evidence": evidence}}, "spec": pod["spec"]}


def status(deployment: Any) -> str:
    state = deployment.status
    desired = deployment.spec.replicas
    if state.observed_generation != deployment.metadata.generation:
        return "progressing"
    if any(c.type == "Progressing" and c.status == "False" for c in state.conditions or []):
        return "failed"
    if desired and state.updated_replicas == state.available_replicas == state.replicas == desired:
        return "ready"
    return "progressing"


def transition(api: Any, config: Endpoint, data: RolloutReview, uid: int, template: dict[str, Any],
               current: Any, active: CatalogReleaseEntity, candidate: CatalogReleaseEntity) -> dict[str, Any]:
    meta = current.metadata
    annotations = meta.annotations or {}
    if (annotations.get(TARGET) != data.target or annotations.get(CURRENT) != active.digest
            or current.spec.paused or not current.spec.replicas):
        raise ConflictError("Expected an enrolled, active Deployment for this target.")
    if data.digest == active.digest:
        return {"action": "current", "status": status(current), "current": active.digest}
    old = active.snapshot.get("lineage") or {}
    new = candidate.snapshot.get("lineage") or {}
    rollback = (annotations.get(PREVIOUS) == data.digest and bool(new.get("origin"))
                and old.get("replaces_release") == new["origin"])
    if not rollback and (not old.get("origin") or new.get("replaces_release") != old["origin"]):
        raise ConflictError("The published predecessor does not match the live release.")
    if not rollback and status(current) != "ready":
        raise ConflictError("Wait for the current rollout or roll it back.")
    breaking = bool(((old if rollback else new).get("handoff") or {}).get("breaking_api_change"))
    template["metadata"]["labels"] = current.spec.template.metadata.labels
    # Keep Services that use named targetPort values connected to Triton.
    ports = [
        {"name": port.name, "containerPort": port.container_port, "protocol": "TCP"}
        for container in current.spec.template.spec.containers
        for port in container.ports or []
        if port.name and port.protocol == "TCP" and port.container_port in (8000, 8001, 8002)
    ]
    if ports:
        template["spec"]["containers"][0]["ports"] = ports
    review = {
        "action": "rollback" if rollback else "update", "current": active.digest,
        "current_name": active.snapshot["release"]["metadata"]["name"],
        "target": data.target, "next": data.digest, "breaking": breaking,
        "namespace": config.namespace, "deployment": config.deployment,
        "uid": meta.uid, "generation": meta.generation,
    }
    token = digest([review, uid, template, config.model_dump(mode="json")])
    if not isinstance(data, RolloutApproval):
        return {**review, "review": token}
    if data.review != token or not data.approve or (breaking and not data.accept_breaking_change):
        raise ConflictError("Review the current change and acknowledge any API break before approving.")
    # JSON Patch tests the exact Kubernetes object read after revalidating the release.
    changes = [
        {"op": "test", "path": "/metadata/resourceVersion", "value": meta.resource_version},
        {"op": "replace", "path": "/metadata/annotations", "value": {
            **annotations, CURRENT: data.digest, PREVIOUS: active.digest,
            "triton-control/approved-by": str(uid), "triton-control/review": token,
        }},
        {"op": "replace", "path": "/spec/template", "value": template},
    ]
    updated = api.patch_namespaced_deployment(config.deployment, config.namespace, changes, _request_timeout=15)
    return {**review, "status": status(updated)}


def rollout(session: Session, claims: Claims, data: RolloutReview) -> dict[str, Any]:
    from kubernetes.client import AppsV1Api  # type: ignore[import-untyped]

    uid, role = actor(session, claims)
    if role != "admin":
        raise ForbiddenError("Only a production administrator can review a rollout.")
    config = endpoint(data.target)
    entry = session.get(CatalogReleaseEntity, (data.target, data.digest))
    if not entry:
        raise NotFoundError("Import this release first.")
    try:
        with kubernetes_client.api_client() as client:
            api = AppsV1Api(client)
            current = api.read_namespaced_deployment(config.deployment, config.namespace, _request_timeout=15)
            live = (current.metadata.annotations or {}).get(CURRENT)
            if not live:
                raise ConflictError("Enroll the current release digest before updating this Deployment.")
            active = session.get(CatalogReleaseEntity, (data.target, TypeAdapter(Digest).validate_python(live)))
            if active is None:
                raise ConflictError("Import the live release into this target before updating.")
            if entry.digest != active.digest and entry.actor_id == uid:
                raise ForbiddenError("A different administrator must approve the imported release.")
            template = {} if entry.digest == active.digest else render(session, claims, entry, config)
            if actor(session, claims) != (uid, "admin"):
                raise ForbiddenError("Production access changed.")
            return transition(api, config, data, uid, template, current, active, entry)
    except AppError:
        raise
    except MetadataError as error:
        raise ConflictError(f"Release evidence rejected ({error.code}).") from None
    except Exception:
        raise BadGatewayError("Check release access and Deployment status. Review again before retrying.") from None
