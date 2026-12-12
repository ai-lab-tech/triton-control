"""Use cases for per-user Development workspaces on Kubernetes."""

from __future__ import annotations

import os
from datetime import datetime
from typing import Any

from sqlmodel import Session

from app.core import installation_policy
from app.core.identity import require_user_entity
from app.db.entities import CodeServerEntity
from app.exceptions import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from app.repositories import developments as code_servers
from app.repositories import preparation as task_repository
from app.repositories import task_workspaces as associations
from app.schemas import CodeServerDeleteResponse, CodeServerDTO, CreateCodeServerRequest
from app.services.development import kubernetes as k8s
from app.services.kubernetes_client import in_cluster_namespace, is_running_in_cluster
from app.services.oidc.config import kubernetes_enabled
from app.services.registry_settings import apply_registry_settings
from app.services.task_workspace_access import guard


def list_code_servers(session: Session, claims: dict[str, Any]) -> list[CodeServerDTO]:
    installation_policy.require("development_tools")
    user = require_user_entity(session, claims)
    rows = code_servers.list_for_owner(session, user.id or 0)
    visible = []
    for row in rows:
        try:
            guard(session, row)
        except (ForbiddenError, ConflictError):
            visible.append(workspace_dto(row).model_copy(update={
                "url": "", "status": "cleanup_only", "applied_resources": [],
                "status_message": "Editor access has ended. You can delete this task workspace.",
            }))
            continue
        _refresh_status(session, row)
        visible.append(workspace_dto(row, session))
    return visible


def create_code_server(
    request: CreateCodeServerRequest,
    session: Session,
    claims: dict[str, Any],
) -> CodeServerDTO:
    installation_policy.require("development_tools")
    require_kubernetes_enabled()
    user = require_user_entity(session, claims)
    owner_id = user.id or 0
    if code_servers.find_first_for_owner(session, owner_id):
        raise BadRequestError(
            "A Development workspace already exists for this user. Delete it before creating a new one.",
        )
    name = request.name
    resource_prefix = _resource_prefix(owner_id, name)
    namespace = workspace_namespace()
    statefulset_name = resource_prefix
    service_name = f"{resource_prefix}-svc"
    secret_name = f"{resource_prefix}-secret"
    request = apply_registry_settings(request, session)
    applied_resources = k8s.apply_code_server_resources(
        request,
        namespace=namespace,
        statefulset_name=statefulset_name,
        service_name=service_name,
        secret_name=secret_name,
    )

    values = {
        "namespace": namespace,
        "statefulset_name": statefulset_name,
        "service_name": service_name,
        "secret_name": secret_name,
        "image": request.image,
        "url": "",
        "status": "creating",
        "status_message": "Kubernetes resources applied; waiting for pod readiness.",
        "applied_resources": applied_resources,
        "updated_at": datetime.utcnow(),
    }
    row = code_servers.create(
        session,
        owner_user_id=owner_id,
        name=name,
        **values,
    )
    if row.id:
        row.url = proxy_url(row.id)
        row = code_servers.save(session, row)
    return workspace_dto(row)


def get_code_server(session: Session, claims: dict[str, Any], code_server_id: int) -> CodeServerDTO:
    installation_policy.require("development_tools")
    row = _get_owned(session, claims, code_server_id)
    _refresh_status(session, row)
    return workspace_dto(row, session)


def get_owned_code_server(session: Session, claims: dict[str, Any], code_server_id: int) -> CodeServerEntity:
    """Return an owned Development entity for internal proxy use."""
    installation_policy.require("development_tools")
    return _get_owned(session, claims, code_server_id)


def delete_code_server(
    session: Session,
    claims: dict[str, Any],
    code_server_id: int,
) -> CodeServerDeleteResponse:
    installation_policy.require("development_tools")
    require_kubernetes_enabled()
    user = require_user_entity(session, claims)
    row = code_servers.find_by_id(session, code_server_id)
    if row is None:
        raise NotFoundError("Workspace not found")
    association = associations.for_workspace(session, code_server_id)
    task_id = association.task_id if association else None
    if task_id is not None:
        task_repository.get(session, task_id, lock=True)
        association = associations.get(session, task_id)
        if association is None or association.workspace_id != code_server_id:
            raise NotFoundError("Task workspace has already been deleted or replaced")
    if not (association and user.is_active and user.role.lower() == "admin"):
        _ensure_owner(row, user.id or 0)
    namespace = row.namespace
    try:
        message = k8s.delete_code_server_resources(
            namespace=namespace,
            statefulset_name=row.statefulset_name,
            service_name=row.service_name,
            secret_name=row.secret_name,
        )
    except Exception as exc:
        raise BadRequestError("Kubernetes configuration could not be loaded") from exc
    if association:
        task = task_repository.get(session, association.task_id)
        task.revision += 1
        task_repository.add_event(session, task, user.id or 0, "workspace_deleted", {
            "workspace_id": row.id, "namespace": namespace, "workspace": row.statefulset_name,
        })
        association.workspace_id = None
        associations.save(session, association)
    code_servers.delete(session, row)
    return CodeServerDeleteResponse(status="deleted", message=message, namespace=namespace, task_id=task_id)


def _get_owned(session: Session, claims: dict[str, Any], code_server_id: int) -> CodeServerEntity:
    user = require_user_entity(session, claims)
    if (
        not user.is_active
        or user.role.strip().lower() not in {"admin", "member"}
        or (
            user.auth_provider == "local"
            and claims.get("credential_version") is not None
            and int(claims["credential_version"]) != user.credential_version
        )
    ):
        raise ForbiddenError("Development workspace access denied")
    row = code_servers.find_by_id(session, code_server_id)
    if not row:
        raise NotFoundError("Development workspace not found")
    _ensure_owner(row, user.id or 0)
    guard(session, row)
    return row


def _ensure_owner(row: CodeServerEntity, owner_id: int) -> None:
    if row.owner_user_id != owner_id:
        raise ForbiddenError("Development workspace access denied")


def _refresh_status(session: Session, row: CodeServerEntity) -> None:
    if not kubernetes_enabled():
        status = "unavailable"
        message = "Kubernetes is disabled for Triton Control; workspace status cannot be refreshed."
        if status != row.status or message != row.status_message:
            row.status = status
            row.status_message = message
            row.updated_at = datetime.utcnow()
            code_servers.save(session, row)
        return
    try:
        status, message = k8s.read_status(row.namespace, row.statefulset_name)
    except Exception:
        return
    if status != row.status or message != row.status_message:
        row.status = status
        row.status_message = message
        row.updated_at = datetime.utcnow()
        code_servers.save(session, row)


def workspace_dto(row: CodeServerEntity, session: Session | None = None) -> CodeServerDTO:
    association = associations.for_workspace(session, row.id) if session is not None and row.id else None
    return CodeServerDTO(
        id=row.id or 0,
        name=row.name,
        namespace=row.namespace,
        statefulset_name=row.statefulset_name,
        service_name=row.service_name,
        image=row.image,
        url=proxy_url(row.id or 0),
        status=row.status,
        status_message=row.status_message,
        applied_resources=row.applied_resources or [],
        storage_size=association.configuration.get("storage_size") if association else None,
        task_title=task_repository.get(session, association.task_id).title if session and association else None,
    )


def require_kubernetes_enabled() -> None:
    if not kubernetes_enabled():
        raise BadRequestError(
            "Development workspaces are available only when Kubernetes is enabled for Triton Control",
        )


def workspace_namespace() -> str:
    control_ns = in_cluster_namespace() if is_running_in_cluster() else ""
    if control_ns:
        return control_ns
    configured = (
        os.getenv("TRITON_CONTROL_NAMESPACE")
        or os.getenv("KUBERNETES_NAMESPACE")
        or os.getenv("POD_NAMESPACE")
        or ""
    ).strip()
    return configured or "triton-control"


def _resource_prefix(owner_id: int, name: str) -> str:
    base = f"code-{owner_id}-{name}"
    return base[:52].rstrip("-")


def proxy_url(code_server_id: int) -> str:
    return f"/api/development/{code_server_id}/proxy/?workspace=/workspace/.triton-control/workspace.code-workspace"
