"""Preview and confirm a complete replacement from the currently serving revision."""

from typing import Any

from sqlmodel import Session

from app.core.canonical import digest
from app.db.entities import ServingOperationEntity, ServingTargetEntity
from app.exceptions import ConflictError, ForbiddenError
from app.repositories import community_serving as store
from app.repositories.release_sources import lock_registry
from app.schemas.community_serving import ConfirmModels, ModelChange, ModelPin, ModelPreview, TargetStatus
from app.schemas.serving_metadata import cpu_value, memory_value
from app.services.import_bindings import Claims, actor
from app.services.serving import admission, composition, quota
from app.services.serving.shared_inputs import resolve_inputs
from app.services.serving.shared_workload import assemble, fingerprint

STALE = "The instance changed. Refresh and review all models again before confirming."


def authorized(db: Session, claims: Claims, data: ModelChange, *,
               lock: bool = False) -> tuple[ServingTargetEntity, int, str]:
    uid, role = actor(db, claims)
    target = store.lock(db, data.name) if lock else db.get(ServingTargetEntity, data.name, populate_existing=True)
    if not target or role == "viewer" or not admission.owned(target) or not admission.permitted(db, target, uid, role):
        raise ForbiddenError("Choose an instance you can manage. Governed instances require independent approval.")
    latest = store.current_operation(db, target)
    if data.revision != target.revision or target.retiring or (
        latest and latest.phase not in {"Ready", "Stopped", "Failed"}
    ):
        raise ConflictError(STALE)
    return target, uid, role


def breaking_change(entry: dict[str, Any]) -> bool:
    return bool(((entry.get("lineage") or {}).get("handoff") or {}).get("breaking_api_change"))


def runtime(db: Session, target: ServingTargetEntity, models: list[ModelPin], data: ModelChange,
            active: list[ModelPin]) -> tuple[str, bool]:
    images = {}
    untested = []
    breaking = False
    previous = {m.name: m.digest for m in active}
    for model in models:
        row = store.release(db, target.catalog, model.digest)
        if not row:
            raise ConflictError("Refresh the catalog to find the required releases.")
        entry = row.snapshot
        spec = entry["release"]["spec"]
        if spec.get("repositoryAccess") != "direct-s3":
            raise ConflictError(f"Republish {model.name} in Development for direct S3 loading.")
        if spec.get("security") is not None:
            raise ForbiddenError("This release requires independent approval.")
        images[model.name] = spec["image"]
        if entry["validation"] != "passed" or not spec.get("resourcesPerReplica"):
            untested.append(model.name)
        old = previous.get(model.name)
        if old != model.digest:
            breaking |= breaking_change(entry)
            if old and data.restore is not None:
                prior = store.release(db, target.catalog, old)
                breaking |= not prior or breaking_change(prior.snapshot)
    image = next((images[m.name] for m in models if m.digest in data.releases), images[models[0].name])
    incompatible = [name for name, value in images.items() if value != image]
    if incompatible or untested:
        names = ", ".join(sorted(set(incompatible + untested)))
        raise ConflictError(f"Validate {names} in Development using the same runtime and publish again. "
                            "Each release must pass checks on the same runtime version.")
    return image, breaking


def review(
    db: Session, target: ServingTargetEntity, uid: int, data: ModelChange,
) -> tuple[ModelPreview, dict[str, Any]]:
    current = store.operation(db, target.name, target.applied)
    active = composition.models(db, target, current)
    if target.applied and (not active or not current or current.phase != "Ready"):
        raise ConflictError(STALE)
    if data.strategy == "pause" and (target.replicas != 1 or not current):
        raise ConflictError("Pausing is available only for an active instance with one replica.")
    proposed = composition.propose(db, target, data, active)
    image, breaking = runtime(db, target, proposed, data, active)
    inputs = resolve_inputs(db, target, proposed, image)
    # Check repository paths and the combined readiness probe before confirmation.
    workload = assemble(inputs, target.namespace, f"{admission.service_name(target)}-{target.revision + 1}")
    changes = composition.differences(active, proposed)
    pause = data.strategy == "pause"
    continuing = 0 if pause or not current else min(target.ready, target.replicas)
    surge = target.replicas if current and not pause else 0
    gpu = inputs.resources.gpu_count
    limits = inputs.resources.limits
    resources = (f"{cpu_value(limits.cpu):g} CPU · {memory_value(limits.memory) / 1024**3:.2f} GiB RAM · {gpu} GPU")
    warnings = [quota.check(target, workload.template["spec"], pause)]
    if len(proposed) > 1:
        warnings.append("These models passed together in Development." if len({m.digest for m in proposed}) == 1
                        else "These releases were tested separately. All models must load before traffic switches.")
    if pause:
        changed = ", ".join(c.name for c in changes if c.action != "Keep")
        kept = ", ".join(c.name for c in changes if c.action == "Keep")
        if kept:
            warnings.append(f"Updating {changed} will also interrupt {kept}.")
        warnings.append("All requests will stop during the update. A startup failure can extend the interruption "
                        "until the previous version recovers.")
    elif surge:
        extra = f" and {gpu * surge} spare GPU{'s' if gpu * surge > 1 else ''}" if gpu else ""
        warnings.append(f"Needs room for {surge} extra replica{'s' if surge > 1 else ''}{extra}. "
                        "If capacity is unavailable, the update waits and the current models stay in service.")
    plan = {
        "target": target.identity.hex, "base": target.applied, "revision": target.revision,
        "base_digest": current.digest if current else None, "replicas": target.replicas,
        "base_uid": current.workload_uid if current else None,
        "base_generation": current.generation if current else None,
        "image": image, "models": [m.model_dump() for m in proposed], "inputs": fingerprint(inputs),
        "cpu_request": inputs.resources.requests.cpu, "memory_request": inputs.resources.requests.memory,
        "gpu_request": gpu,
        "resources": resources, "strategy": data.strategy, "surge": surge, "unavailable": int(pause),
    }
    token = confirmation_token(db, target, uid, data, plan, continuing)
    return ModelPreview(token=token, image=image, changes=changes, continuing=continuing, extra_replicas=surge,
                        resources=resources, warnings=warnings, breaking=breaking), plan


def confirmation_token(db: Session, target: ServingTargetEntity, uid: int, data: ModelChange,
                       plan: dict[str, Any], continuing: int) -> str:
    snapshots = {}
    for key in {model["digest"] for model in plan["models"]}:
        release = store.release(db, target.catalog, key)
        if not release:
            raise ConflictError(STALE)
        snapshots[key] = digest(release.snapshot)
    return digest({"plan": plan, "actor": uid, "settings": admission.management(db, target)["token"],
                   "ready": continuing, "request": data.model_dump(), "releases": snapshots})


def preview(db: Session, claims: Claims, data: ModelChange) -> ModelPreview:
    target, uid, _ = authorized(db, claims, data)
    return review(db, target, uid, data)[0]


def apply(db: Session, claims: Claims, data: ConfirmModels) -> TargetStatus:
    # Do remote checks before acquiring the target and registry locks.
    target, uid, _ = authorized(db, claims, data.change)
    checked, plan = review(db, target, uid, data.change)
    if data.token != checked.token:
        raise ConflictError(STALE)
    if data.change.remove and not data.confirm_removal:
        raise ConflictError("Confirm the selected model removals.")
    if data.change.strategy == "pause" and not data.accept_interruption:
        raise ConflictError("Confirm the interruption to every model on this instance.")
    if checked.breaking and not data.accept_breaking_change:
        raise ConflictError("Confirm that existing clients may need changes.")
    db.expire_all()
    target, uid, role = authorized(db, claims, data.change, lock=True)
    lock_registry(db)
    continuing = 0 if data.change.strategy == "pause" or not target.applied else min(target.ready, target.replicas)
    if confirmation_token(db, target, uid, data.change, plan, continuing) != data.token:
        raise ConflictError(STALE)
    target.revision += 1
    change = ServingOperationEntity(target=target.name, revision=target.revision, actor=uid,
                                    digest=digest(plan), model_set=plan)
    store.save(db, target, change)
    return admission.status(db, target, role)
