"""Development UI entry points for runner-owned publication destinations."""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlmodel import Session

from app.api.errors import translate_app_errors
from app.core.security import get_claims
from app.db.database import get_session
from app.schemas.publish_destinations import (
    Choices,
    ConnectionDetails,
    Destination,
    DestinationInput,
    NewConnection,
    Preview,
    PublishCredentials,
    PublishSelection,
    WriterOptions,
)
from app.services import publish_destinations as service

router = APIRouter(prefix="/api/publish-destinations", tags=["publish-destinations"])
Database = Annotated[Session, Depends(get_session)]
Claims = Annotated[dict[str, Any], Depends(get_claims)]


@router.get("")
@translate_app_errors
def list_destinations(session: Database, claims: Claims, task_id: UUID | None = None) -> Choices:
    return service.choices(session, claims, task_id)


@router.get("/connections")
@translate_app_errors
def list_connections(session: Database, claims: Claims) -> WriterOptions:
    return service.connections_for_admin(session, claims)


@router.post("/connections", status_code=201)
@translate_app_errors
def create_connection(request: NewConnection, session: Database, claims: Claims) -> ConnectionDetails:
    return service.add_connection(session, claims, request)


@router.put("/connections/{key}/credentials")
@translate_app_errors
def rotate_credentials(key: UUID, request: PublishCredentials, session: Database, claims: Claims) -> ConnectionDetails:
    return service.rotate(session, claims, key, request)


@router.get("/connections/{key}/branches")
@translate_app_errors
def list_branches(key: UUID, session: Database, claims: Claims) -> list[str]:
    return service.branches(session, claims, key)


@router.post("/test")
@translate_app_errors
def test_destination(request: DestinationInput, session: Database, claims: Claims) -> DestinationInput:
    return service.probe(session, claims, request)


@router.post("", status_code=201)
@translate_app_errors
def create_destination(request: DestinationInput, session: Database, claims: Claims) -> Destination:
    return service.save(session, claims, request)


@router.put("/{key}")
@translate_app_errors
def update_destination(key: UUID, request: DestinationInput, session: Database, claims: Claims) -> Destination:
    return service.save(session, claims, request, key)


@router.get("/tasks/{task_id}/choices")
@translate_app_errors
def workspace_choices(task_id: UUID, session: Database, claims: Claims) -> Choices:
    return service.choices(session, claims, task_id)


@router.put("/tasks/{task_id}/selection")
@translate_app_errors
def select_destination(task_id: UUID, request: PublishSelection, session: Database, claims: Claims) -> Preview:
    return service.select_destination(session, claims, task_id, request.destination_id)
