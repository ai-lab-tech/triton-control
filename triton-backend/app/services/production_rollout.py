"""Independently reviewed changes to explicitly enrolled Kubernetes Deployments."""

import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from kubernetes.client import ApiClient, AppsV1Api  # type: ignore[import-untyped]
from kubernetes.client.rest import ApiException  # type: ignore[import-untyped]
from pydantic import TypeAdapter
from sqlmodel import Session

from app.core.canonical import digest
from app.db.entities import CatalogReleaseEntity
from app.exceptions import AppError, BadGatewayError, ConflictError, ForbiddenError, NotFoundError
from app.repositories import access_groups
from app.repositories import model_import as repository
from app.schemas.lineage import Contract, Digest
from app.schemas.materialization import StorageBinding
from app.schemas.model_import import RolloutApproval, RolloutReview
from app.schemas.serving_metadata import Name
from app.schemas.validation import HardwareRuntime
from app.services import kubernetes_client, model_import
from app.services.candidates.artifacts import CaptureLimits
from app.services.contract_io import MetadataError
from app.services.gate_evidence import verify_release_evidence
from app.services.import_bindings import Claims, actor, authorize, granted_targets, resolve
from app.services.materialization.kubernetes import ReleaseApproval, manifests
from app.services.release_reader.published import read_published
from app.services.storage.repository_pod import add_check
from app.services.storage.repository_pod import repository as repository_identity
from app.services.storage.s3_client import s3_prefix_contains

logger = logging.getLogger(__name__)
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


_ENDPOINTS: TypeAdapter[dict[Name, Endpoint]] = TypeAdapter(dict[Name, Endpoint])


def endpoint(target: str) -> Endpoint:
    try:
        path = Path(os.environ["TRITON_ROLLOUT_TARGETS_FILE"])
        return _ENDPOINTS.validate_json(path.read_bytes())[target]
    except (OSError, KeyError, ValueError):
        raise ForbiddenError("Configure this production target in TRITON_ROLLOUT_TARGETS_FILE.") from None


def serving_url(target: str, namespace: str) -> str | None:
    """Optional display-only service mapping. No service discovery permissions required."""
    try:
        services: dict[str, str] = TypeAdapter(dict[Name, Name]).validate_json(
            os.getenv("TRITON_ROLLOUT_SERVICES", "{}")
        )
    except ValueError:
        return None
    service = services.get(target)
    return f"http://{service}.{namespace}.svc:8000" if service else None


def image_allowed(image: str, prefix: str) -> bool:
    repository_name = image.partition("@")[0]
    scope = prefix.rstrip("/")
    return bool(scope) and (repository_name == scope or repository_name.startswith(scope + "/"))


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
            or not image_allowed(release.spec.image, config.image_prefix)):
        raise ForbiddenError("Release is outside the configured model storage or image scope.")
    if release.spec.repository_access != "direct-s3":
        raise ConflictError("This rollout requires a direct S3 release.")
    evidence = verify_release_evidence(release, published.archive, target=config.runtime)
    model_import.verify_files(storage, published)
    model_import.verify_image(release.spec.image, credential(snapshot["registry"]) if snapshot["registry"] else None)
    pod, = manifests(
        release, published.plan, None, binding.model_copy(update={"prefix": prefix}),
        name=config.deployment, namespace=config.namespace, limits=CaptureLimits.direct(),
        approval=ReleaseApproval(published.archive, config.runtime, evidence),
    )
    checks = [repository_identity(published.plan, binding.model_copy(update={"prefix": prefix}))]
    add_check(pod["spec"], pod["spec"]["containers"][0], checks, binding.endpoint)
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


def lineage_path(active: CatalogReleaseEntity, candidate: CatalogReleaseEntity,
                 catalog: list[CatalogReleaseEntity]) -> tuple[bool, bool, list[str]]:
    """Walk both directions, including each changed release but excluding the common ancestor."""
    index: dict[str, CatalogReleaseEntity] = {}
    ambiguous = set()
    for row in [active, candidate, *catalog]:
        if row.target != active.target:
            continue
        origin = (row.snapshot.get("lineage") or {}).get("origin")
        if not origin:
            continue
        key = digest(origin)
        if key in index and index[key].digest != row.digest:
            ambiguous.add(key)
        index[key] = row

    def walk(start: CatalogReleaseEntity, end: CatalogReleaseEntity) -> tuple[bool, list[str]] | None:
        row = start
        path: list[str] = []
        seen: set[str] = set()
        breaking = False
        reached = False
        while True:
            lineage = row.snapshot.get("lineage") or {}
            key = digest(lineage.get("origin"))
            if key in seen or key in ambiguous:
                raise ConflictError("Ambiguous or cyclic release history.")
            seen.add(key)
            if row.digest == end.digest:
                reached = True
            if not reached:
                path.append(row.digest)
                breaking |= bool((lineage.get("handoff") or {}).get("breaking_api_change"))
            parent = index.get(digest(lineage.get("replaces_release")))
            if parent is None:
                return (breaking, path) if reached else None
            row = parent

    if active.target == candidate.target:
        for rollback, start, end in ((False, candidate, active), (True, active, candidate)):
            result = walk(start, end)
            if result is not None:
                return rollback, *result
    raise ConflictError("No complete release path to the live release. Import missing releases for this target.")


def retain_scheduling(template: dict[str, Any], current: Any) -> None:
    with ApiClient() as client:
        spec = client.sanitize_for_serialization(current.spec.template.spec)
    for key in ("runtimeClassName", "tolerations", "affinity", "priorityClassName", "topologySpreadConstraints"):
        if key in spec:
            template["spec"][key] = spec[key]
    selectors = template["spec"].setdefault("nodeSelector", {})
    for key, value in spec.get("nodeSelector", {}).items():
        if selectors.setdefault(key, value) != value:
            raise ConflictError("The live node selector conflicts with the approved runtime.")


def live_releases(targets: set[str], *, capacity: bool = False) -> dict[str, dict[str, str]]:
    """Unavailable cluster status must not prevent inspection of the catalog."""
    if not os.getenv("TRITON_ROLLOUT_TARGETS_FILE"):
        return {}
    live = {}
    try:
        with kubernetes_client.api_client() as client:
            api = AppsV1Api(client)
            for target in targets:
                try:
                    config = endpoint(target)
                    deployment = api.read_namespaced_deployment(config.deployment, config.namespace, _request_timeout=5)
                    annotations = deployment.metadata.annotations or {}
                    if annotations.get(TARGET) == target and annotations.get(CURRENT):
                        live[target] = {"digest": annotations[CURRENT], "status": status(deployment)}
                        if capacity:
                            created = deployment.metadata.creation_timestamp
                            if isinstance(created, datetime):
                                live[target]["created_at"] = created.isoformat()
                            live[target].update(ready=str(deployment.status.ready_replicas or 0),
                                                replicas=str(deployment.spec.replicas or 0))
                except ForbiddenError:
                    continue
                except ApiException as error:
                    logger.warning("Cannot read target %s (Kubernetes HTTP %s)", target, error.status)
    except Exception as error:
        logger.warning("Catalog status unavailable (%s)", type(error).__name__)
    return live


def transition(api: Any, config: Endpoint, data: RolloutReview, uid: int, template: dict[str, Any],
               current: Any, active: CatalogReleaseEntity, candidate: CatalogReleaseEntity,
               catalog: list[CatalogReleaseEntity] | None = None) -> dict[str, Any]:
    meta = current.metadata
    annotations = meta.annotations or {}
    if (annotations.get(TARGET) != data.target or annotations.get(CURRENT) != active.digest
            or current.spec.paused or not current.spec.replicas):
        raise ConflictError("Expected an enrolled, active Deployment for this target.")
    if data.digest == active.digest:
        return {"action": "current", "status": status(current), "current": active.digest}
    rollback, breaking, path = lineage_path(active, candidate, catalog or [])
    if not rollback and status(current) != "ready":
        raise ConflictError("Wait for the current rollout or roll it back.")
    retain_scheduling(template, current)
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
        "path": path,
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


def _reviewer(session: Session, claims: Claims, target: str) -> int:
    uid, role = actor(session, claims)
    if (role == "member" and uid in access_groups.use_case_members(session, target)
            and target in granted_targets(session, uid, target)):
        return uid
    raise ForbiddenError("Only members of this use case can review deployments.")


def rollout(session: Session, claims: Claims, data: RolloutReview) -> dict[str, Any]:
    uid = _reviewer(session, claims, data.target)
    config = endpoint(data.target)
    entry = repository.release(session, data.target, data.digest)
    if not entry:
        raise NotFoundError("Import this release first.")
    try:
        with kubernetes_client.api_client() as client:
            api = AppsV1Api(client)
            current = api.read_namespaced_deployment(config.deployment, config.namespace, _request_timeout=15)
            live = (current.metadata.annotations or {}).get(CURRENT)
            if not live:
                raise ConflictError("Enroll the current release digest before updating this Deployment.")
            active = repository.release(session, data.target, TypeAdapter(Digest).validate_python(live))
            if active is None:
                raise ConflictError("Import the live release into this target before updating.")
            if entry.digest != active.digest and entry.actor_id == uid:
                raise ForbiddenError("Ask another member of this use case to approve the release.")
            template = {} if entry.digest == active.digest else render(session, claims, entry, config)
            if _reviewer(session, claims, data.target) != uid:
                raise ForbiddenError("Production access changed.")
            return transition(api, config, data, uid, template, current, active, entry,
                              repository.releases(session, {data.target}))
    except AppError:
        raise
    except MetadataError as error:
        raise ConflictError(f"Release evidence rejected ({error.code}).") from None
    except ApiException as error:
        reference = uuid4().hex[:12]
        logger.warning("Rollout %s target %s failed (Kubernetes HTTP %s)", reference, data.target, error.status)
        if error.status == 403:
            raise ForbiddenError(
                f"Kubernetes denied Deployment access. Check get and patch RBAC grants. Reference {reference}."
            ) from None
        if error.status in (409, 422):
            raise ConflictError(
                f"Deployment changed or rejected the patch. Review it again. Reference {reference}."
            ) from None
        raise BadGatewayError(f"Kubernetes could not complete the rollout. Reference {reference}.") from None
    except Exception as error:
        reference = uuid4().hex[:12]
        logger.error("Rollout %s target %s failed (%s)", reference, data.target, type(error).__name__)
        raise BadGatewayError(
            f"Check release access and Deployment status. Review again before retrying. Reference {reference}."
        ) from None
