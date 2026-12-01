"""Persist writer-only connections, team grants, and task choices."""

from typing import Any
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.db.entities import PublishConnectionEntity, PublishDestinationEntity, TaskPublishDestinationEntity
from app.exceptions import ConflictError, NotFoundError


def connection(session: Session, key: UUID) -> PublishConnectionEntity:
    row = session.get(PublishConnectionEntity, key)
    if row is None:
        raise NotFoundError("Publication connection not found")
    return row


def connections(session: Session) -> list[PublishConnectionEntity]:
    return list(session.exec(select(PublishConnectionEntity).order_by(col(PublishConnectionEntity.name))))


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
    row.sqlmodel_update(fields)
    session.add(row)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise ConflictError("A destination with this name exists for the team") from None
    return row


def selected(session: Session, task_id: UUID) -> UUID | None:
    pick = session.get(TaskPublishDestinationEntity, task_id)
    return pick.destination_id if pick else None


def select_destination(session: Session, task_id: UUID, destination_id: UUID) -> None:
    pick = session.get(TaskPublishDestinationEntity, task_id) or TaskPublishDestinationEntity(task_id=task_id)
    pick.destination_id = destination_id
    session.add(pick)
    session.commit()
