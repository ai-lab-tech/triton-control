"""Persistence for target-scoped profiles and immutable imported releases."""

from sqlmodel import Session, col, select

from app.db.entities import (
    CatalogReleaseEntity,
    ImportBindingEntity,
    LocalBindingPolicyEntity,
    ServingTargetEntity,
    UserEntity,
)


def policy(session: Session) -> LocalBindingPolicyEntity | None:
    return session.get(LocalBindingPolicyEntity, 1, populate_existing=True)


def bindings(session: Session, target: str | None = None) -> list[ImportBindingEntity]:
    query = select(ImportBindingEntity).execution_options(populate_existing=True)
    if target is not None:
        query = query.where(ImportBindingEntity.target == target)
    return list(session.exec(query))


def binding(session: Session, target: str, name: str) -> ImportBindingEntity | None:
    return session.get(ImportBindingEntity, (target, name), populate_existing=True)


def releases(session: Session, targets: set[str] | None = None) -> list[CatalogReleaseEntity]:
    query = select(CatalogReleaseEntity).order_by(col(CatalogReleaseEntity.imported_at).desc())
    if targets is not None:
        query = query.where(col(CatalogReleaseEntity.target).in_(targets))
    return list(session.exec(query))


def release(session: Session, target: str, digest: str) -> CatalogReleaseEntity | None:
    return session.get(CatalogReleaseEntity, (target, digest))


def save(session: Session, row: CatalogReleaseEntity | ImportBindingEntity) -> None:
    session.add(row)
    session.commit()


def references(session: Session, target: str | None = None) -> set[tuple[str, str]]:
    bindings = {(row.target, key) for row in releases(session, {target} if target else None)
                for key in row.snapshot.get("revisions", {})}
    for endpoint in session.exec(select(ServingTargetEntity)):
        bindings.update((endpoint.catalog, key) for key in endpoint.profiles)
    return bindings


def importer_names(session: Session, ids: set[int]) -> dict[int, str]:
    return {user.id: user.name for user in session.exec(select(UserEntity).where(col(UserEntity.id).in_(ids)))
            if user.id is not None}


def remove(session: Session, row: ImportBindingEntity) -> None:
    session.delete(row)
    session.commit()
