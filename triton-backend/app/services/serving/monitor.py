"""Read only admitted serving revisions using the worker-recorded deployment UID."""

from typing import Any, NamedTuple

from kubernetes.client.rest import ApiException  # type: ignore[import-untyped]
from sqlmodel import Session

from app.db.entities import ServingTargetEntity
from app.exceptions import AppError, BadGatewayError, ConflictError, NotFoundError
from app.repositories import community_serving as store
from app.schemas.instance import InstanceResourceUsage
from app.schemas.pods import PodLogs, ServingPods
from app.services import import_bindings, production_rollout
from app.services.deployment import kubernetes, pod_provider, pods
from app.services.import_bindings import Claims, actor
from app.services.kubernetes_client import api_client
from app.services.serving import admission, instance_grants
from app.services.serving.executor import OWNER, REVISION


class Workload(NamedTuple):
    namespace: str
    deployment: str
    uid: str
    selector: str
    ready: bool


def workload(db: Session, claims: Claims, name: str, revision: int) -> Workload:
    uid, role = actor(db, claims)
    if revision == 0:
        if name not in (admission.review_targets() or set()) or (
            role != "admin" and name not in import_bindings.granted_targets(db, uid)
            and not instance_grants.readable(db, uid, role, name, instance_grants.governed_id(name))
        ):
            raise NotFoundError("Governed deployment unavailable")
        config = production_rollout.endpoint(name)
        try:
            with api_client() as api:
                obj = pod_provider.PodProvider(api).deployment(config.namespace, config.deployment)
        except Exception as exc:
            raise BadGatewayError("Cannot read the governed deployment. Check namespace permissions.") from exc
        meta = obj["metadata"]
        annotations = meta.get("annotations") or {}
        if annotations.get(production_rollout.TARGET) != name or not annotations.get(production_rollout.CURRENT):
            raise ConflictError("Deployment enrollment changed. Refresh the catalog.")
        labels = obj["spec"]["selector"].get("matchLabels", {})
        selector = ",".join(f"{key}={value}" for key, value in labels.items())
        return Workload(config.namespace, config.deployment, meta["uid"], selector,
                        bool((obj.get("status") or {}).get("readyReplicas")))
    target = db.get(ServingTargetEntity, name)
    if (
        not target or not admission.owned(target) or not admission.can_monitor(db, target, uid, role)
        or revision not in (target.applied, target.revision)
    ):
        raise NotFoundError("Serving revision unavailable")
    change = store.operation(db, name, revision)
    return Workload(target.namespace, f"{admission.service_name(target)}-{revision}",
                    (change.workload_uid if change else None) or "",
                    f"{OWNER}={target.identity.hex},{REVISION}={revision}",
                    target.applied == revision and target.ready > 0)


def snapshot(db: Session, claims: Claims, name: str, revision: int) -> ServingPods:
    ref = workload(db, claims, name, revision)
    ready = ref.ready
    result = ServingPods(managed=True, endpoint_live=ready, endpoint_ready=ready)
    result.message = "No deployment is available for this revision. Removed pods and their logs are unavailable."
    if not ref.uid:
        return result
    try:
        with api_client() as api:
            state, owned, limits = pod_provider.PodProvider(api).workload_snapshot(ref.namespace, ref.deployment)
            if state.uid != ref.uid:
                raise ConflictError("The serving deployment was replaced.")
            usage = kubernetes.read_workload_usage(
                api, ref.namespace, ref.deployment, limits,
                selector=ref.selector,
            )
            if revision:
                state.revision = str(revision)
            kubernetes.add_workload_capacity(usage, limits, state.desired)
            result.resource_usage = InstanceResourceUsage(**usage)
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
    ref = workload(db, claims, name, revision)
    if not ref.uid:
        raise NotFoundError("No deployment available for logs")
    return pods.workload_logs(claims, name, ref.namespace, ref.deployment, expected_uid=ref.uid, **options)
