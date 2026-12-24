"""Translate both legacy releases and shared revisions into explicit per-model pins."""

from typing import Any

from sqlmodel import Session

from app.db.entities import ServingOperationEntity, ServingTargetEntity
from app.exceptions import ConflictError
from app.repositories import community_serving as store
from app.schemas.community_serving import ModelChange, ModelDifference, ModelPin, RevisionModels


def pins(entry: dict[str, Any]) -> list[ModelPin]:
    release = entry["release"]
    return [
        ModelPin(name=m["name"], versions=m["versions"], digest=entry["digest"], release=release["metadata"]["release"])
        for m in release["spec"]["models"]
    ]


def models(db: Session, target: ServingTargetEntity, op: ServingOperationEntity | None) -> list[ModelPin]:
    if not op:
        return []
    if op.model_set:
        return [ModelPin.model_validate(m) for m in op.model_set["models"]]
    row = store.release(db, target.catalog, op.digest)
    return pins(row.snapshot) if row else []


def revisions(db: Session, target: ServingTargetEntity) -> list[RevisionModels]:
    return [
        RevisionModels(revision=op.revision, models=models(db, target, op))
        for op in store.retained(db, target.name) if op.revision != target.applied
    ]


def propose(db: Session, target: ServingTargetEntity, data: ModelChange, active: list[ModelPin]) -> list[ModelPin]:
    result = {m.name: m for m in active}
    if data.restore is not None:
        saved = store.operation(db, target.name, data.restore)
        if data.releases or not saved or saved.phase != "Ready" or saved.revision == target.applied:
            raise ConflictError("Choose a previously served revision to restore.")
        restored = {m.name: m for m in models(db, target, saved)}
        if set(data.remove) != result.keys() - restored.keys():
            raise ConflictError("Select each model that would be removed by this restore.")
        result = restored
    else:
        if not set(data.remove) <= result.keys():
            raise ConflictError("A model selected for removal is no longer serving. Review the instance again.")
        for name in set(data.remove):
            del result[name]
        changed: set[str] = set()
        for key in data.releases:
            row = store.release(db, target.catalog, key)
            if not row:
                raise ConflictError("Choose a published release from this instance’s catalog.")
            for model in pins(row.snapshot):
                if model.name in changed or model.name in data.remove:
                    raise ConflictError(f"Choose just one change for {model.name}.")
                changed.add(model.name)
                result[model.name] = model
    if not result:
        raise ConflictError("Keep at least one model or stop the instance instead.")
    if len(result) > 100 or len({m.digest for m in result.values()}) > 32:
        raise ConflictError("Use a smaller group of models on this instance.")
    if result == {m.name: m for m in active}:
        raise ConflictError("These releases are already serving.")
    return [result[k] for k in sorted(result)]


def differences(active: list[ModelPin], proposed: list[ModelPin]) -> list[ModelDifference]:
    old, new = {m.name: m for m in active}, {m.name: m for m in proposed}
    rows = []
    for name in sorted(old.keys() | new.keys()):
        before = old[name].versions if name in old else []
        after = new[name].versions if name in new else []
        row = ModelDifference(name=name, before=before, after=after, action="Keep",
                              impact="Clients keep the same version.")
        if not before:
            row.action, row.impact = "Add", "Available once the update finishes."
        elif not after:
            row.action, row.impact = "Remove", "Requests for this model will fail."
        elif old[name].digest != new[name].digest:
            row.action = "Update"
            missing = ", ".join("v" + v for v in before if v not in after)
            row.impact = (f"Requests pinned to {missing} will fail. Other clients use the new release."
                          if missing else "Clients will use the new release.")
        rows.append(row)
    return rows
