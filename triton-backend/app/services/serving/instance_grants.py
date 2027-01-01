"""Stable production instance identities and monitoring grants across use cases."""

from sqlmodel import Session

from app.db.entities import ServingTargetEntity, UseCaseEntity
from app.exceptions import ForbiddenError
from app.repositories import access_groups
from app.services import production_rollout
from app.services.import_bindings import policy_for


def community_id(target: ServingTargetEntity) -> str:
    return f"instance:{target.identity.hex}"


def governed_id(name: str) -> str | None:
    try:
        config = production_rollout.endpoint(name)
    except ForbiddenError:
        return None
    return f"rollout:{name}:{config.namespace}:{config.deployment}"


def assigned(case: UseCaseEntity) -> set[str]:
    return {key for key, mode in case.endpoints.items() if mode == "read"}


def readable(db: Session, uid: int, role: str, catalog: str, key: str | None) -> bool:
    if role != "member" or not key:
        return False
    rules = policy_for(db).targets
    for case in access_groups.use_cases(db, uid):
        if case.endpoints.get(key) == "read" and all(
            name not in rules or uid in rules[name].user_ids for name in (case.name, catalog)
        ):
            return True
    return False
