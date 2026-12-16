"""Production catalog and independently approved rollout."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlmodel import Session

from app.api.errors import translate_app_errors
from app.core.security import get_claims
from app.db.database import get_session
from app.schemas.model_import import (
    ImportBinding,
    ImportPreview,
    ImportSelection,
    ImportSource,
    RolloutApproval,
    RolloutReview,
)
from app.services import import_bindings, model_import, production_rollout

router = APIRouter(prefix="/api/models", tags=["model-import"])
Claims = Annotated[dict[str, Any], Depends(get_claims)]
Database = Annotated[Session, Depends(get_session)]


@router.get("")
@translate_app_errors
def catalog(session: Database, claims: Claims) -> dict[str, Any]:
    return import_bindings.catalog(session, claims)


@router.put("/bindings")
@translate_app_errors
def save_binding(data: ImportBinding, session: Database, claims: Claims) -> dict[str, int]:
    return import_bindings.save(session, claims, data)


@router.post("/browse")
@translate_app_errors
def browse(data: ImportSource, session: Database, claims: Claims) -> list[str]:
    return model_import.discover(session, claims, data)


@router.post("/test")
@translate_app_errors
def test_import(data: ImportPreview, session: Database, claims: Claims, auto_profiles: bool = False) -> dict[str, Any]:
    return model_import.inspect_release(session, claims, data, persist=False, auto_profiles=auto_profiles)


@router.post("/import")
@translate_app_errors
def import_release(data: ImportSelection, session: Database, claims: Claims) -> dict[str, Any]:
    return model_import.inspect_release(session, claims, data, persist=True)


@router.post("/review", operation_id="reviewRollout")
@translate_app_errors
def review_rollout(data: RolloutReview, session: Database, claims: Claims) -> dict[str, Any]:
    return production_rollout.rollout(session, claims, data)


@router.post("/approve", operation_id="approveRollout")
@translate_app_errors
def approve_rollout(data: RolloutApproval, session: Database, claims: Claims) -> dict[str, Any]:
    return production_rollout.rollout(session, claims, data)
