"""Production catalog and independently approved rollout."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlmodel import Session

from app.api.errors import translate_app_errors
from app.core.security import get_claims
from app.db.database import get_session
from app.schemas.community_serving import CreateTarget, ServeRelease, TargetStatus
from app.schemas.model_import import (
    ImportBinding,
    ImportCheck,
    ImportPreview,
    ImportResult,
    ImportSelection,
    ImportSource,
    ModelCatalog,
    RolloutApproval,
    RolloutResult,
    RolloutReview,
    SavedBinding,
)
from app.services import import_bindings, model_import, production_rollout
from app.services.serving import admission

router = APIRouter(prefix="/api/models", tags=["model-import"])
Claims = Annotated[dict[str, Any], Depends(get_claims)]
Database = Annotated[Session, Depends(get_session)]


@router.get("", response_model_exclude_unset=True)
@translate_app_errors
def catalog(session: Database, claims: Claims) -> ModelCatalog:
    data = admission.serving_catalog(session, claims)
    data["live"] = production_rollout.live_releases({entry["target"] for entry in data["entries"]})
    return ModelCatalog.model_validate(data)


@router.put("/bindings")
@translate_app_errors
def save_binding(data: ImportBinding, session: Database, claims: Claims) -> SavedBinding:
    return SavedBinding.model_validate(import_bindings.save(session, claims, data))


@router.post("/browse")
@translate_app_errors
def browse(data: ImportSource, session: Database, claims: Claims) -> list[str]:
    return model_import.discover(session, claims, data)


@router.post("/test")
@translate_app_errors
def test_import(data: ImportPreview, session: Database, claims: Claims, auto_profiles: bool = False) -> ImportCheck:
    return ImportCheck.model_validate(
        model_import.inspect_release(session, claims, data, persist=False, auto_profiles=auto_profiles)
    )


@router.post("/import")
@translate_app_errors
def import_release(data: ImportSelection, session: Database, claims: Claims) -> ImportResult:
    return ImportResult.model_validate(model_import.inspect_release(session, claims, data, persist=True))


@router.post("/review", operation_id="reviewRollout")
@translate_app_errors
def review_rollout(data: RolloutReview, session: Database, claims: Claims) -> RolloutResult:
    return RolloutResult.model_validate(production_rollout.rollout(session, claims, data))


@router.post("/approve", operation_id="approveRollout")
@translate_app_errors
def approve_rollout(data: RolloutApproval, session: Database, claims: Claims) -> RolloutResult:
    return RolloutResult.model_validate(production_rollout.rollout(session, claims, data))


@router.post("/targets", operation_id="createServingTarget")
@translate_app_errors
def create_target(data: CreateTarget, session: Database, claims: Claims) -> TargetStatus:
    return admission.create(session, claims, data)


@router.post("/serve", operation_id="serveRelease", status_code=202)
@translate_app_errors
def serve_release(data: ServeRelease, session: Database, claims: Claims) -> TargetStatus:
    return admission.submit(session, claims, data)


@router.get("/targets", operation_id="listServingTargets")
@translate_app_errors
def list_targets(session: Database, claims: Claims) -> list[TargetStatus]:
    return admission.visible(session, claims)
