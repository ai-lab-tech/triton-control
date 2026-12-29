"""Community admission. Authority is positive, durable and independent of any extension."""

import hashlib
import json
import os
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from app.db.entities import ServingOperationEntity, ServingTargetEntity, UseCaseEntity
from app.exceptions import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from app.repositories import access_groups
from app.repositories import community_serving as store
from app.repositories.release_sources import lock_registry
from app.schemas.access_groups import ProductionAccessSummary
from app.schemas.community_serving import CreateTarget, ManageTarget, ServeRelease, TargetStatus
from app.schemas.deployment_access import DeploymentAccessRequest, DeploymentAccessResponse
from app.services.deployment import access
from app.services.deployment.policy import base_domain
from app.services.import_bindings import Claims, actor, catalog, granted_targets, policy_for
from app.services.serving import composition, instance_grants
from app.services.serving.history import ReleaseChanges, release_changes
from app.services.serving.shared_inputs import environment


def namespace() -> str:
    return os.getenv("TRITON_SERVING_NAMESPACE", "")


def review_targets() -> set[str] | None:
    """Reserve enrolled targets even when their Kubernetes status is unavailable."""
    path = os.getenv("TRITON_ROLLOUT_TARGETS_FILE")
    if not path:
        return set()
    try:
        targets = json.loads(Path(path).read_text(encoding="utf-8"))
        return set(targets) if isinstance(targets, dict) else None
    except (OSError, ValueError):
        return None


def owned(target: ServingTargetEntity) -> bool:
    reserved = {name.strip() for name in os.getenv("TRITON_ENTERPRISE_TARGETS", "").split(",")}
    reviewed = review_targets()
    if reviewed is None:
        return False
    reserved.update(reviewed)
    return (
        target.writer == "community"
        and target.namespace == namespace()
        and target.name not in reserved
        and target.catalog not in reserved
    )


def team_access(db: Session, target: ServingTargetEntity) -> bool:
    case = db.get(UseCaseEntity, target.catalog, populate_existing=True)
    return bool(case and case.endpoints.get(target.identity.hex) == "team")


def assigned_member(db: Session, target: ServingTargetEntity, uid: int | None, role: str) -> bool:
    """Require both explicit instance assignment and independent catalog access."""
    if role != "member" or uid is None:
        return False
    if team_access(db, target) and uid in access_groups.use_case_members(db, target.catalog):
        return True
    key = instance_grants.community_id(target)
    return (
        instance_grants.readable(db, uid, role, target.catalog, key)
        and target.catalog in granted_targets(db, uid, target.catalog)
    )


def permitted(db: Session, target: ServingTargetEntity, uid: int, role: str) -> bool:
    grant = policy_for(db).targets.get(target.catalog)
    if role == "admin":
        return True
    if grant and uid not in grant.user_ids:
        return False
    return uid in target.users or assigned_member(db, target, uid, role)


def can_monitor(db: Session, target: ServingTargetEntity, uid: int, role: str) -> bool:
    return permitted(db, target, uid, role) or (
        owned(target) and instance_grants.readable(db, uid, role, target.catalog, instance_grants.community_id(target))
    )


def summary(db: Session, catalog: str, digest: str | None) -> dict[str, Any]:
    row = store.release(db, catalog, digest) if digest else None
    if not row:
        return {}
    release = row.snapshot["release"]
    spec = release["spec"]
    resources = spec.get("resourcesPerReplica") or {}
    limits = resources.get("limits", {})
    return {
        "models": [m["name"] + " v" + ", ".join(m["versions"]) for m in spec["models"]],
        "release_id": release["metadata"]["release"],
        "cpu_request": resources.get("requests", {}).get("cpu"),
        "memory_request": resources.get("requests", {}).get("memory"),
        "gpu_request": resources.get("gpuCount"),
        "memory_floor": resources.get("requests", {}).get("memory"),
        "limits": (f"{limits['cpu']} CPU · {limits['memory']} RAM · {resources.get('gpuCount', 0)} GPU"
                   if limits else None),
    }


def management(db: Session, target: ServingTargetEntity) -> dict[str, Any]:
    changes = []
    for key, revision in target.profiles.items():
        profile = store.binding(db, target.catalog, key)
        if profile and revision != profile.revision:
            scope = profile.scope
            location = "/".join(filter(None, (scope["endpoint"], scope.get("bucket"), scope.get("prefix"))))
            changes.append(f"{key} · {revision} → {profile.revision} · {location}")
    active = store.operation(db, target.name, target.applied)
    state = [
        (active.workload_uid, active.generation) if active else None,
        target.identity.hex, target.applied, target.revision, target.users, target.replicas, target.profiles, changes,
    ]
    token = hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()
    return {"token": token, "users": target.users, "rotations": changes}


def changes_for(db: Session, target: ServingTargetEntity, active: str) -> ReleaseChanges:
    rows = store.matching(db, target)
    return release_changes(rows, active, {r.digest for r in rows if matches(target, r.snapshot)})


def access_available(target: ServingTargetEntity, latest: ServingOperationEntity | None) -> bool:
    # Old revisions may still be draining while the stable Service serves traffic.
    return bool(target.applied and target.service_uid and latest and latest.phase != "Stopping")


def status(db: Session, target: ServingTargetEntity, role: str, uid: int | None = None) -> TargetStatus:
    first = store.operation(db, target.name, 1) if target.revision else None
    current = store.operation(db, target.name, target.applied)
    latest = store.operation(db, target.name, target.revision)
    phase, detail = (latest.phase, latest.detail) if latest else ("Idle", "")
    if current and current.phase == "Scaling":
        phase, detail = current.phase, current.detail
    elif phase == "Failed" and current and current.detail:
        detail = f"{current.detail} {detail}".strip()
    if (phase == "Failed" and current and not target.ready and latest
            and (latest.model_set or {}).get("strategy") == "pause"):
        detail = f"The previous models are unavailable. Check capacity and storage access. {detail}".strip()
    if phase == "Ready" and target.ready != target.replicas:
        phase = "Degraded"
        detail = detail or "Check pod readiness and available capacity."
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    observed = target.observed_at or (latest.created_at if latest else now)
    if phase not in {"Stopped", "Failed", "Idle"} and observed < now - timedelta(minutes=2):
        phase = "Unknown"
        detail = "Status is stale. Check the serving worker and its namespace permissions."
    community = owned(target)
    if not community:
        phase = "Externally managed"
        detail = "This target is managed outside Community. Use its assigned approval workflow."
    can_stop = bool(
        community and latest and not target.retiring and phase in {"Ready", "Degraded", "Failed"}
        and assigned_member(db, target, uid, role)
    )
    controls: dict[str, Any] = {}
    if community and role == "admin":
        controls = management(db, target)
    elif can_stop or (community and role == "member" and current and current.workload_uid and current.generation
          and current.phase == "Ready" and not target.retiring and phase in {"Ready", "Degraded", "Failed"}):
        controls["token"] = management(db, target)["token"]
    team_member = (
        role == "member" and team_access(db, target) and uid in access_groups.use_case_members(db, target.catalog)
    )
    changes = changes_for(db, target, current.digest) if community and current else ReleaseChanges()
    active_models = composition.models(db, target, current)
    info = summary(db, target.catalog, current.digest if current else None)
    if current and current.model_set:
        info = {
            "models": [m.name + " v" + ", ".join(m.versions) for m in active_models],
            "limits": current.model_set["resources"],
            # Older revisions recorded only the formatted limits, not the combined requests.
            "cpu_request": current.model_set.get("cpu_request"),
            "memory_request": current.model_set.get("memory_request"),
            "gpu_request": current.model_set.get("gpu_request"),
        }
    return TargetStatus(
        **controls,
        can_stop=can_stop,
        can_manage_access=bool(community and team_member and current and access_available(target, latest)),
        **info,
        active_models=active_models,
        requested_models=composition.models(db, target, latest),
        retained=composition.revisions(db, target) if community and role != "viewer" else [],
        shared=bool((current and current.model_set) or (latest and latest.model_set)),
        created_at=first.created_at if first else None,
        name=target.name,
        namespace=target.namespace,
        catalog=target.catalog,
        replicas=target.replicas,
        revision=target.revision,
        applied=target.applied,
        phase=phase,
        detail=detail,
        ready=target.ready,
        preparing=latest.ready if latest and latest.revision != target.applied else 0,
        active=current.digest if current else None,
        requested=latest.digest if latest else None,
        endpoint=f"http://{service_name(target)}.{target.namespace}.svc:8000" if current else None,
        history=store.history(db, target.name),
        breaking_releases=list(changes.paths),
        breaking_paths=changes.paths,
        blocked_releases=changes.blocked,
        writable=community and role != "viewer",
        source=target.source,
        repository=target.repository,
        storage=target.storage,
        registry=target.registry,
    )


def service_name(target: ServingTargetEntity) -> str:
    return "tc-" + target.identity.hex


def endpoint_access(
    db: Session, claims: Claims, name: str, request: DeploymentAccessRequest | None = None,
) -> DeploymentAccessResponse:
    uid, role = actor(db, claims)
    target = store.get(db, name) if request is None else store.lock(db, name)
    if not target or not owned(target) or not can_monitor(db, target, uid, role):
        raise ForbiddenError("You do not have access to this endpoint.")
    if request and (not team_access(db, target) or role != "member"
                    or uid not in access_groups.use_case_members(db, target.catalog)):
        raise ForbiddenError("Only members assigned to this endpoint can manage model access.")
    if not target.service_uid or not access_available(target, store.operation(db, name, target.revision)):
        raise ConflictError("Start this endpoint before changing access.")
    endpoint = access.ServingEndpoint(target.namespace, service_name(target), target.service_uid)
    if request is None:
        return access.read_instance_access(endpoint)
    if request.ingress_host:
        if request.ingress_host != name:
            raise BadRequestError("Use the assigned endpoint name.")
        if not base_domain(db):
            raise BadRequestError("Ask your administrator to configure the model domain.")
    return access.apply_access(request, db, endpoint)


def _visible_targets(db: Session, uid: int, role: str) -> Iterator[tuple[ServingTargetEntity, TargetStatus]]:
    cases = access_groups.use_cases(db, None if role == "admin" else uid) if role != "viewer" else []
    labels = access_groups.group_names(db, [case.name for case in cases])
    for target in store.targets(db):
        if permitted(db, target, uid, role):
            view = status(db, target, role, uid)
            view.group_name = labels.get(target.catalog)
            view.can_view_releases = True
            yield target, view
        elif owned(target) and instance_grants.readable(
            db, uid, role, target.catalog, instance_grants.community_id(target)
        ):
            yield target, status(db, target, "viewer", uid)


def visible(db: Session, claims: Claims) -> list[TargetStatus]:
    return [view for _, view in _visible_targets(db, *actor(db, claims))]


def shared_enabled(catalog: str) -> bool:
    try:
        environment(catalog)
        return True
    except (ForbiddenError, ConflictError):
        return False


def pinned(db: Session, catalog: str, digest: str) -> dict[str, Any]:
    row = store.release(db, catalog, digest)
    if not row:
        raise NotFoundError("Import this release into the use case first.")
    entry = row.snapshot
    if entry["release"]["spec"].get("repositoryAccess") != "direct-s3":
        raise ConflictError("Republish this model with direct S3 access before serving.")
    if entry["release"]["spec"].get("security") is not None:
        raise ForbiddenError("Use the governed approval workflow for this release.")
    if entry["validation"] not in {"passed", "not_tested"} or not entry["release"]["spec"]["resourcesPerReplica"]:
        raise ConflictError("Publish a release with a supported test status and CPU and memory requirements.")
    return entry


def matches(target: ServingTargetEntity, entry: dict[str, Any]) -> bool:
    return bool(
        entry["metadata"] == target.source
        and entry["release"]["spec"]["image"].partition("@")[0] == target.repository
        and entry["storage"] == target.storage
        and entry["registry"] == target.registry
    )


def serving_catalog(db: Session, claims: Claims) -> dict[str, Any]:
    result = catalog(db, claims)
    uid, role = actor(db, claims)
    entries = {(row["target"], row["digest"]): row for row in result["entries"]}
    targets = []
    for target, view in _visible_targets(db, uid, role):
        targets.append(view)
        if view.can_view_releases and role != "admin" and owned(target):
            for release in store.matching(db, target):
                if matches(target, release.snapshot):
                    entries[target.catalog, release.digest] = {
                        **release.snapshot, "imported_by_self": release.actor_id == uid,
                    }
    reviewed = review_targets()
    catalogs = {key[0] for key in entries} | {t.catalog for t in targets if t.writable}
    review = catalogs if reviewed is None else reviewed if role == "admin" else catalogs & reviewed
    return {**result, "entries": list(entries.values()), "namespace": namespace(), "targets": targets,
            "shared_catalogs": sorted(c for c in catalogs - review if shared_enabled(c)),
            "review_targets": sorted(review)}


def check_scope(db: Session, target: ServingTargetEntity, entry: dict[str, Any]) -> None:
    if not matches(target, entry) or set(target.profiles) != set(entry["revisions"]):
        raise ForbiddenError("Choose a target with the same release source, image repository and read profiles.")
    # The administrator pins the revisions for this target. Older catalog releases
    # retain their original evidence and are verified again with the approved pins.
    for name, revision in target.profiles.items():
        row = store.binding(db, target.catalog, name)
        if not row or row.revision != revision or entry["revisions"][name] > revision:
            raise ConflictError("Serving credentials changed. Ask an administrator to review the target.")


def create(db: Session, claims: Claims, data: CreateTarget) -> TargetStatus:
    uid, role = actor(db, claims)
    if role != "admin" or data.namespace != namespace():
        raise ForbiddenError("Only an administrator can create a target in the configured serving namespace.")
    if data.users and store.active_users(db, data.users) != set(data.users):
        raise ConflictError("Refresh the user list and select active users.")
    entry = pinned(db, data.catalog, data.digest)
    target = ServingTargetEntity(
        name=data.name,
        namespace=data.namespace,
        catalog=data.catalog,
        writer="community",
        repository=entry["release"]["spec"]["image"].partition("@")[0],
        source=entry["metadata"],
        storage=entry["storage"],
        registry=entry["registry"],
        replicas=data.replicas,
        profiles=dict(entry["revisions"]),
        users=sorted(set(data.users)),
    )
    if not owned(target):
        raise ForbiddenError("Enterprise owns this target.")
    check_scope(db, target, entry)
    try:
        store.save(db, target)
    except IntegrityError:
        db.rollback()
        raise ConflictError("That target name is already in use.") from None
    return status(db, target, role, uid)


def submit(db: Session, claims: Claims, data: ServeRelease) -> TargetStatus:
    uid, role = actor(db, claims)
    target = store.lock(db, data.name)
    if not target or role == "viewer" or not owned(target) or not permitted(db, target, uid, role):
        raise ForbiddenError("Serving requires a Community target grant and a member or administrator account.")
    previous = store.current_operation(db, target)
    if (previous and previous.phase not in {"Stopped", "Scaling"} and previous.digest == data.digest
            and data.revision + 1 == target.revision):
        return status(db, target, role, uid)
    if target.revision != data.revision or (previous and previous.phase not in {"Ready", "Failed", "Stopped"}):
        raise ConflictError("The target has changed or is busy. Refresh and review the current release.")
    active = store.operation(db, target.name, target.applied)
    if (active and active.model_set) or (previous and previous.model_set):
        raise ConflictError("Review all models on this instance before changing the release.")
    entry = pinned(db, target.catalog, data.digest)
    if active:
        existing = composition.models(db, target, active)
        if {m.name for m in existing} - {m.name for m in composition.pins(entry)}:
            raise ConflictError("Review all models and confirm any removals before changing this instance.")
    check_scope(db, target, entry)
    if active:
        changes = changes_for(db, target, active.digest)
        if data.digest in changes.blocked:
            raise ConflictError("Cannot verify release history. Check for missing or duplicate releases.")
        if data.digest in changes.paths and not data.accept_breaking_change:
            raise ConflictError("Confirm the breaking API change before replacing the active release.")
    if previous and previous.phase == "Ready" and previous.digest == data.digest:
        return status(db, target, role, uid)
    target.revision += 1
    change = ServingOperationEntity(target=target.name, revision=target.revision, digest=data.digest, actor=uid)
    store.save(db, target, change)
    return status(db, target, role, uid)


def manage(db: Session, claims: Claims, data: ManageTarget) -> TargetStatus | None:
    uid, role = actor(db, claims)
    target = store.lock(db, data.name)
    if not target or not owned(target) or not permitted(db, target, uid, role):
        raise ForbiddenError("A Community target grant is required.")
    latest = store.current_operation(db, target)
    if role != "admin":
        member_scale = role == "member" and data.action == "scale"
        member_stop = (data.action == "stop" and assigned_member(db, target, uid, role)
                       and latest and latest.phase in {"Ready", "Failed"})
        if not (member_scale or member_stop):
            raise ForbiddenError("You cannot perform this action on this instance.")
    if data.action == "rebind":
        lock_registry(db)
    if data.revision != target.revision or data.token != management(db, target)["token"]:
        raise ConflictError("Target settings changed. Refresh and review them again.")
    stopping_recovery = data.action == "stop" and latest and latest.phase == "Recovering"
    if not stopping_recovery and (target.retiring or (latest and latest.phase not in {"Ready", "Failed", "Stopped"})):
        raise ConflictError("Wait for the current operation to finish.")
    if data.action == "access":
        if data.users is None or store.active_users(db, data.users) != set(data.users):
            raise ConflictError("Choose active users.")
        target.users = sorted(set(data.users))
    elif data.action == "rebind":
        pins = {}
        for key in target.profiles:
            profile = store.binding(db, target.catalog, key)
            if not profile or (key == target.source and profile.scope.get("storage_only")):
                raise ConflictError("A required profile is missing or no longer allows metadata reads.")
            pins[key] = profile.revision
        target.profiles = pins
    elif data.action == "scale":
        if not data.replicas or (not target.applied and latest and latest.phase != "Stopped"):
            raise ConflictError("Scale a ready or stopped target.")
        if target.applied:
            active = store.operation(db, target.name, target.applied)
            if not active or active.phase != "Ready" or not active.workload_uid or not active.generation:
                raise ConflictError("Refresh after the worker verifies the active deployment.")
            if data.replicas > 1 and not active.model_set:
                entry = pinned(db, target.catalog, active.digest)
                if not matches(target, entry) or not entry["release"]["spec"].get("models"):
                    raise ConflictError("Serve a release with a declared startup model set before scaling.")
            if target.replicas != data.replicas:
                active.phase, active.detail = "Scaling", ""
        elif role != "admin":
            raise ForbiddenError("Members can scale only active deployments.")
        target.replicas = data.replicas
    elif data.action == "stop":
        if not latest or latest.phase == "Stopped":
            raise ConflictError("No workload to stop.")
        target.retiring = latest.revision if latest.revision != target.applied else 0
        target.revision += 1
        latest = ServingOperationEntity(target=target.name, revision=target.revision,
                                        digest=latest.digest, actor=uid, phase="Stopping", model_set=latest.model_set)
    else:
        if target.applied or target.service_uid or (latest and latest.phase != "Stopped"):
            raise ConflictError("Stop the target before deleting it.")
        store.delete_target(db, target)
        return None
    store.save(db, target, latest)
    return status(db, target, role, uid)


def serving_options(targets: list[ServingTargetEntity]) -> dict[str, tuple[str, str]]:
    enrolled = review_targets() or set()
    options = {
        instance_grants.community_id(target): (target.name, target.catalog)
        for target in targets
        if target.name not in enrolled and owned(target)
    }
    for name in sorted(enrolled):
        key = instance_grants.governed_id(name)
        if key:
            options[key] = (name, name)
    return options


def access_summary(db: Session, claims: Claims) -> dict[int, ProductionAccessSummary]:
    from app.repositories.model_import import bindings

    if actor(db, claims)[1] != "admin":
        raise ForbiddenError("Administrator access required.")
    rules = policy_for(db).targets
    grants: dict[int, ProductionAccessSummary] = {}
    targets = store.targets(db)
    options = serving_options(targets)
    reviewed = review_targets() or set()

    def allowed(uid: int, catalog: str) -> bool:
        return catalog not in rules or uid in rules[catalog].user_ids

    def add_endpoint(uid: int, name: str, group_id: str | None = None) -> None:
        summary = grants.setdefault(uid, ProductionAccessSummary())
        source = summary.group_endpoints.setdefault(group_id, []) if group_id else summary.direct_endpoints
        if name not in source:
            source.append(name)
        if name not in summary.endpoints:
            summary.endpoints.append(name)

    for case in access_groups.use_cases(db):
        group_id = str(case.group_id)
        monitored = [options[key] for key in sorted(instance_grants.assigned(case)) if key in options]
        team = [t.name for t in targets if t.catalog == case.name and case.endpoints.get(t.identity.hex) == "team"]
        for uid in access_groups.use_case_members(db, case.name):
            if not allowed(uid, case.name):
                continue
            grants.setdefault(uid, ProductionAccessSummary()).groups.append(case.name)
            if case.name in reviewed:
                add_endpoint(uid, case.name, group_id)
            for name in team:
                add_endpoint(uid, name, group_id)
            for name, target_catalog in monitored:
                if allowed(uid, target_catalog):
                    add_endpoint(uid, name, group_id)
    for profile in bindings(db):
        for uid in profile.scope["users"]:
            if not allowed(uid, profile.target):
                continue
            summary = grants.setdefault(uid, ProductionAccessSummary())
            if profile.target not in summary.profile_catalogs:
                summary.profile_catalogs.append(profile.target)
            if profile.target in reviewed:
                add_endpoint(uid, profile.target)
    for target in targets:
        for uid in target.users:
            if allowed(uid, target.catalog):
                add_endpoint(uid, target.name)
    return grants
