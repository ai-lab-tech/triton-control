"""Read only admitted serving revisions using the worker-recorded deployment UID."""

from typing import Any

from kubernetes.client.rest import ApiException  # type: ignore[import-untyped]
from sqlmodel import Session

from app.db.entities import ServingTargetEntity
from app.exceptions import AppError, BadGatewayError, ConflictError, NotFoundError
from app.repositories import community_serving as store
from app.schemas.pods import PodLogs, ServingPods
from app.services.deployment import kubernetes, pod_provider, pods
from app.services.import_bindings import Claims, actor
from app.services.kubernetes_client import api_client
from app.services.serving import admission
from app.services.serving.executor import OWNER, REVISION


def workload(db: Session, claims: Claims, name: str, revision: int) -> tuple[ServingTargetEntity, str, str]:
    uid, role = actor(db, claims)
    target = db.get(ServingTargetEntity, name)
    if (
        not target or not admission.owned(target) or not admission.permitted(db, target, uid, role)
        or revision not in (target.applied, target.revision)
    ):
        raise NotFoundError("Serving revision unavailable")
    change = store.operation(db, name, revision)
    return target, f"{admission.service_name(target)}-{revision}", (change.workload_uid if change else None) or ""


def snapshot(db: Session, claims: Claims, name: str, revision: int) -> ServingPods:
    target, deployment, expected = workload(db, claims, name, revision)
    ready = target.applied == revision and target.ready > 0
    result = ServingPods(managed=True, endpoint_live=ready, endpoint_ready=ready)
    result.message = "No deployment is available for this revision. Removed pods and their logs are unavailable."
    if not expected:
        return result
    try:
        with api_client() as api:
            state, owned, limits = pod_provider.PodProvider(api).workload_snapshot(target.namespace, deployment)
            if state.uid != expected:
                raise ConflictError("The serving deployment was replaced.")
            usage = kubernetes.read_workload_usage(
                api, target.namespace, deployment, limits,
                selector=f"{OWNER}={target.identity.hex},{REVISION}={revision}",
            )
            state.revision = str(revision)
            result.deployment = state
            result.pods = owned
            result.message = None
            result.cpu_millicores = usage.get("cpu_millicores")
            result.memory_bytes = usage.get("memory_bytes")
            result.workload_error = usage.get("workload_error")
            return result
    except AppError:
        raise
    except ApiException as exc:
        if exc.status == 404:
            return result
        raise BadGatewayError("Cannot read serving pods. Check namespace permissions.") from exc
    except Exception as exc:
        raise BadGatewayError("Cannot read serving pods.") from exc


def logs(db: Session, claims: Claims, name: str, revision: int, **options: Any) -> PodLogs:
    target, deployment, expected = workload(db, claims, name, revision)
    if not expected:
        raise NotFoundError("No deployment available for logs")
    return pods.workload_logs(claims, name, target.namespace, deployment, expected_uid=expected, **options)
