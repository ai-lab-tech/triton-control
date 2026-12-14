"""Persistence of admin overrides; no policy or environment lookup."""

from typing import Any

from sqlmodel import Session, select

from app.db.entities import HandoffEntity, PreparationConfigEntity


def get(session: Session) -> PreparationConfigEntity | None:
    return session.get(PreparationConfigEntity, 1)


# All pre-policy handoffs shared one installation policy. Keep a single immutable
# snapshot across resets instead of modifying append-only handoff history.
LEGACY_HANDOFF_POLICY = 2


def legacy_requirements(session: Session) -> dict[str, Any] | None:
    row = session.get(PreparationConfigEntity, LEGACY_HANDOFF_POLICY)
    return row.limits if row else None


def pin_legacy_requirements(session: Session, requirements: dict[str, bool]) -> None:
    if legacy_requirements(session) is not None:
        return
    missing = HandoffEntity.payload["requirements"]["require_s3_versioning"].as_boolean().is_(None)
    if session.exec(select(HandoffEntity.id).where(missing).limit(1)).first() is not None:
        session.add(PreparationConfigEntity(id=LEGACY_HANDOFF_POLICY, limits=requirements))


def save(session: Session, limits: dict[str, Any] | None) -> None:
    row = get(session)
    if limits is None:
        if row is not None:
            session.delete(row)
    else:
        row = row or PreparationConfigEntity()
        row.limits = limits
        session.add(row)
    session.commit()
