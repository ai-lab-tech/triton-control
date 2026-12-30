"""Data-access helpers for ``UserEntity`` rows.

Provides fine-grained query and mutation functions used by service modules:
  ``count(session)``                      — total number of users (used to
                                             detect whether bootstrap is needed).
  ``find_by_id`` / ``find_by_email`` /
  ``find_by_oidc_subject``                — single-row lookups.
  ``list_all(session)``                   — all users ordered by creation time.
  ``has_any_admin(session)``              — ``True`` when at least one admin
                                             account exists.
  ``has_active_local_admin_login(session)``— ``True`` when at least one active
                                             admin with a password hash exists.
  ``create`` / ``save`` / ``delete``      — lifecycle helpers.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete as sa_delete
from sqlalchemy import func, text, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.db.entities import AccountLifecycleTokenEntity, S3ProfileEntity, TritonInstanceEntity, UserEntity
from app.exceptions import ConflictError


def count(session: Session) -> int:
    return len(session.exec(select(UserEntity.id)).all())


def find_by_id(session: Session, user_id: int) -> UserEntity | None:
    return session.get(UserEntity, user_id)


def find_by_email(session: Session, email: str) -> UserEntity | None:
    return session.exec(select(UserEntity).where(UserEntity.email == email)).first()


def find_by_oidc_subject(session: Session, subject: str) -> UserEntity | None:
    return session.exec(select(UserEntity).where(UserEntity.oidc_subject == subject)).first()


def list_all(session: Session) -> list[UserEntity]:
    return list(session.exec(select(UserEntity).order_by(UserEntity.created_at.desc())).all())  # type: ignore[attr-defined]


def has_any_admin(session: Session) -> bool:
    rows = session.exec(select(UserEntity.role)).all()
    return any((role or "").strip().lower() == "admin" for role in rows)


def is_last_active_admin_for_update(session: Session, user_id: int) -> bool:
    """Serialize competing removals until the caller commits or rolls back."""
    if session.get_bind().dialect.name == "postgresql":
        # Include concurrent promotions and activations in the same write order.
        session.execute(text("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE"))
    else:
        # SQLite serializes writers. Take its write lock before the admin query.
        session.execute(text("UPDATE users SET id = id WHERE 1 = 0"))
    active_admin_ids = session.exec(
        select(UserEntity.id)
        .where(col(UserEntity.is_active).is_(True), func.lower(func.trim(UserEntity.role)) == "admin")
        .limit(2)
    ).all()
    return active_admin_ids == [user_id]


def has_active_local_admin_login(session: Session) -> bool:
    administrator = select(UserEntity.id).where(
        func.lower(func.trim(UserEntity.auth_provider)) == "local",
        func.lower(func.trim(UserEntity.role)) == "admin",
        col(UserEntity.is_active).is_(True),
        func.length(UserEntity.password_hash) > 0,
    ).limit(1)
    return session.exec(administrator).first() is not None


def save(session: Session, user: UserEntity, *, refresh: bool = True) -> UserEntity:
    session.add(user)
    session.commit()
    if refresh:
        session.refresh(user)
    return user


def delete(session: Session, user: UserEntity) -> None:
    try:
        _delete_with_references(session, user)
    except IntegrityError as exc:
        # Roll back token cleanup too if a dependency still prevents deletion.
        session.rollback()
        if getattr(exc.orig, "pgcode", None) != "23503" and getattr(
            exc.orig, "sqlite_errorname", None
        ) != "SQLITE_CONSTRAINT_FOREIGNKEY":
            raise
        table = getattr(getattr(exc.orig, "diag", None), "table_name", None)
        dependency = {
            "triton_instances": "Triton instances",
            "s3_profiles": "S3 profiles",
            "workflow_s3_credentials": "workflow S3 credentials",
            "code_servers": "workspaces",
        }.get(table or "", "other resources")
        raise ConflictError(
            f"This account is still referenced by {dependency}. Resolve those dependencies before retrying."
        ) from exc


def _delete_with_references(session: Session, user: UserEntity) -> None:
    user_id = user.id
    if user_id is not None:
        # Shared resources outlive their creator.
        session.exec(
            update(TritonInstanceEntity)
            .where(col(TritonInstanceEntity.created_by_user_id) == user_id)
            .values(created_by_user_id=None)
        )
        session.exec(
            update(S3ProfileEntity).where(col(S3ProfileEntity.owner_user_id) == user_id).values(owner_user_id=None)
        )
        # Tokens issued for this account become meaningless once the account is
        # removed and otherwise prevent deletion through their foreign key.
        session.exec(sa_delete(AccountLifecycleTokenEntity).where(col(AccountLifecycleTokenEntity.user_id) == user_id))
        # Keep tokens issued by this administrator valid, but detach their
        # optional audit reference before removing the administrator.
        session.exec(
            update(AccountLifecycleTokenEntity)
            .where(col(AccountLifecycleTokenEntity.created_by_user_id) == user_id)
            .values(created_by_user_id=None)
        )
    session.delete(user)
    session.commit()


def create(session: Session, **values: Any) -> UserEntity:
    return save(session, UserEntity(**values))


def create_oidc_user(session: Session, user: UserEntity) -> UserEntity:
    """Concurrent first-login requests may both observe a missing account."""
    try:
        return save(session, user)
    except IntegrityError as exc:
        session.rollback()
        if getattr(exc.orig, "pgcode", None) != "23505" and getattr(
            exc.orig, "sqlite_errorname", None
        ) != "SQLITE_CONSTRAINT_UNIQUE":
            raise
        existing = find_by_email(session, user.email)
        if not (existing and existing.auth_provider == "oidc" and user.oidc_subject
                and existing.oidc_subject == user.oidc_subject):
            raise
        return existing
