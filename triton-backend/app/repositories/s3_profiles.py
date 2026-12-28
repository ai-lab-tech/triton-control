"""Data-access helpers for reusable S3 deployment profiles."""

from __future__ import annotations

from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.db.entities import S3ProfileEntity
from app.exceptions import ConflictError
from app.repositories.publish_destinations import invalidate_checks


def get(session: Session, profile_id: int) -> S3ProfileEntity | None:
    row = session.get(S3ProfileEntity, profile_id)
    return row if row and not row.publication_only else None


def list_all(session: Session, *, include_publication: bool = False) -> list[S3ProfileEntity]:
    query = select(S3ProfileEntity).order_by(S3ProfileEntity.name)
    if not include_publication:
        query = query.where(col(S3ProfileEntity.publication_only).is_(False))
    return list(session.exec(query))


def list_by_name(session: Session, name: str, *, include_publication: bool = False) -> list[S3ProfileEntity]:
    query = select(S3ProfileEntity).where(S3ProfileEntity.name == name)
    if not include_publication:
        query = query.where(col(S3ProfileEntity.publication_only).is_(False))
    return list(session.exec(query))


def save(session: Session, profile: S3ProfileEntity, *, refresh: bool = True) -> S3ProfileEntity:
    name, profile_id = profile.name, profile.id
    session.add(profile)
    try:
        if profile_id is not None:
            session.flush()
            invalidate_checks(session, profile_id)
        session.commit()
    except IntegrityError:
        session.rollback()
        if any(row.id != profile_id for row in list_by_name(session, name, include_publication=True)):
            raise ConflictError("S3 profile name already exists") from None
        raise
    if refresh:
        session.refresh(profile)
    return profile


def create(session: Session, **values: Any) -> S3ProfileEntity:
    return save(session, S3ProfileEntity(**values))


def delete(session: Session, profile: S3ProfileEntity) -> None:
    session.delete(profile)
    session.commit()
