"""Persist writer-only connections, team grants, and task choices."""

from typing import Any
from uuid import UUID

from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.db.entities import (
    PreparationTaskEntity,
    PublishConnectionEntity,
    PublishDestinationEntity,
    TaskPublishDestinationEntity,
)
from app.exceptions import ConflictError, NotFoundError


def invalidate_checks(session: Session, key: UUID | int) -> None:
    dest = PublishDestinationEntity
    if isinstance(key, int):
        ids = select(PublishConnectionEntity.id).where(PublishConnectionEntity.s3_profile_id == key)
        matches = col(dest.model_connection).in_(ids) | col(dest.metadata_connection).in_(ids)
    else:
        matches = (col(dest.model_connection) == key) | (col(dest.metadata_connection) == key)
    session.execute(update(dest).where(matches).values(last_check=None).execution_options(synchronize_session=False))


def locked_destination(session: Session, key: UUID) -> PublishDestinationEntity:
    row = session.get(PublishDestinationEntity, key, with_for_update=True)
    if row is None:
        raise NotFoundError("Publish destination not found")
    return row


def connection(session: Session, key: UUID, *, lock: bool = False) -> PublishConnectionEntity:
    row = session.get(PublishConnectionEntity, key, with_for_update=lock)
    if row is None:
        raise NotFoundError("Publication connection not found")
    return row


def connections(session: Session) -> list[PublishConnectionEntity]:
    return list(session.exec(select(PublishConnectionEntity).order_by(col(PublishConnectionEntity.name))))


def profile_link(session: Session, profile_id: int) -> PublishConnectionEntity | None:
    return session.exec(select(PublishConnectionEntity).where(
        PublishConnectionEntity.s3_profile_id == profile_id
    )).first()


def destination_usage(session: Session) -> dict[UUID | int, list[str]]:
    """Group current grants by saved Git connection or reusable S3 profile."""
    connection, dest = PublishConnectionEntity, PublishDestinationEntity
    rows = session.exec(select(connection.id, connection.s3_profile_id, dest.name).join(
        dest, (col(dest.model_connection) == connection.id) | (col(dest.metadata_connection) == connection.id)
    ).distinct().order_by(dest.name))
    usage: dict[UUID | int, list[str]] = {}
    for key, profile_id, name in rows:
        names = usage.setdefault(profile_id or key, [])
        if name not in names:
            names.append(name)
    return usage


def uses_profile(session: Session, profile_id: int) -> bool:
    links = select(PublishConnectionEntity.id).where(PublishConnectionEntity.s3_profile_id == profile_id)
    return session.exec(select(PublishDestinationEntity.id).where(
        col(PublishDestinationEntity.model_connection).in_(links)
        | col(PublishDestinationEntity.metadata_connection).in_(links)
    )).first() is not None


def destinations(session: Session, team: UUID | None) -> list[PublishDestinationEntity]:
    query = select(PublishDestinationEntity).order_by(col(PublishDestinationEntity.name))
    if team is not None:
        query = query.where(PublishDestinationEntity.team_id == team)
    return list(session.exec(query))


def save_destination(session: Session, key: UUID | None, fields: dict[str, Any]) -> PublishDestinationEntity:
    row = session.get(PublishDestinationEntity, key) if key else PublishDestinationEntity(**fields)
    if row is None:
        raise NotFoundError("Publish destination not found")
    if row.team_id != fields["team_id"]:
        raise ConflictError("Create a separate destination for another team")
    # Preserve the original pointer on edits, including the per-task default (None).
    if key:
        fields["location"]["pointer_name"] = row.location.get("pointer_name", row.location.get("target_name"))
    row.sqlmodel_update(fields)
    session.add(row)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise ConflictError("A destination with this name exists for the team") from None
    return row


def profile_ids(session: Session, rows: list[PublishDestinationEntity]) -> dict[UUID, int]:
    ids = {key for row in rows for key in (row.model_connection, row.metadata_connection)}
    if not ids:
        return {}
    query = select(PublishConnectionEntity.id, PublishConnectionEntity.s3_profile_id).where(
        col(PublishConnectionEntity.id).in_(ids)
    )
    return {key: profile for key, profile in session.exec(query) if profile is not None}


def delete_unused(session: Session, row: PublishConnectionEntity | PublishDestinationEntity) -> None:
    if isinstance(row, PublishConnectionEntity):
        used = session.exec(select(PublishDestinationEntity.id).where(
            (PublishDestinationEntity.model_connection == row.id)
            | (PublishDestinationEntity.metadata_connection == row.id)
        )).first()
    else:
        selections = select(TaskPublishDestinationEntity.task_id).join(PreparationTaskEntity).where(
            TaskPublishDestinationEntity.destination_id == row.id, PreparationTaskEntity.state != "cancelled"
        )
        used = session.exec(selections).first()
    if used:
        raise ConflictError("Choose another profile or destination wherever this one is used before deleting it")
    try:
        if isinstance(row, PublishDestinationEntity):
            cancelled = select(PreparationTaskEntity.id).where(PreparationTaskEntity.state == "cancelled")
            session.execute(delete(TaskPublishDestinationEntity).where(
                col(TaskPublishDestinationEntity.destination_id) == row.id,
                col(TaskPublishDestinationEntity.task_id).in_(cancelled)
            ))
        session.delete(row)
        session.commit()
    except IntegrityError:
        session.rollback()
        raise ConflictError("This item is still in use") from None


def selected_name(session: Session, task_id: UUID) -> str | None:
    return session.exec(select(PublishDestinationEntity.name).join(TaskPublishDestinationEntity).where(
        TaskPublishDestinationEntity.task_id == task_id
    )).first()


def selected(session: Session, task_id: UUID) -> UUID | None:
    pick = session.get(TaskPublishDestinationEntity, task_id)
    return pick.destination_id if pick else None


def select_destination(session: Session, task_id: UUID, destination_id: UUID) -> None:
    pick = session.get(TaskPublishDestinationEntity, task_id) or TaskPublishDestinationEntity(task_id=task_id)
    pick.destination_id = destination_id
    session.add(pick)
    session.commit()
