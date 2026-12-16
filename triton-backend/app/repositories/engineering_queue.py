"""Batch reads for already authorized task IDs."""
from datetime import datetime
from uuid import UUID

from sqlmodel import Session, col, func, select

from app.db.entities import (
    CandidateImportEntity,
    HandoffEntity,
    PreparationSnapshotEntity,
    PreparationTaskEntity,
    PreparationTaskEventEntity,
    TeamEntity,
    UserEntity,
)


def snapshots(session: Session, ids: list[UUID]) -> dict[UUID, PreparationSnapshotEntity]:
    return {row.id: row for row in session.exec(select(PreparationSnapshotEntity).where(
        col(PreparationSnapshotEntity.id).in_(ids),
    )).all()} if ids else {}


def names(session: Session, user_ids: set[int], team_ids: set[UUID]) -> tuple[dict[int, str], dict[UUID, TeamEntity]]:
    users = {row.id: row.name for row in session.exec(select(UserEntity).where(
        col(UserEntity.id).in_(user_ids),
    )).all() if row.id is not None}
    teams = {row.id: row for row in session.exec(select(TeamEntity).where(
        col(TeamEntity.id).in_(team_ids),
    )).all()}
    return users, teams


def candidates(session: Session, task_id: UUID) -> list[CandidateImportEntity]:
    return list(session.exec(select(CandidateImportEntity).where(
        CandidateImportEntity.task_id == task_id,
    ).order_by(col(CandidateImportEntity.created_at), col(CandidateImportEntity.record_id))).all())


def publication_dates(session: Session, ids: list[UUID]) -> dict[UUID, datetime]:
    event = PreparationTaskEventEntity
    rows = session.exec(select(event.task_id, func.max(col(event.created_at))).where(
        col(event.task_id).in_(ids), event.action == "published",
    ).group_by(col(event.task_id)))
    return {task_id: stamp for task_id, stamp in rows}


def previous_labels(
    session: Session, ids: set[UUID], actor: int, teams: list[UUID], *, admin: bool,
) -> dict[UUID, str]:
    """A linked submission can belong to a different user or team."""
    request = HandoffEntity.payload["request"]
    task = PreparationTaskEntity
    query = select(HandoffEntity.id, request["title"].as_string(), request["source"]["model"]).join(
        task, col(task.id) == col(HandoffEntity.task_id),
    ).where(col(HandoffEntity.id).in_(ids))
    if not admin:
        query = query.where((col(task.submitter_user_id) == actor) | col(task.assigned_team_id).in_(teams))
    labels = {}
    for handoff_id, title, model in session.exec(query):
        if model and len(model["versions"]) == 1:
            labels[handoff_id] = f"{model['name']}:{model['versions'][0]}"
        else:
            labels[handoff_id] = title
    return labels
