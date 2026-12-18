"""Handoff and private in-app notification HTTP boundary."""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query
from sqlmodel import Session

from app.api.errors import translate_app_errors
from app.core.security import get_claims
from app.db.database import get_session
from app.schemas.handoffs import (
    EvaluationUpdate,
    HandoffReceipt,
    HandoffRequest,
    HandoffSubmissionPolicy,
    NotificationDTO,
    PreviousHandoff,
    S3Input,
    S3RepositoryInput,
    SourceCheck,
)
from app.schemas.lineage import Identity
from app.schemas.model_names import TritonModelName
from app.schemas.operations import OperationResponse
from app.schemas.s3 import S3ListResponse
from app.services import handoff_capture, handoff_repositories, handoff_sources, handoffs

router = APIRouter(prefix="/api/preparation", tags=["handoffs"])


@router.get("/handoff-submission-policy", response_model=HandoffSubmissionPolicy)
@translate_app_errors
def submission_policy(session: Session = Depends(get_session),
                      claims: dict[str, Any] = Depends(get_claims)) -> HandoffSubmissionPolicy:
    return handoffs.submission_policy(session, claims)


@router.get("/handoff-predecessors")
@translate_app_errors
def instance_predecessors(
    model: TritonModelName, instance_id: int = Query(gt=0),
    version: str = Query(pattern=r"^[1-9][0-9]*$", max_length=19),
    session: Session = Depends(get_session), claims: dict[str, Any] = Depends(get_claims),
) -> list[PreviousHandoff]:
    return handoffs.instance_predecessors(session, claims, instance_id, model, int(version))


@router.get("/handoff-files")
@translate_app_errors
def browse_source(profile_id: int = Query(gt=0), prefix: str = Query(default="", max_length=1024),
                  session: Session = Depends(get_session),
                  claims: dict[str, Any] = Depends(get_claims)) -> S3ListResponse:
    handoffs.submission_policy(session, claims)
    return handoff_sources.browse(session, profile_id, prefix)


@router.post("/handoff-source-check", response_model_exclude_none=True)
@translate_app_errors
def check_source(source: S3RepositoryInput | S3Input, session: Session = Depends(get_session),
                 require_s3_versioning: bool | None = None, installation_id: Identity | None = None,
                 claims: dict[str, Any] = Depends(get_claims)) -> SourceCheck:
    history = None
    policy = handoffs.submission_policy(session, claims, require_s3_versioning)
    try:
        if isinstance(source, S3Input):
            versioned = handoff_sources.check_source(session, source, require_versioning=policy.require_s3_versioning)
        else:
            versioned, detected = handoff_repositories.inspect_source(
                session, source, require_versioning=policy.require_s3_versioning,
            )
            if detected:
                history = handoffs.folder_history(session, claims, source, *detected, installation_id or "")
    except handoff_repositories.MissingVersionError:
        versioned = False
    return SourceCheck(versioned=versioned, require_s3_versioning=policy.require_s3_versioning, repository=history)


@router.post("/handoff-captures", response_model=OperationResponse, status_code=202)
@translate_app_errors
def capture(request: HandoffRequest, idempotency_key: str = Header(alias="Idempotency-Key"),
            session: Session = Depends(get_session), claims: dict[str, Any] = Depends(get_claims)) -> OperationResponse:
    return handoff_capture.submit(session, claims, request, idempotency_key)


@router.post("/handoffs", response_model=HandoffReceipt)
@translate_app_errors
def submit(
    request: HandoffRequest, session: Session = Depends(get_session), claims: dict[str, Any] = Depends(get_claims)
) -> HandoffReceipt:
    return handoffs.submit(session, claims, request)


@router.get("/handoffs/{handoff_id}", response_model=HandoffReceipt)
@translate_app_errors
def get(
    handoff_id: UUID, session: Session = Depends(get_session), claims: dict[str, Any] = Depends(get_claims)
) -> HandoffReceipt:
    return handoffs.get(session, claims, handoff_id)


@router.put("/handoffs/{handoff_id}/evaluation", response_model=HandoffReceipt)
@translate_app_errors
def update_evaluation(handoff_id: UUID, request: EvaluationUpdate, session: Session = Depends(get_session),
                      claims: dict[str, Any] = Depends(get_claims)) -> HandoffReceipt:
    return handoffs.update_evaluation(session, claims, handoff_id, request)


@router.get("/notifications", response_model=list[NotificationDTO])
@translate_app_errors
def notifications(
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0, le=1000000),
    session: Session = Depends(get_session),
    claims: dict[str, Any] = Depends(get_claims),
) -> list[NotificationDTO]:
    return handoffs.notifications(session, claims, limit, offset)


@router.put("/notifications/{notification_id}/read", response_model=NotificationDTO)
@translate_app_errors
def read(
    notification_id: UUID, session: Session = Depends(get_session), claims: dict[str, Any] = Depends(get_claims)
) -> NotificationDTO:
    return handoffs.read_notification(session, claims, notification_id)
