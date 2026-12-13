"""Use cases for singleton MLflow installation and status."""

from __future__ import annotations

from datetime import datetime, timedelta
from threading import Lock
from typing import Any

from sqlmodel import Session

from app.core import installation_policy
from app.core.identity import require_user_entity
from app.db.entities import MlflowEntity
from app.exceptions import BadRequestError, ConflictError, NotFoundError
from app.repositories import developments, mlflow, s3_profiles
from app.schemas import (
    InstallMlflowRequest,
    MlflowDeleteResponse,
    MlflowInstallResponse,
    MlflowStatusResponse,
)
from app.services.development import kubernetes as workspace_k8s
from app.services.kubernetes_client import in_cluster_namespace
from app.services.mlflow import config
from app.services.mlflow import kubernetes as k8s
from app.services.registry_settings import apply_registry_settings

_install_lock = Lock()
_DELETE_RETRY_AFTER = timedelta(minutes=5)


def _deletion_stalled(entity: MlflowEntity) -> bool:
    return entity.status == "deleting" and datetime.utcnow() - entity.last_transition_at >= _DELETE_RETRY_AFTER


def get_mlflow_status(session: Session) -> MlflowStatusResponse:
    """Return persisted singleton MLflow installation state."""
    installation_policy.require("development_tools")
    entity = mlflow.get(session)
    if entity is None:
        return MlflowStatusResponse(
            installed=False,
            configured_version=config.server_version(),
            status="not_installed",
            ready=False,
            status_message="",
            base_path=config.base_path(),
        )

    status = (entity.status or "").strip() or "creating"
    if _deletion_stalled(entity):
        status = "delete_failed"
        ready = False
        message = "MLflow removal has not finished. An administrator can retry uninstall."
    elif status in {"upgrading", "deleting", "delete_failed"}:
        ready = False
        message = entity.status_message
    else:
        ready, message = k8s.read_installation_readiness(entity.namespace, entity.deployment_name)
    if status == "ready" and not ready:
        status = "creating"
    return MlflowStatusResponse(
        installed=True,
        configured_version=config.server_version(),
        status=status,
        ready=ready,
        status_message=message or entity.status_message,
        base_path=config.base_path(),
        service_url=k8s.service_url(entity.namespace, entity.service_name),
        installation=_to_dto(entity, session),
    )


def install_mlflow(request: InstallMlflowRequest, session: Session, claims: dict[str, Any]) -> MlflowInstallResponse:
    """Install MLflow resources and return applied Kubernetes resources."""
    installation_policy.require("development_tools")
    if not _install_lock.acquire(blocking=False):
        raise ConflictError("MLflow installation is already in progress")

    try:
        if mlflow.get(session) is not None:
            raise ConflictError("MLflow is already installed")

        require_user_entity(session, claims)
        profile = s3_profiles.get(session, request.s3_profile_id)
        if profile is None:
            raise NotFoundError("S3 profile not found")
        request = apply_registry_settings(request, session)
        storage = k8s.storage_configuration(profile, mlflow.prepare_backend_store(session))
        name = request.installation_name
        namespace = in_cluster_namespace() or "triton-control"
        service_name = f"{name}-service"
        entity = mlflow.save(
            session,
            MlflowEntity(
                s3_profile_id=profile.id,
                artifact_root=storage["MLFLOW_ARTIFACTS_DESTINATION"],
                namespace=namespace,
                deployment_name=name,
                service_name=service_name,
                image=config.server_image(),
                applied_resources=[],
                status="creating",
                status_message="Creating Kubernetes resources and waiting for pod readiness.",
                last_transition_at=datetime.utcnow(),
            ),
        )
        try:
            applied = k8s.apply_installation_resources(
                request,
                namespace=namespace,
                deployment_name=name,
                service_name=service_name,
                storage=storage,
            )
            entity.applied_resources = applied
            entity.status = "ready"
            entity.status_message = "MLflow server is ready."
            entity.last_transition_at = datetime.utcnow()
            entity = mlflow.save(session, entity)
            return _to_dto(entity, session)
        except Exception:
            entity.status = "failed"
            entity.status_message = "MLflow installation failed."
            entity.last_transition_at = datetime.utcnow()
            mlflow.save(session, entity)
            mlflow.delete(session, entity)
            raise
    finally:
        _install_lock.release()


def uninstall_mlflow(session: Session) -> MlflowDeleteResponse:
    """Delete singleton MLflow workload and clear installation record."""
    installation_policy.require("development_tools")
    if not _install_lock.acquire(blocking=False):
        raise ConflictError("An MLflow installation change is already in progress")
    try:
        return _uninstall(session)
    finally:
        _install_lock.release()


def _uninstall(session: Session) -> MlflowDeleteResponse:
    entity = mlflow.get(session, lock=True)
    if entity is None:
        raise BadRequestError("MLflow is not installed")
    if entity.status == "deleting" and not _deletion_stalled(entity):
        raise ConflictError("MLflow removal is already in progress")

    namespace = entity.namespace
    entity.status = "deleting"
    entity.status_message = "Deleting MLflow resources."
    entity.last_transition_at = datetime.utcnow()
    mlflow.save(session, entity)

    try:
        message = k8s.delete_installation_resources(
            namespace=namespace,
            deployment_name=entity.deployment_name,
            service_name=entity.service_name,
        )
    except Exception:
        entity.status = "delete_failed"
        entity.status_message = "MLflow removal failed. Check Kubernetes access and retry uninstall."
        entity.last_transition_at = datetime.utcnow()
        mlflow.save(session, entity)
        raise
    mlflow.delete(session, entity)
    return MlflowDeleteResponse(status="deleted", message=message, namespace=namespace)


def upgrade_mlflow_tracking(session: Session) -> MlflowInstallResponse:
    """Protect an existing MLflow installation and configure existing workspaces."""
    installation_policy.require("development_tools")
    if not _install_lock.acquire(blocking=False):
        raise ConflictError("MLflow installation is already in progress")
    try:
        entity = mlflow.get(session)
        if entity is None:
            raise BadRequestError("MLflow is not installed")
        entity.status = "upgrading"
        entity.status_message = "Automatically configuring the MLflow tracking gateway."
        mlflow.save(session, entity)
        entity.applied_resources = k8s.upgrade_installation_resources(
            entity.namespace, entity.deployment_name, entity.service_name,
        )
        for workspace in developments.list_all(session):
            workspace_k8s.enable_mlflow_tracking(
                workspace.namespace, workspace.statefulset_name, workspace.secret_name,
            )
        entity.status = "ready"
        entity.image = config.server_image()
        entity.status_message = "MLflow tracking gateway is ready."
        entity.last_transition_at = datetime.utcnow()
        entity = mlflow.save(session, entity)
        return _to_dto(entity, session)
    finally:
        _install_lock.release()


def get_proxy_server_url(session: Session) -> str:
    """Return internal MLflow server URL for proxying."""
    installation_policy.require("development_tools")
    entity = mlflow.get(session)
    if entity is None:
        raise BadRequestError("MLflow is not installed")
    if (entity.status or "").strip() == "failed":
        raise BadRequestError("MLflow installation is in failed state")
    return k8s.service_url(entity.namespace, entity.service_name)


def _to_dto(entity: MlflowEntity, session: Session) -> MlflowInstallResponse:
    profile = s3_profiles.get(session, entity.s3_profile_id) if entity.s3_profile_id is not None else None
    return MlflowInstallResponse(
        namespace=entity.namespace,
        deployment_name=entity.deployment_name,
        service_name=entity.service_name,
        image=entity.image,
        applied_resources=list(entity.applied_resources or []),
        s3_profile_id=entity.s3_profile_id,
        s3_profile_name=profile.name if profile else "",
        artifact_root=entity.artifact_root,
    )
