"""Open a task-scoped workspace with durable association and verified init staging."""

import tempfile
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sqlmodel import Session

from app.core import installation_policy
from app.db.entities import CodeServerEntity, TaskWorkspaceEntity
from app.exceptions import ConflictError, ForbiddenError, NotFoundError, ServiceUnavailableError
from app.repositories import developments
from app.repositories import preparation as tasks
from app.repositories import task_workspaces as repository
from app.schemas.development import CreateCodeServerRequest
from app.schemas.task_workspaces import (
    OpenTaskWorkspace,
    SnapshotFile,
    TaskWorkspaceDTO,
    WorkspaceInputs,
    WorkspaceSizing,
)
from app.services import gpu_capacity, handoff_sources, task_workspace_sizing
from app.services import task_workspace_access as access
from app.services.development import kubernetes as k8s
from app.services.development import profiles, workspaces
from app.services.preparation_settings import effective
from app.services.registry_settings import apply_registry_settings


def document(task_id: UUID, inputs: WorkspaceInputs, download_timeout: int = 3600) -> dict[str, Any]:
    return {
        "schema_version": 1, "task_id": str(task_id),
        "max_input_bytes": sum(item.artifact.file.size for item in inputs.files),
        "download_timeout_seconds": download_timeout,
        "snapshot": inputs.snapshot.model_dump(mode="json"),
        "expected_behavior": inputs.expected_behavior, "acceptance_criteria": inputs.acceptance_criteria,
        "conversion_directory": "/workspace/conversion",
        "files": [{"path": item.role + "/" + item.artifact.file.path,
                   "size": item.artifact.file.size, "digest": item.artifact.file.digest,
                   **({"snapshot_id": str(item.artifact.snapshot_id)} if isinstance(item.artifact, SnapshotFile)
                      else {"version_id": item.artifact.version_id})} for item in inputs.files],
    }


def open_workspace(session: Session, claims: dict[str, Any], task_id: UUID,
                   request: OpenTaskWorkspace) -> TaskWorkspaceDTO:
    installation_policy.require("development_tools")
    workspaces.require_kubernetes_enabled()
    if claims.get("token_use"):
        raise ForbiddenError("Interactive credentials are required to open task workspaces")
    recovery = request.admin_recovery_reason is not None
    try:
        actor = access.authorize(session, claims, task_id, recovery=recovery, lock=True)
        inputs = access.load_inputs(session, task_id)
        association = repository.get(session, task_id)
        if association is not None and association.workspace_id is not None:
            frozen = WorkspaceInputs.model_validate(association.inputs)
            if (inputs.snapshot != frozen.snapshot or
                    [f for f in inputs.files if f.role == "source"] != [f for f in frozen.files if f.role == "source"]):
                raise ConflictError("Task workspace model source has changed")
            inputs = frozen
            saved = CreateCodeServerRequest.model_validate(association.configuration)
            workspace_config = saved.model_copy(update=request.workspace.model_dump(exclude_unset=True))
        else:
            explicit = "storage_size" in request.workspace.model_fields_set
            size = task_workspace_sizing.storage_size(
                sum(item.artifact.file.size for item in inputs.files), effective(session),
                request.workspace.storage_size if explicit else None,
            )
            workspace_config = request.workspace.model_copy(update={"storage_size": size})
        request = request.model_copy(update={"workspace": workspace_config})
        access.authorize_inputs(session, inputs)
        workspace = _reserve_workspace(session, task_id, actor, request, inputs)
        # Persist intent before any Kubernetes writes. The same task/name is reused
        # after a crash; no background process-local scheduling state is required.
        session.commit()
        access.authorize(session, claims, task_id, recovery=recovery, lock=True)
        access.authorize_inputs(session, inputs)
        current = repository.get(session, task_id)
        if current is None or current.workspace_id != workspace.id:
            raise ConflictError("Task workspace changed during creation; retry")
        session.refresh(workspace)
        _provision_workspace(session, workspace, request, task_id, inputs)
        session.commit()
        return TaskWorkspaceDTO(task_id=task_id, workspace=workspaces.workspace_dto(workspace, session))
    except Exception:
        session.rollback()
        raise


def _reserve_workspace(
    session: Session, task_id: UUID, actor: int, request: OpenTaskWorkspace, inputs: WorkspaceInputs,
) -> CodeServerEntity:
    """Reserve identity and audit intent within the caller's task lock."""
    association = repository.get(session, task_id)
    configuration = request.workspace.model_dump(mode="json")
    if association is not None and association.workspace_id is not None:
        workspace = developments.find_by_id(session, association.workspace_id)
        if workspace is None:
            raise ConflictError("Task workspace association requires administrator recovery")
        if workspace.owner_user_id != actor:
            raise ConflictError("Another user owns this task workspace; an administrator must delete it first")
        saved = CreateCodeServerRequest.model_validate(association.configuration)
        if (saved.model_dump(mode="json") != configuration
                or association.recovery_reason != request.admin_recovery_reason
                or association.inputs != inputs.model_dump(mode="json")):
            raise ConflictError("Task workspace already exists with different inputs or settings")
    else:
        name = "task-" + task_id.hex[:24] + "-" + uuid4().hex[:12]
        namespace = workspaces.workspace_namespace()
        workspace = CodeServerEntity(
            owner_user_id=actor, name=name, namespace=namespace, statefulset_name=name,
            service_name=name + "-svc", secret_name=name + "-secret", image=request.workspace.image,
            status="staging", status_message="Task inputs must be verified before the editor starts.",
        )
        repository.save_workspace(session, workspace)
        association = association or TaskWorkspaceEntity(task_id=task_id)
        association.workspace_id = workspace.id
        association.configuration = configuration
        association.inputs = inputs.model_dump(mode="json")
        association.recovery_reason = request.admin_recovery_reason
        repository.save(session, association)
        task = tasks.get(session, task_id)
        task.revision += 1
        tasks.add_event(session, task, actor, "workspace_requested", {
            "workspace_id": workspace.id, "admin_recovery_reason": request.admin_recovery_reason,
        })
    return workspace


def _provision_workspace(
    session: Session, workspace: CodeServerEntity, request: OpenTaskWorkspace,
    task_id: UUID, inputs: WorkspaceInputs,
) -> None:
    """Record complete apply independently of the observed Kubernetes pod status."""
    installation_policy.require("development_tools")
    if not workspace.applied_resources or workspace.status not in {"ready", *k8s.WORKSPACE_STARTUP_STATUSES}:
        configured = apply_registry_settings(request.workspace, session)
        workspace.applied_resources = []
        try:
            workspace.applied_resources = k8s.apply_code_server_resources(
                configured, namespace=workspace.namespace, statefulset_name=workspace.statefulset_name,
                service_name=workspace.service_name, secret_name=workspace.secret_name,
                task_document=document(task_id, inputs, effective(session).transfer_timeout_seconds),
            )
        except Exception as exc:
            workspace.status = "blocked"
            workspace.status_message = (
                gpu_capacity.REJECTED if isinstance(exc, gpu_capacity.CapacityRejected)
                else "Workspace provisioning was interrupted. Reopen the task workspace to retry."
            )
            repository.save_workspace(session, workspace)
            session.commit()
            raise ServiceUnavailableError(workspace.status_message) from None
        workspace.status = "creating"
        workspace.status_message = "Verifying task inputs before starting the editor."
        repository.save_workspace(session, workspace)


def workspace_sizing(session: Session, claims: dict[str, Any], task_id: UUID) -> WorkspaceSizing:
    if claims.get("token_use"):
        raise ForbiddenError("Interactive credentials are required to size task workspaces")
    access.authorize(session, claims, task_id)
    inputs = access.load_inputs(session, task_id)
    access.authorize_inputs(session, inputs)
    limits = effective(session)
    total = sum(item.artifact.file.size for item in inputs.files)
    association = repository.get(session, task_id)
    existing = (CreateCodeServerRequest.model_validate(association.configuration)
                if association is not None and association.workspace_id is not None else None)
    return WorkspaceSizing(input_bytes=total,
                           recommended_gib=task_workspace_sizing.recommended_gib(total),
                           maximum_gib=limits.max_workspace_storage_gib,
                           default_image=CreateCodeServerRequest().image,
                           existing_storage_size=existing.storage_size if existing else None,
                           existing_image=existing.image if existing else None,
                           existing_gpu_count=max(0, existing.gpu_count or 0) if existing else None,
                           existing_cpu=existing.cpu if existing else None,
                           existing_memory=existing.memory if existing else None)


def get_workspace(session: Session, claims: dict[str, Any], task_id: UUID) -> TaskWorkspaceDTO:
    installation_policy.require("development_tools")
    association = repository.get(session, task_id)
    if association is None or association.workspace_id is None:
        raise NotFoundError("No workspace has been opened for this task")
    return TaskWorkspaceDTO(task_id=task_id,
                            workspace=workspaces.get_code_server(session, claims, association.workspace_id))


def input_file(session: Session, namespace: str, name: str, token: str, index: int) -> Path:
    installation_policy.require("development_tools")
    workspace = profiles.authenticate_workspace(session, namespace, name, token)
    access.guard(session, workspace)
    association = repository.for_workspace(session, workspace.id or 0)
    if association is None:
        raise ForbiddenError("This workspace has no task inputs")
    inputs = WorkspaceInputs.model_validate(association.inputs)
    if index < 0 or index >= len(inputs.files):
        raise NotFoundError("Task input not found")
    # Download to a private bounded temporary file. Only verified bytes leave the
    # backend; source credentials remain here and are never included in task.json.
    with tempfile.NamedTemporaryFile(prefix="task-input-", delete=False) as handle:
        destination = Path(handle.name)
    try:
        artifact = inputs.files[index].artifact
        if isinstance(artifact, SnapshotFile):
            from app.services.snapshots.inputs import download
            download(session, artifact, destination)
        else:
            handoff_sources.download(session, artifact, destination)
        session.expire_all()
        access.guard(session, workspace)
        return destination
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
