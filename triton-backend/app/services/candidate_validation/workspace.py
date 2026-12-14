"""Resolve the engineer's selection against retained task records before queueing a job."""

from typing import Any
from uuid import UUID

from kubernetes import client  # type: ignore[import-untyped]
from kubernetes.client.rest import ApiException  # type: ignore[import-untyped]
from sqlmodel import Session

from app.core.identity import require_user_entity
from app.exceptions import ConflictError, ForbiddenError, ServiceUnavailableError
from app.repositories import operations, preparation
from app.schemas.operations import OperationResponse
from app.schemas.serving_metadata import Resources
from app.schemas.validation import ValidationReport
from app.services.builds.access import task_scope
from app.services.candidate_validation import attempts
from app.services.candidate_validation.execution import approved_binding, validation_namespace
from app.services.candidate_validation.options_resolver import (
    BUILD_IMAGE,
    SELECT_MODEL,
    Option,
    apply_resources,
    available,
)
from app.services.candidate_validation.options_resolver import (
    Evaluation as Evaluation,
)
from app.services.candidate_validation.options_resolver import (
    SharedInputs as SharedInputs,
)
from app.services.candidate_validation.options_resolver import (
    resolve as resolve,
)
from app.services.candidate_validation.review import ReviewDecision, Selection, record_review
from app.services.kubernetes_client import api_client
from app.services.operations import dto, service
from app.services.preparation_settings import effective
from app.services.publication import untested
from app.services.validation import check_report, document_digest


class ResourceSelection(Selection):
    resources: Resources


def select_resources(
    session: Session, claims: dict[str, Any], task: UUID, selection: ResourceSelection
) -> dict[str, str]:
    task_scope(claims, task)
    row = preparation.get(session, task, lock=True)
    actor = require_user_entity(session, claims)
    service.authorize(session, actor, operations.VALIDATION_KIND, str(task), "submit")
    options, _ = choices(session, claims, task)
    option = options.get(selection.identity)
    if not option:
        raise ConflictError("The validation profile changed. Select the model again.")
    if selection.resources == option.manifest.startup.resources_per_replica:
        return {"identity": selection.identity}
    # Apply changes to the original hardware profile, including when restoring GPU resources.
    base = option.base_manifest or option.manifest
    manifest = apply_resources(base, selection.resources)
    row.revision += 1
    preparation.add_event(session, row, actor.id or 0, "model_resources_selected", {
        "base": document_digest(base), "resources": selection.resources.model_dump(mode="json", by_alias=True),
    })
    session.add(row)
    session.commit()
    return {"identity": document_digest(manifest)}


def choices(session: Session, claims: dict[str, Any], task: UUID) -> tuple[dict[str, Option], list[str]]:
    task_scope(claims, task)
    service.authorize(session, require_user_entity(session, claims), operations.VALIDATION_KIND, str(task), "read")
    try:
        namespace = validation_namespace()
    except ValueError:
        if effective(session, task).require_model_validation:
            return {}, [
                "Publishing is blocked. Ask an administrator to configure a validation namespace. "
                "Changes in Settings → Model preparation apply to new handoffs only."
            ]
        return {}, ["To run this optional test, ask an administrator to configure the test namespace."]
    try:
        with api_client() as api:
            binding = approved_binding(client.CoreV1Api(api), task, namespace)
    except ApiException:
        raise ServiceUnavailableError("Could not read the validation inputs. Refresh to retry.") from None
    return available(session, task, binding)


def passing_evidence(option: Option, attempt: OperationResponse) -> bool:
    if attempt.state != "succeeded" or attempt.result.get("manifestDigest") != document_digest(option.manifest):
        return False
    try:
        report = ValidationReport.model_validate(attempt.result.get("report"))
        check_report(option.manifest, report)
        return report.status == "passed" and document_digest(report) == attempt.result.get("reportDigest")
    except ValueError:
        return False


def overview(session: Session, claims: dict[str, Any], task: UUID, *, manual_test: bool = False) -> dict[str, Any]:
    if not manual_test and not effective(session, task).require_model_validation:
        task_scope(claims, task)
        service.authorize(session, require_user_entity(session, claims), operations.VALIDATION_KIND, str(task), "read")
        candidates, next_action = untested.choices(session, task)
        messages = {
            "select_model": "Choose the prepared model folder under Conversion in the task workspace.",
            "build_image": "This task needs a serving image in the registry. Choose Build serving image.",
        }
        missing = [messages[next_action]] if next_action else []
        return {
            "validationRequired": False,
            "nextAction": next_action,
            "untestedChoices": [item.summary(key) for key, item in candidates.items()],
            "choices": [],
            "attempts": attempts.history(session, claims, task, 25, 0),
            "missing": missing,
        }
    options, missing = choices(session, claims, task)
    history = attempts.history(session, claims, task, 25, 0, identify_manifest=True)
    # Recent history is paged. A selected candidate may have last run much earlier.
    recent_ids = {attempt.id for attempt in history}
    latest = {}
    reviews = {}
    for row in operations.latest_validation_results(session, task):
        key = "sha256:" + row.payload_hash
        if key in options and (getattr(row, "result", {}) or {}).get("outcome") == "awaiting_review":
            reviews[key] = row.id
            if row.id not in recent_ids:
                history.append(dto(row))
        elif key in options and passing_evidence(options[key], dto(row)):
            latest[key] = row.id
            if row.id not in recent_ids:
                history.append(dto(row))
    can_review = False
    if reviews and not claims.get("token_use") and not claims.get("build_task_id"):
        assigned = preparation.get(session, task)
        actor = require_user_entity(session, claims)
        can_review = assigned.state == "claimed" and assigned.assignee_user_id == actor.id
    next_action = "select_model" if SELECT_MODEL in missing else None
    if missing == [BUILD_IMAGE]:
        next_action = "build_image"
    return {
        "missing": missing,
        "nextAction": next_action,
        "choices": [
            {
                "identity": key,
                "label": option.label,
                "candidateDigest": option.candidate,
                "manifest": option.manifest.model_dump(mode="json", by_alias=True),
                "passingAttempt": latest.get(key),
                **({"reviewAttempt": reviews[key], "canReview": can_review} if key in reviews else {}),
            }
            for key, option in options.items()
        ],
        "attempts": history,
    }


def decide(
    session: Session, claims: dict[str, Any], task: UUID, run_id: str, decision: ReviewDecision
) -> OperationResponse:
    actor = require_user_entity(session, claims)
    assigned = preparation.get(session, task, lock=True)
    if (
        actor.id is None
        or claims.get("token_use")
        or claims.get("build_task_id")
        or assigned.state != "claimed"
        or assigned.assignee_user_id != actor.id
    ):
        raise ForbiddenError("Only the assigned engineer can review this answer")
    options, _ = choices(session, claims, task)
    option = options.get(decision.identity)
    if not option or option.manifest.expected_outputs.uri != "builtin/engineer-review":
        raise ConflictError("Test inputs changed. Run the current model again.")
    return record_review(session, actor.id, assigned, task, run_id, decision, option)


def start(session: Session, claims: dict[str, Any], task: UUID, selection: Selection, key: str) -> OperationResponse:
    options, _ = choices(session, claims, task)
    option = options.get(selection.identity)
    if option is None:
        raise ConflictError("The selected validation inputs changed. Refresh and select the current candidate.")
    attempt = attempts.submit(session, claims, task, option.manifest, key)
    return attempts.with_manifest(attempt, selection.identity)
