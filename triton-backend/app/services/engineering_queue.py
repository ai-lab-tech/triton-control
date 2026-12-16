"""Compose authorized task summaries without provider calls or resource access grants."""
from typing import Any
from uuid import UUID

from sqlmodel import Session

from app.core import installation_policy
from app.db.entities import HandoffEntity
from app.repositories import conversion_exports, handoffs, operations, publish_destinations, task_workspaces
from app.repositories import engineering_queue as repository
from app.repositories import preparation as tasks
from app.schemas.engineering_queue import (
    CandidateSummary,
    CapturedFile,
    ConversionSummary,
    HandoffInputs,
    PublishedRelease,
    QueueEntry,
    TaskActions,
    TaskOverview,
    TaskSource,
)
from app.schemas.handoffs import MANUAL_REVIEW, missing_evaluation_inputs, passing_criterion
from app.schemas.preparation import TaskDTO
from app.services import preparation, task_workspace_access
from app.services.handoffs import evaluation_signature
from app.services.preparation_settings import effective, recorded


def _entries(session: Session, claims: dict[str, Any], rows: list[TaskDTO],
             handoff_rows: list[HandoffEntity]) -> list[QueueEntry]:
    actor, admin, role = preparation._actor(session, claims)
    eligible = tasks.eligible_members(session, {row.assigned_team_id for row in rows})
    receipts = {row.task_id: row for row in handoff_rows}
    snapshots = repository.snapshots(session, [row.source_snapshot_id for row in rows if row.source_snapshot_id])
    user_ids = {row.submitter_user_id for row in rows} | {row.assignee_user_id for row in rows if row.assignee_user_id}
    users, teams = repository.names(session, user_ids, {row.assigned_team_id for row in rows})
    previous = {
        row.task_id: UUID(value) for row in handoff_rows
        if (value := row.payload["request"].get("previous_handoff_id") or row.payload.get("inferred_handoff_id"))
    }
    labels = repository.previous_labels(
        session, set(previous.values()), actor, [] if admin else list(tasks.eligible_members(session, actor_id=actor)),
        admin=admin,
    ) if previous else {}
    published = repository.publication_dates(session, [row.id for row in rows]) if rows else {}
    limits = effective(session) if handoff_rows else None
    result = []
    for task in rows:
        needs_tests = False
        source = TaskSource()
        snapshot = snapshots.get(task.source_snapshot_id) if task.source_snapshot_id else None
        handoff = receipts.get(task.id)
        if snapshot:
            manifest = snapshot.manifest
            source = TaskSource(kind="experiment", revision=str(snapshot.id), snapshot_id=snapshot.id,
                                instance_id=snapshot.instance_id,
                                models=[model["name"] for model in manifest["request"]["models"]])
        elif handoff:
            request = handoff.payload["request"]
            lineage = request.get("lineage") or {}
            prior = previous.get(task.id)
            needs_tests = bool(
                limits and task.state != "cancelled" and preparation._handoff_missing(handoff)
                and recorded(session, limits, handoff.payload).require_model_validation
            )
            source = TaskSource(
                kind=request["source"]["kind"], revision=request["revision"], handoff_id=handoff.id,
                previous_handoff_id=prior if prior in labels else None,
                previous_label=labels.get(prior) if prior else None,
                breaking_api_change=request.get("breaking_api_change", False),
                mlflow_model=lineage.get("origin", {}).get("record_id"),
                previous_mlflow_model=(lineage.get("previous_serving_model") or {}).get("model_uri"),
            )
        member = actor in eligible.get(task.assigned_team_id, set()) and role in {"admin", "member"}
        assigned = member and task.assignee_user_id == actor
        mutable = task.state != "cancelled" and role in {"admin", "member"}
        team = teams.get(task.assigned_team_id)
        assignee = users.get(task.assignee_user_id, str(task.assignee_user_id)) if task.assignee_user_id else None
        denial = task_workspace_access.workspace_denial(
            task, assigned=assigned, has_snapshot=snapshot is not None, assignee_name=assignee,
        )
        result.append(QueueEntry(
            task=task, source=source, team_name=team.name if team else str(task.assigned_team_id),
            submitter_name=users.get(task.submitter_user_id, str(task.submitter_user_id)),
            assignee_name=assignee,
            test_data_needed=needs_tests, last_published_at=published.get(task.id),
            actions=TaskActions(add_test_data=mutable and needs_tests and task.submitter_user_id == actor,
                                claim=mutable and member and task.assignee_user_id is None,
                                release=mutable and task.assignee_user_id is not None and (assigned or admin),
                                request_information=mutable and (assigned or admin),
                                select_destination=bool(team and team.is_active) and preparation.can_select_destination(
                                    task.state, admin=admin, assigned=assigned),
                                read_validation=admin or assigned,
                                submit_validation=(admin and task.state not in {"cancelled", "awaiting_information"}
                                                   or assigned and task.state == "claimed"),
                                open_workspace=denial is None,
                                workspace_blocked_reason=denial.detail if denial else None),
        ))
    return result


def queue(session: Session, claims: dict[str, Any], limit: int = 50, offset: int = 0, *,
          view: str | None = None, search: str = "") -> list[QueueEntry]:
    installation_policy.require("development_jobs")
    rows = preparation.list_tasks(session, claims, limit, offset, view=view, search=search)
    return _entries(session, claims, rows, handoffs.for_tasks(session, [row.id for row in rows]))


def _handoff_inputs(payload: dict[str, Any]) -> HandoffInputs:
    source = payload["source"]
    dataset, baseline = payload.get("dataset"), payload.get("baseline")
    criteria = payload["request"].get("acceptance_criteria")
    return HandoffInputs(
        model_files=[CapturedFile.model_validate(item["file"]) for item in source.get("files", [source])],
        dataset=CapturedFile.model_validate(dataset["file"]) if dataset else None,
        baseline=CapturedFile.model_validate(baseline["file"]) if baseline else None,
        acceptance_criteria=criteria,
        invalid_criteria=criteria is not None and passing_criterion(criteria) is None,
        manual_review=criteria == MANUAL_REVIEW,
        identical_files=bool(dataset and baseline and dataset["file"]["digest"] == baseline["file"]["digest"]),
        test_inputs_provided=not missing_evaluation_inputs(dataset, baseline, criteria),
    )


def overview(session: Session, claims: dict[str, Any], task_id: UUID) -> TaskOverview:
    installation_policy.require("development_jobs")
    task = preparation.get_task(session, claims, task_id)
    receipts = handoffs.for_tasks(session, [task.id])
    entry = _entries(session, claims, [task], receipts)[0]
    handoff = receipts[0] if entry.source.handoff_id else None
    rows = repository.candidates(session, task_id)
    candidates = [CandidateSummary(installation_id=row.installation_id, record_id=row.record_id,
                                   candidate_digest=row.candidate_digest, created_at=row.created_at,
                                   models=row.result.get("models", []))
                  for row in rows]
    conversions = [ConversionSummary.model_validate(row) for row in conversion_exports.statuses(session, task_id)]
    destination = publish_destinations.selected_name(session, task_id)
    publication = tasks.latest_publication(session, task_id)
    receipt = publication.changes if publication else None
    policy = effective(session, task_id)
    required = policy.require_model_validation is not False
    latest = rows[-1] if rows else None
    current_inputs = True
    if latest and handoff:
        captured = latest.result.get("source_receipt", {}).get("evaluation", {})
        current_inputs = captured.get("signature") == evaluation_signature(handoff.payload)
    current = not publication or (
        (not latest or latest.created_at <= publication.created_at)
        and (not required or current_inputs)
        and (destination is None or publication.changes.get("destination") == destination)
    )
    run = (operations.latest_candidate_validation(session, task_id, latest.candidate_digest)
           if latest and current_inputs else None)
    envelope = ((run.result or {}).get("envelope") or {}) if run else {}
    last_test_state = run.state if run else None
    if run and run.state == "succeeded" and run.result.get("outcome") == "awaiting_review":
        last_test_state = "awaiting_review"
    workspace = task_workspaces.get(session, task_id)
    return TaskOverview(workspace_state=("not_created" if workspace is None else
                                         "deleted" if workspace.workspace_id is None else "created"),
                        test_data_requested=handoff is not None and tasks.test_data_requested(session, task_id),
                        handoff_inputs=_handoff_inputs(handoff.payload) if handoff else None,
                        versioning_required=(policy.require_s3_versioning is not False) if handoff else None,
                        validation_required=required, release_current=current,
                        last_test_state=last_test_state, test_valid_until=envelope.get("validUntil"),
                        published_release=PublishedRelease.model_validate(receipt) if receipt else None,
                        **entry.model_dump(), candidates=candidates, conversions=conversions,
                        publish_destination=destination)
