"""HTTP and WebSocket endpoints for the global Argo Workflows integration."""

from typing import Any

import anyio
from fastapi import APIRouter, Depends, Request, WebSocket
from sqlmodel import Session

from app.api.errors import translate_app_errors
from app.core.access_control import is_member_or_admin, require_admin, require_member_or_admin
from app.core.identity import require_user_entity
from app.core.security import get_claims
from app.db.database import get_session, session_factory
from app.exceptions import BadRequestError, UnauthorizedError
from app.schemas import (
    ArgoWorkflowsStatusResponse,
    CreateWorkflowS3CredentialRequest,
    WorkflowS3CredentialDeleteResponse,
    WorkflowS3CredentialDTO,
)
from app.schemas.workflows import WorkflowS3ProfileChoice, WorkspaceArgoUpgradeResponse
from app.services.storage.s3_profiles import profile_dtos
from app.services.workflows import credentials, proxy, status, workspace_access

router = APIRouter(prefix="/api/workflows", tags=["workflows"])


@router.get("", response_model=ArgoWorkflowsStatusResponse)
@translate_app_errors
def get_argo_workflows_status(
    claims: dict[str, Any] = Depends(get_claims),
) -> ArgoWorkflowsStatusResponse:
    """Return readiness for the global Helm-managed Argo Workflows server."""
    require_member_or_admin(claims)
    return status.get_status()


@router.get("/s3-profile-choices", response_model=list[WorkflowS3ProfileChoice])
@translate_app_errors
def list_s3_profile_choices(
    session: Session = Depends(get_session),
    claims: dict[str, Any] = Depends(get_claims),
) -> list[WorkflowS3ProfileChoice]:
    require_member_or_admin(claims)
    require_user_entity(session, claims)
    return [WorkflowS3ProfileChoice(
        id=p.id, name=p.name, endpoint=p.endpoint, bucket=p.bucket, region=p.region,
        used_by_mlflow=p.used_by_mlflow, used_by_publish_destination=p.used_by_publish_destination,
    ) for p in profile_dtos(session)]


@router.post("/s3-credentials/{credential_id}/sync", response_model=WorkflowS3CredentialDTO)
@translate_app_errors
def sync_workflow_s3_credential(
    credential_id: int,
    session: Session = Depends(get_session),
    claims: dict[str, Any] = Depends(get_claims),
) -> WorkflowS3CredentialDTO:
    require_member_or_admin(claims)
    return credentials.retry_sync(session, claims, credential_id)


@router.get("/s3-credentials", response_model=list[WorkflowS3CredentialDTO])
@translate_app_errors
def list_workflow_s3_credentials(
    session: Session = Depends(get_session),
    claims: dict[str, Any] = Depends(get_claims),
) -> list[WorkflowS3CredentialDTO]:
    """List workflow S3 credentials managed by Triton Control."""
    require_member_or_admin(claims)
    return credentials.list_credentials(session, claims)


@router.post("/s3-credentials", response_model=WorkflowS3CredentialDTO)
@translate_app_errors
def create_workflow_s3_credential(
    request: CreateWorkflowS3CredentialRequest,
    session: Session = Depends(get_session),
    claims: dict[str, Any] = Depends(get_claims),
) -> WorkflowS3CredentialDTO:
    """Create a workflow S3 credential and mirror it as a Kubernetes secret."""
    require_member_or_admin(claims)
    if request.s3_profile_id is None:
        raise BadRequestError("Select an admin-configured S3 profile")
    return credentials.create_credential(request, session, claims)


@router.delete("/s3-credentials/{credential_id}", response_model=WorkflowS3CredentialDeleteResponse)
@translate_app_errors
def delete_workflow_s3_credential(
    credential_id: int,
    session: Session = Depends(get_session),
    claims: dict[str, Any] = Depends(get_claims),
) -> WorkflowS3CredentialDeleteResponse:
    """Delete a workflow S3 credential and its mirrored Kubernetes secret."""
    require_member_or_admin(claims)
    return credentials.delete_credential(session, credential_id, claims)


@router.post("/upgrade-workspaces", response_model=WorkspaceArgoUpgradeResponse)
@translate_app_errors
def upgrade_workspace_argo_access(claims: dict[str, Any] = Depends(get_claims)) -> WorkspaceArgoUpgradeResponse:
    """Migrate existing workspace credentials and environment without deleting data."""
    require_admin(claims)
    count = workspace_access.upgrade_workspaces()
    return WorkspaceArgoUpgradeResponse(
        upgraded_workspaces=count, message="Managed Argo access enabled; workspace pods roll to load the environment.",
    )


@router.api_route(
    "/workspaces/{namespace}/{workspace_name}/workflows", methods=["GET", "POST"], include_in_schema=False,
)
@router.api_route(
    "/workspaces/{namespace}/{workspace_name}/workflows/{workflow_name}",
    methods=["GET", "DELETE"], include_in_schema=False,
)
@router.api_route(
    "/workspaces/{namespace}/{workspace_name}/workflows/{workflow_name}/{action}",
    methods=["PUT"], include_in_schema=False,
)
@translate_app_errors
async def proxy_workspace_workflows(
    request: Request, namespace: str, workspace_name: str,
) -> Any:
    """Scope workspace credentials to validated submissions and their owner's workflows."""
    workflow_name = request.path_params.get("workflow_name", "")
    action = request.path_params.get("action", "")
    return await _proxy_workspace_workflows(request, namespace, workspace_name, workflow_name, action)


@router.api_route(
    "/workspaces/{namespace}/{workspace_name}/argo/{path:path}",
    methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"], include_in_schema=False,
)
@translate_app_errors
async def proxy_workspace_argo_cli(request: Request, namespace: str, workspace_name: str, path: str) -> Any:
    """Expose the standard Argo HTTP paths with workspace credential restrictions."""
    return await _proxy_workspace_workflows(request, namespace, workspace_name, "", "", cli_path=path)


async def _proxy_workspace_workflows(
    request: Request, namespace: str, workspace_name: str, workflow_name: str, action: str,
    *, cli_path: str | None = None,
) -> Any:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer":
        raise UnauthorizedError("Argo workspace authentication required")
    claims = await anyio.to_thread.run_sync(workspace_access.authenticate_workspace, namespace, workspace_name, token)
    if cli_path is not None:
        workflow_name, action = workspace_access.cli_workflow_route(request.method, cli_path)
    path = await anyio.to_thread.run_sync(workspace_access.workflow_path, workflow_name, action, claims)
    listing = not workflow_name and request.method == "GET"
    if listing:
        request = workspace_access.owner_filtered_request(request, claims)
    response = await proxy.proxy_http(path, request, claims)
    return await workspace_access.filter_list_response(response, claims) if listing else response


@router.api_route(
    "/proxy",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
    include_in_schema=False,
)
@router.api_route(
    "/proxy/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
    include_in_schema=False,
)
@translate_app_errors
async def proxy_argo_workflows(
    request: Request,
    path: str = "",
    claims: dict[str, Any] = Depends(get_claims),
) -> Any:
    """Proxy an authenticated member or admin request to Argo Server."""
    require_member_or_admin(claims)
    return await proxy.proxy_http(path, request, claims)


@router.websocket("/proxy")
@router.websocket("/proxy/{path:path}")
async def proxy_argo_workflows_websocket(
    websocket: WebSocket,
    path: str = "",
) -> None:
    """Proxy an authenticated member or admin WebSocket to Argo Server."""
    claims = websocket.session.get("user")
    if not claims or not is_member_or_admin(claims):
        await websocket.close(code=1008)
        return
    try:
        with session_factory() as session:
            user = require_user_entity(session, claims)
            if (
                not user.is_active
                or not is_member_or_admin({"role": user.role})
                or (
                    user.auth_provider == "local"
                    and claims.get("credential_version") is not None
                    and int(claims["credential_version"]) != user.credential_version
                )
            ):
                await websocket.close(code=1008)
                return
    except Exception:
        await websocket.close(code=1008)
        return
    await proxy.proxy_websocket(path, websocket)
