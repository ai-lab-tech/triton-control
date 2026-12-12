"""Record an assigned engineer’s decision on a retained validation result."""

from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StrictBool
from sqlmodel import Session

from app.core.canonical import digest
from app.db.entities import PreparationTaskEntity
from app.exceptions import ConflictError
from app.repositories import operations, preparation
from app.schemas.lineage import Digest
from app.schemas.operations import OperationResponse
from app.schemas.validation import ValidationReport
from app.services.candidate_validation.attestation import attest
from app.services.candidate_validation.options_resolver import Option
from app.services.candidate_validation.workload import REVIEW_CRITERIA
from app.services.operations import dto
from app.services.validation import check_report, document_digest


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    identity: Digest


class ReviewDecision(Selection):
    passed: StrictBool
    response_digest: Digest


def review_attestation(report: ValidationReport) -> dict[str, Any]:
    try:
        evidence = attest(report)
    except (OSError, ValueError):
        evidence = {}
    if not evidence:
        raise ConflictError("Ask an administrator to configure the validation signing key, then choose Passed again.")
    return evidence


def record_review(session: Session, actor_id: int, assigned: PreparationTaskEntity, task: UUID,
                  run_id: str, decision: ReviewDecision, option: Option) -> OperationResponse:
    row = operations.get(session, run_id, lock=True)
    if (
        row.target != str(task)
        or row.kind != operations.VALIDATION_KIND
        or row.result.get("manifestDigest") != decision.identity
    ):
        raise ConflictError("This review belongs to a different validation attempt")
    if row.state not in {"succeeded", "failed"} or not row.result.get("report"):
        raise ConflictError("This attempt has no answers to review")
    report = ValidationReport.model_validate(row.result["report"])
    if document_digest(report) != row.result.get("reportDigest"):
        raise ConflictError("This report changed. Refresh the task.")
    proof = report.engineer_review
    if (
        not proof
        or proof.response_digest != decision.response_digest
        or digest(row.result.get("reviewExamples")) != decision.response_digest
    ):
        raise ConflictError("The answers changed. Refresh the task.")
    outcome = "passed" if decision.passed else "failed"
    if option.manifest.criteria != REVIEW_CRITERIA:
        raise ConflictError("Engineer review requires a single human-review criterion.")
    check_report(option.manifest, report)
    if report.status == outcome and proof.reviewer_id == actor_id:
        if decision.passed and not (row.result.get("envelope") and row.result.get("signature")):
            row.result = {**row.result, **review_attestation(report)}
            session.add(row)
            session.commit()
            session.refresh(row)
        return dto(row)
    if (
        report.status != "awaiting_review"
        or row.state != "succeeded"
        or not any(r.id == run_id for r in operations.latest_validation_results(session, task))
    ):
        raise ConflictError("This attempt is no longer waiting for review")
    reviewed = datetime.now(timezone.utc)
    (criterion,) = option.manifest.criteria
    final = ValidationReport.model_validate(
        {
            **report.model_dump(by_alias=True),
            "status": outcome,
            "engineerReview": {"responseDigest": proof.response_digest, "reviewerId": actor_id, "reviewedAt": reviewed},
            "metrics": [{"criterion": criterion, "value": "1" if decision.passed else "0", "passed": decision.passed}],
        }
    )
    check_report(option.manifest, final)
    evidence = review_attestation(final) if decision.passed else {}
    row.state = "succeeded" if decision.passed else "failed"
    row.updated_at = reviewed.replace(tzinfo=None)
    row.message = "Model answer accepted" if decision.passed else "Model answer rejected"
    row.result = {
        **row.result,
        "finishedState": row.state,
        "outcome": outcome,
        "reportDigest": document_digest(final),
        "report": final.model_dump(mode="json", by_alias=True),
        **evidence,
    }
    assigned.revision += 1
    session.add(assigned)
    preparation.add_event(session, assigned, actor_id, "model_answer_reviewed", {"attempt": run_id, "outcome": outcome})
    session.add(row)
    session.commit()
    session.refresh(row)
    return dto(row)
