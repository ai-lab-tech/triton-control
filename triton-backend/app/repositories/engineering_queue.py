"""Batch reads for already authorized task IDs."""
from datetime import datetime
from uuid import UUID

from sqlmodel import Session, col, func, select

from app.db.entities import (
    CandidateImportEntity,
    HandoffEntity,
    OperationEntity,
    PreparationSnapshotEntity,
    PreparationTaskEntity,
    PreparationTaskEventEntity,
    PublishDestinationEntity,
    TaskPublishDestinationEntity,
    TaskWorkspaceEntity,
    TeamEntity,
    TritonInstanceEntity,
    UserEntity,
)
from app.repositories.operations import VALIDATION_KIND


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


def previous_sources(
    session: Session, ids: set[UUID], actor: int, teams: list[UUID], *, admin: bool,
) -> list[HandoffEntity]:
    """A linked submission can belong to a different user or team."""
    task = PreparationTaskEntity
    query = select(HandoffEntity).join(
        task, col(task.id) == col(HandoffEntity.task_id),
    ).where(col(HandoffEntity.id).in_(ids))
    if not admin:
        query = query.where((col(task.submitter_user_id) == actor) | col(task.assigned_team_id).in_(teams))
    return list(session.exec(query))


def queue_state(session: Session, ids: list[UUID]) -> tuple[
    dict[UUID, CandidateImportEntity], dict[UUID, PreparationTaskEventEntity], set[UUID],
    dict[UUID, str], dict[str, OperationEntity],
]:
    """Fetch the newest candidate, publication and matching validation in bounded queries."""
    candidate, event, op = CandidateImportEntity, PreparationTaskEventEntity, OperationEntity
    ranking = select(candidate.installation_id, candidate.record_id, func.row_number().over(
        partition_by=col(candidate.task_id),
        order_by=(col(candidate.created_at).desc(), col(candidate.record_id).desc()),
    ).label("position")).where(col(candidate.task_id).in_(ids)).subquery()
    latest = {row.task_id: row for row in session.exec(select(candidate).join(
        ranking, (col(candidate.installation_id) == ranking.c.installation_id)
        & (col(candidate.record_id) == ranking.c.record_id)).where(ranking.c.position == 1)) if row.task_id}
    releases: dict[UUID, PreparationTaskEventEntity] = {}
    for entry in session.exec(select(event).where(col(event.task_id).in_(ids), event.action == "published")
                              .order_by(col(event.revision).desc())):
        releases.setdefault(entry.task_id, entry)
    spaces = set(session.exec(select(TaskWorkspaceEntity.task_id).where(
        col(TaskWorkspaceEntity.task_id).in_(ids), col(TaskWorkspaceEntity.workspace_id).is_not(None))))
    selected = TaskPublishDestinationEntity
    destinations = {task: name for task, name in session.exec(select(selected.task_id, PublishDestinationEntity.name)
                    .join(PublishDestinationEntity, col(PublishDestinationEntity.id) == col(selected.destination_id))
                    .where(col(selected.task_id).in_(ids)))}
    uris = {str(key): f"candidates/{row.candidate_digest[7:]}/startup.json" for key, row in latest.items()}
    checks: dict[str, OperationEntity] = {}
    if uris:
        for run in session.exec(select(op).where(op.kind == VALIDATION_KIND, col(op.target).in_(list(uris)))
                                .order_by(col(op.created_at).desc(), col(op.id).desc())):
            if run.payload.get("startup", {}).get("configuration", {}).get("uri") == uris[run.target]:
                checks.setdefault(run.target, run)
    return latest, releases, spaces, destinations, checks


def instance_names(session: Session, ids: set[int]) -> dict[int, str]:
    model = TritonInstanceEntity
    return {key: name for key, name in session.exec(select(model.id, model.name).where(
        col(model.id).in_(ids))) if key is not None} if ids else {}
