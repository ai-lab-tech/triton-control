"""Handoff receipt and recipient-scoped notification persistence."""

from collections.abc import Iterable
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select as sql_select
from sqlmodel import Session, col, select

from app.db.entities import (
    HandoffEntity,
    HandoffEvaluationEntity,
    HandoffNotificationEntity,
    PreparationTaskEntity,
    PreparationTaskEventEntity,
)
from app.exceptions import NotFoundError
from app.schemas.handoffs import PreviousHandoff


def companions(source: dict[str, Any]) -> list[dict[str, Any]]:
    second = source.get("additional_model")
    models = [second] if second else source.get("additional_models", [])
    return [{"name": m["name"], "versions": sorted(m["versions"])} for m in models]


def find_source(
    session: Session, installation: str, revision: str, endpoint: str, bucket: str, key: str,
    version: str | None, kind: str = "s3", *, model_name: str | None = None, model_versions: tuple[str, ...] = (),
    additional: list[dict[str, Any]] | None = None,
) -> HandoffEntity | None:
    """Match captured source identity, including receipts written before source hashing.

    An unpinned selector reuses its first captured receipt; an explicit version
    matches the captured version. Never infer identity from a profile/record label.
    """
    payload = HandoffEntity.payload
    statement = select(HandoffEntity).where(
        payload["request"]["origin"]["installation_id"].as_string() == installation,
        payload["request"]["revision"].as_string() == revision,
        payload["source"]["endpoint"].as_string() == endpoint,
        payload["source"]["bucket"].as_string() == bucket,
        payload["source"]["key"].as_string() == key,
    )
    if kind == "s3_repository":
        source = payload["request"]["source"]
        statement = statement.where(
            source["kind"].as_string() == kind,
            source["model"]["name"].as_string() == model_name,
        )
    else:
        # Legacy single-object receipts can omit the default kind.
        statement = statement.where(
            (payload["request"]["source"]["kind"].as_string() == "s3")
            | payload["request"]["source"]["kind"].as_string().is_(None)
        )
    if version is None:
        statement = statement.where(payload["request"]["source"]["version_id"].as_string().is_(None))
    else:
        statement = statement.where(payload["source"]["version_id"].as_string() == version)
    matches = session.exec(statement.order_by(col(HandoffEntity.created_at), col(HandoffEntity.id)))
    if model_name is None:
        return matches.first()
    # JSON array equality differs between PostgreSQL and SQLite. Filter by name
    # in SQL and compare the exact version set on the matching receipts.
    return next(
        (row for row in matches
         if tuple(sorted(row.payload["request"]["source"]["model"]["versions"])) == model_versions
         and companions(row.payload["request"]["source"]) == (additional or [])),
        None,
    )


def folder_history(
    session: Session, installation: str, endpoint: str, bucket: str, key: str,
    actor: int, teams: list[UUID], *, admin: bool,
) -> Iterable[HandoffEntity]:
    """Newest first, restricted to visible submissions from the same repository."""
    payload = HandoffEntity.payload
    task = PreparationTaskEntity
    query = select(HandoffEntity).join(task, col(task.id) == col(HandoffEntity.task_id)).where(
        col(task.state) != "cancelled",
        # Explicitly linked folders can inherit the MLflow installation. The
        # service checks their predecessor before accepting a foreign origin.
        (payload["request"]["origin"]["installation_id"].as_string() == installation)
        | payload["request"]["previous_handoff_id"].as_string().is_not(None),
        payload["request"]["lineage"]["origin"]["record_id"].as_string().is_(None),
        payload["request"]["source"]["model"]["name"].as_string().is_(None),
        payload["request"]["source"]["kind"].as_string() == "s3_repository",
        payload["source"]["endpoint"].as_string() == endpoint,
        payload["source"]["bucket"].as_string() == bucket,
        payload["source"]["key"].as_string() == key,
    )
    if not admin:
        query = query.where((col(task.submitter_user_id) == actor) | col(task.assigned_team_id).in_(teams))
    ordered = query.order_by(col(HandoffEntity.created_at).desc(), col(HandoffEntity.id).desc())
    return session.exec(ordered.execution_options(yield_per=25))


def instance_predecessors(
    session: Session, instance_id: int, model: str, version: int,
    actor: int, teams: list[UUID], *, admin: bool,
) -> list[PreviousHandoff]:
    """Find the latest compatible submission per visible API on this local instance.

    A linked submission inherits its predecessor's installation, even when the
    selected model belongs to a local Triton instance.
    """
    payload = HandoffEntity.payload
    request = payload["request"]
    source = request["source"]
    query = sql_select(
        col(HandoffEntity.id), col(HandoffEntity.task_id), col(HandoffEntity.created_at),
        payload["api_target_id"].as_string(), request["title"].as_string(), source["model"]["versions"],
        request["breaking_api_change"].as_boolean(),
    ).join(PreparationTaskEntity, col(PreparationTaskEntity.id) == col(HandoffEntity.task_id)).where(
        col(PreparationTaskEntity.state) != "cancelled",
        request["origin"]["record_id"].as_string() == f"instance:{instance_id}:{model}",
        source["kind"].as_string() == "s3_repository",
        source["model"]["name"].as_string() == model,
        source["additional_model"]["name"].as_string().is_(None),
        source["additional_models"][0]["name"].as_string().is_(None),
    )
    if not admin:
        query = query.where(
            (col(PreparationTaskEntity.submitter_user_id) == actor)
            | col(PreparationTaskEntity.assigned_team_id).in_(teams)
        )
    matches: list[PreviousHandoff] = []
    closed: set[str] = set()
    rows = session.execute(query.order_by(col(HandoffEntity.created_at).desc(), col(HandoffEntity.id).desc()))
    for receipt, task, created, target, title, versions, breaking in rows:
        key = target or str(task)
        if key in closed:
            continue
        # A breaking submission starts a new API history, even if its version is too high.
        if breaking:
            closed.add(key)
        if not versions or len(versions) != 1 or int(versions[0]) > version:
            continue
        # A correction to the same version continues the chain. Never replace
        # a newer submission with a higher version from before a numbering reset.
        matches.append(PreviousHandoff(id=receipt, title=title, version=versions[0], created_at=created))
        closed.add(key)
    return sorted(matches, key=lambda item: int(item.version), reverse=True)


def unique_mlflow_handoff(
    session: Session, installation: str, model_uri: str, actor: int, teams: list[UUID], *, admin: bool,
) -> UUID | None:
    """Select the newest visible revision only when all matches belong to one API."""
    origin = HandoffEntity.payload["request"]["lineage"]["origin"]
    query = select(HandoffEntity).join(
        PreparationTaskEntity, col(PreparationTaskEntity.id) == col(HandoffEntity.task_id),
    ).where(
        origin["installation_id"].as_string() == installation,
        origin["record_id"].as_string() == model_uri,
    )
    if not admin:
        query = query.where(
            (col(PreparationTaskEntity.submitter_user_id) == actor)
            | col(PreparationTaskEntity.assigned_team_id).in_(teams)
        )
    rows = session.exec(query.order_by(col(HandoffEntity.created_at).desc(), col(HandoffEntity.id).desc())).all()
    roots = {row.payload.get("api_target_id") or str(row.task_id) for row in rows}
    return rows[0].id if len(roots) == 1 else None


def find_identity(session: Session, identity: str) -> HandoffEntity | None:
    return session.exec(select(HandoffEntity).where(HandoffEntity.identity_digest == identity)).first()


def with_evaluation(row: HandoffEntity, evaluation: HandoffEvaluationEntity | None) -> HandoffEntity:
    if evaluation is None:
        return row
    values = evaluation.payload
    payload = {**row.payload, "request": {**row.payload["request"], **values["request"]},
               "dataset": values["dataset"], "baseline": values["baseline"]}
    payload["request_digest"] = values["request_digest"]
    return HandoffEntity(**{**row.model_dump(), "payload": payload})


def save_evaluation(session: Session, handoff_id: UUID, payload: dict[str, Any]) -> None:
    supplement = session.get(HandoffEvaluationEntity, handoff_id) or HandoffEvaluationEntity(handoff_id=handoff_id)
    supplement.payload = payload
    session.add(supplement)
    session.flush()


def for_tasks(session: Session, task_ids: list[UUID]) -> list[HandoffEntity]:
    if not task_ids:
        return []
    rows = session.exec(select(HandoffEntity, HandoffEvaluationEntity).outerjoin(
        HandoffEvaluationEntity, col(HandoffEvaluationEntity.handoff_id) == col(HandoffEntity.id)
    ).where(col(HandoffEntity.task_id).in_(task_ids))).all()
    return [with_evaluation(row, evaluation) for row, evaluation in rows]


def get(session: Session, handoff_id: UUID) -> HandoffEntity:
    row = session.get(HandoffEntity, handoff_id)
    if row is None:
        raise NotFoundError("Handoff not found")
    return with_evaluation(row, session.get(HandoffEvaluationEntity, row.id))


def add(session: Session, row: HandoffEntity, recipients: list[int]) -> None:
    session.add(row)
    session.flush()
    session.add_all([HandoffNotificationEntity(handoff_id=row.id, user_id=user) for user in recipients])
    session.flush()


def requested_evaluations(session: Session, actor: int, ids: list[UUID]) -> set[UUID]:
    if not ids:
        return set()
    return set(session.exec(select(HandoffEntity.id)
        .join(PreparationTaskEntity, col(PreparationTaskEntity.id) == col(HandoffEntity.task_id))
        .join(PreparationTaskEventEntity, col(PreparationTaskEventEntity.task_id) == col(HandoffEntity.task_id))
        .where(col(HandoffEntity.id).in_(ids), PreparationTaskEntity.submitter_user_id == actor,
               PreparationTaskEventEntity.action == "test_data_requested")).all())


def notify(session: Session, handoff_id: UUID, recipients: list[int]) -> None:
    """Resurface the single notification per recipient when the handoff changes."""
    if not recipients:
        return
    existing = session.exec(select(HandoffNotificationEntity).where(
        HandoffNotificationEntity.handoff_id == handoff_id,
        col(HandoffNotificationEntity.user_id).in_(recipients),
    ))
    by_user = {row.user_id: row for row in existing}
    stamp = datetime.utcnow()
    for user in set(recipients):
        row = by_user.get(user) or HandoffNotificationEntity(handoff_id=handoff_id, user_id=user)
        row.read_at = None
        row.created_at = stamp
        session.add(row)


def notifications(session: Session, actor: int, limit: int, offset: int) -> list[HandoffNotificationEntity]:
    return list(
        session.exec(
            select(HandoffNotificationEntity)
            .where(HandoffNotificationEntity.user_id == actor)
            .order_by(
                col(HandoffNotificationEntity.read_at).is_not(None),
                col(HandoffNotificationEntity.created_at).desc(),
                col(HandoffNotificationEntity.id),
            )
            .offset(offset)
            .limit(limit)
        ).all()
    )


def mark_read(session: Session, actor: int, notification_id: UUID) -> HandoffNotificationEntity:
    row = session.exec(
        select(HandoffNotificationEntity)
        .where(HandoffNotificationEntity.id == notification_id, HandoffNotificationEntity.user_id == actor)
        .with_for_update()
    ).first()
    if row is None:
        raise NotFoundError("Notification not found")
    if row.read_at is None:
        row.read_at = datetime.utcnow()
    session.add(row)
    session.commit()
    return row
