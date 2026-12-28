"""Serialize admissions and Kubernetes reconciliation on the same target row."""

from sqlmodel import Session, col, select

from app.db.entities import (
    CatalogReleaseEntity,
    ImportBindingEntity,
    ServingOperationEntity,
    ServingTargetEntity,
    UserEntity,
)


def targets(db: Session) -> list[ServingTargetEntity]:
    return list(db.exec(select(ServingTargetEntity).order_by(col(ServingTargetEntity.name))))


def get(db: Session, name: str) -> ServingTargetEntity | None:
    return db.get(ServingTargetEntity, name, populate_existing=True)


def lock(db: Session, name: str, *, skip: bool = False) -> ServingTargetEntity | None:
    query = select(ServingTargetEntity).where(ServingTargetEntity.name == name)
    return db.exec(query.with_for_update(skip_locked=skip).execution_options(populate_existing=True)).first()


def release(db: Session, catalog: str, digest: str) -> CatalogReleaseEntity | None:
    return db.get(CatalogReleaseEntity, (catalog, digest))


def binding(db: Session, catalog: str, name: str) -> ImportBindingEntity | None:
    return db.get(ImportBindingEntity, (catalog, name), populate_existing=True)


def operation(db: Session, name: str, revision: int) -> ServingOperationEntity | None:
    return db.get(ServingOperationEntity, (name, revision)) if revision else None


def current_operation(db: Session, target: ServingTargetEntity) -> ServingOperationEntity | None:
    """A failed candidate stays in history while the serving revision scales."""
    if target.applied and target.applied != target.revision:
        active = operation(db, target.name, target.applied)
        if active and active.phase == "Scaling":
            return active
    return operation(db, target.name, target.revision)


def retained(db: Session, name: str) -> list[ServingOperationEntity]:
    return list(db.exec(
        select(ServingOperationEntity)
        .where(ServingOperationEntity.target == name, ServingOperationEntity.phase == "Ready")
        .order_by(col(ServingOperationEntity.revision).desc())
    ))


def history(db: Session, name: str) -> list[str]:
    query = (
        select(ServingOperationEntity.digest)
        .where(ServingOperationEntity.target == name, ServingOperationEntity.phase == "Ready")
        .order_by(col(ServingOperationEntity.revision).desc())
    )
    return list(dict.fromkeys(db.exec(query)))


def save(db: Session, target: ServingTargetEntity, change: ServingOperationEntity | None = None) -> None:
    db.add(target)
    if change:
        db.add(change)
    db.commit()


def matching(db: Session, target: ServingTargetEntity) -> list[CatalogReleaseEntity]:
    return list(db.exec(select(CatalogReleaseEntity).where(CatalogReleaseEntity.target == target.catalog)))


def active_users(db: Session, users: list[int]) -> set[int]:
    query = select(UserEntity).where(col(UserEntity.id).in_(users), col(UserEntity.is_active).is_(True))
    return {user.id for user in db.exec(query) if user.id is not None}


def delete_target(db: Session, target: ServingTargetEntity) -> None:
    for change in db.exec(select(ServingOperationEntity).where(ServingOperationEntity.target == target.name)):
        db.delete(change)
    db.flush()
    db.delete(target)
    db.commit()
