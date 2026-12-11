"""Development UI entry points for runner-owned publication destinations."""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from sqlmodel import Session

from app.api.errors import translate_app_errors
from app.core.security import get_claims
from app.db.database import get_session
from app.repositories import builds
from app.schemas.publish_destinations import (
    Choices,
    ConnectionDetails,
    Destination,
    DestinationInput,
    FolderPublish,
    GitProfileUpdate,
    GitRepository,
    NewConnection,
    Preview,
    ProbeResult,
    PublicationPlan,
    PublishCredentials,
    PublishSelection,
    WorkspacePublish,
    WriterOptions,
)
from app.services import publish_destinations as service
from app.services.publication.folder import publish_folder
from app.services.publication.images import workspace_runtime
from app.services.publication.workspace import publish_task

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


@router.put("/connections/{key}")
@translate_app_errors
def update_git_profile(key: UUID, request: GitProfileUpdate, session: Database, claims: Claims) -> ConnectionDetails:
    return service.update_git_profile(session, claims, key, request)


@router.delete("/connections/{key}", status_code=204)
@translate_app_errors
def delete_git_profile(key: UUID, session: Database, claims: Claims) -> Response:
    service.delete_profile(session, claims, key)
    return Response(status_code=204)


@router.delete("/{key}", status_code=204)
@translate_app_errors
def delete_destination(key: UUID, session: Database, claims: Claims) -> Response:
    service.delete_destination(session, claims, key)
    return Response(status_code=204)


@router.get("/connections/{key}/branches")
@translate_app_errors
def list_branches(key: UUID, session: Database, claims: Claims) -> list[str]:
    return service.branches(session, claims, key)


@router.post("/test")
@translate_app_errors
def test_destination(request: DestinationInput, session: Database, claims: Claims) -> DestinationInput | ProbeResult:
    checked = service.probe(session, claims, request)
    if isinstance(checked.metadata_connection, GitRepository):
        return ProbeResult(branch=checked.branch)
    return checked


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


@router.get("/tasks/{task_id}/images", include_in_schema=False)
@translate_app_errors
def production_images(task_id: UUID, session: Database, claims: Claims) -> list[dict[str, str]]:
    service.choices(session, claims, task_id)
    runtime = workspace_runtime(session, task_id)
    result = [{"image": runtime[1], "label": runtime[0], "source": "Workspace"}] if runtime else []
    result.extend({"image": image, "label": label, "source": "Task build"}
                  for image, label in builds.published_image_labels(session, str(task_id)).items()
                  if not runtime or image != runtime[1])
    return result


@router.get("/tasks/{task_id}/preview/{key}")
@translate_app_errors
def preview_destination(task_id: UUID, key: UUID, session: Database, claims: Claims) -> Preview:
    return service.preview_destination(session, claims, task_id, key)


@router.put("/tasks/{task_id}/selection")
@translate_app_errors
def select_destination(task_id: UUID, request: PublishSelection, session: Database, claims: Claims) -> Preview:
    return service.select_destination(session, claims, task_id, request.destination_id)


@router.get("/tasks/{task_id}/publication-plan")
@translate_app_errors
def publication_plan(task_id: UUID, session: Database, claims: Claims) -> PublicationPlan:
    return service.publication_plan(session, claims, task_id)


@router.post("/tasks/{task_id}/publish")
@translate_app_errors
def workspace_publish(task_id: UUID, request: WorkspacePublish, session: Database, claims: Claims) -> dict[str, Any]:
    return publish_task(session, claims, task_id, request)


@router.post("/tasks/{task_id}/folder-uploads", include_in_schema=False)
@translate_app_errors
def folder_uploads(task_id: UUID, request: FolderPublish, session: Database, claims: Claims) -> dict[str, Any]:
    return publish_folder(session, claims, task_id, request, prepare=True)


@router.post("/tasks/{task_id}/publish-folder", include_in_schema=False)
@translate_app_errors
def publish_uploaded_folder(task_id: UUID, request: FolderPublish, session: Database, claims: Claims) -> dict[str, Any]:
    return publish_folder(session, claims, task_id, request, prepare=False)
