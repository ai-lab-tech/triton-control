"""Serialize development model commands and keep scaling behind a verified startup rollout."""

import math
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from ipaddress import ip_address
from typing import Any, Literal

from kubernetes.client.rest import ApiException  # type: ignore[import-untyped]
from kubernetes.config import ConfigException  # type: ignore[import-untyped]
from kubernetes.utils.quantity import parse_quantity  # type: ignore[import-untyped]
from sqlmodel import Session
from urllib3.exceptions import HTTPError

from app.core import installation_policy
from app.core.access_control import require_member_or_admin
from app.db.entities import TritonInstanceEntity
from app.exceptions import BadGatewayError, BadRequestError, ConflictError, ForbiddenError
from app.repositories import deployment_intents, instances, operations
from app.schemas.capacity import DEVELOPMENT_MAX_COPIES
from app.schemas.lineage import DIGEST_PATTERN
from app.schemas.model_state import ModelState
from app.schemas.pods import DeploymentState, PodState
from app.services.access import get_instance_or_404
from app.services.deployment import replica_startup
from app.services.deployment.model_state_provider import ROLLBACK_KEY, SCALE_TARGET, ModelStateProvider
from app.services.gpu_capacity import is_gpu_resource
from app.services.kubernetes_client import api_client


def managed(instance: TritonInstanceEntity) -> bool:
    return instance.is_self_deployed and instance.deployment_runtime == "kubernetes"


def converged(deployment: DeploymentState, pods: list[PodState], release: str | None) -> bool:
    count = deployment.desired
    return (
        not deployment.stale
        and deployment.updated == deployment.ready == deployment.available == len(pods) == count
        and count > 0
        and all(
            pod.ready and not pod.terminating and pod.current_revision and pod.release == release
            for pod in pods
        )
    )


def gpu_request(
    resources: dict[str, Any],
) -> tuple[float | None, Literal["GPUs", "GPU shares", "GPU partitions"] | None]:
    names = [name for name in resources if is_gpu_resource(name)]
    if not names:
        return 0, "GPUs"
    if len(names) != 1:
        return None, None  # Different partition sizes cannot be added as whole cards.
    name = names[0]
    try:
        count = float(parse_quantity(resources[name]))
    except (ValueError, TypeError, ArithmeticError):
        return None, None
    if not math.isfinite(count) or count < 0:
        return None, None
    if name.endswith(".shared"):
        return count, "GPU shares"
    return count, "GPU partitions" if name.startswith("nvidia.com/mig-") else "GPUs"


def observe(
    session: Session, instance: TritonInstanceEntity, provider: ModelStateProvider, *, persist: bool = True,
) -> tuple[dict[str, Any], ModelState, list[PodState]]:
    namespace, name = instance.deployment_namespace, instance.deployment_name
    if not namespace or not name or instance.id is None:
        raise ConflictError("Deployment identity is unavailable")
    intent = deployment_intents.for_instance(session, instance.id)
    creating = False
    if intent:
        operation = operations.get(session, intent.operation_id, lock=persist)
        creating = operation.state in {"pending", "running"} and not operation.cancel_requested
        if (intent.delete_requested or (operation.state != "succeeded" and not creating)
                or (creating and not intent.resource_uids.get(f"Deployment/{name}"))):
            raise ConflictError("Deployment creation or removal is in progress")
    raw = provider.deployment(namespace, name)
    deployment, owned_pods = provider.snapshot(namespace, name, initial=raw)
    pods = [pod for pod in owned_pods if pod.terminating or pod.phase not in {"Failed", "Succeeded"}]
    meta = raw["metadata"]
    if meta["name"] != name or meta["namespace"] != namespace:
        raise ConflictError("Deployment does not match the selected instance")
    previous = instance.model_state or {}
    expected_uid = intent.resource_uids.get(f"Deployment/{name}") if intent else previous.get("deployment_uid")
    if (intent and not expected_uid) or (expected_uid and expected_uid != meta["uid"]) or meta["uid"] != deployment.uid:
        raise ConflictError("Managed Deployment UID changed")
    if meta["generation"] != deployment.generation:
        raise ConflictError("Deployment changed during observation; refresh its state")
    template = raw["spec"]["template"]
    annotations = template["metadata"].get("annotations") or {}
    release = deployment.release
    release_digest = release if release and re.fullmatch(DIGEST_PATTERN, release) else None
    backup = annotations.get(ROLLBACK_KEY)
    production = installation_policy.mode() == "production" or (
        "triton-control/production-target" in (meta.get("annotations") or {})
    )
    owner: Literal["manual", "source", "autoscaler"] = "source" if production else "manual"
    if not production and provider.has_autoscaler(namespace, name):
        owner = "autoscaler"
    stable = not creating and converged(deployment, pods, release)
    single = owner == "manual" and stable and deployment.desired == 1
    declared = production or release is not None or backup is not None
    failed = any(
        condition.type == "Progressing" and condition.status == "False"
        and condition.reason == "ProgressDeadlineExceeded" for condition in deployment.conditions
    )
    pending = (meta.get("annotations") or {}).get(SCALE_TARGET)
    if pending is not None and (
        not re.fullmatch(r"[1-9][0-9]{0,2}", pending) or not 2 <= int(pending) <= DEVELOPMENT_MAX_COPIES
    ):
        raise ConflictError("Invalid pending replica target")
    container = triton_container(template)
    _, arguments = replica_startup.launch_arguments(container)
    interactive = single and not declared and "--model-control-mode=explicit" in arguments
    resources = container.get("resources") or {}
    requested = {**(resources.get("limits") or {}), **(resources.get("requests") or {})}
    gpu_count, gpu_unit = gpu_request(requested)
    # Deployments created with multiple copies share startup arguments. Once a single
    # explicit pod can be edited, capture its live selection before scaling again.
    shared_startup = (
        owner == "manual" and stable and not declared and (
            "--model-control-mode=poll" in arguments
            or (deployment.desired > 1 and "--model-control-mode=explicit" in arguments
                and (meta.get("annotations") or {}).get("triton-control/startup-copies") == "true")
        )
    )
    state = ModelState(
        cpu_request=requested.get("cpu"), memory_request=requested.get("memory"),
        gpu_request=gpu_count, gpu_unit=gpu_unit,
        generation=deployment.generation,
        pending_replicas=int(pending) if pending else None,
        creating=creating, capacity_owner=owner, mode="declared" if declared else "interactive",
        replicas=deployment.desired, release_digest=release_digest,
        rollout_complete=stable,
        interactive_allowed=interactive,
        can_declare=single and not declared,
        can_restore=(
            not creating and bool(backup) and owner == "manual" and deployment.desired == 1
            and (pending is not None or single or (failed and not deployment.stale and len(pods) <= 1))
        ),
        can_scale_above_one=pending is None and (
            (owner == "manual" and stable and bool(release_digest and backup) and startup_selected(arguments))
            or shared_startup
            or (interactive and bool(instance.s3_enabled and instance.s3_bucket))
        ),
    )
    # Kubernetes is authoritative. Re-observe on every request so a crash or a
    # timed-out patch cannot leave the persisted mode at an unsafe older value.
    persisted = {
        "deployment_uid": meta["uid"], "capacity_owner": owner, "mode": state.mode, "replicas": state.replicas,
    }
    if persist and persisted != previous:
        instance.model_state = persisted
        session.add(instance)
    return raw, state, pods


def triton_container(template: dict[str, Any]) -> dict[str, Any]:
    containers = template.get("spec", {}).get("containers", [])
    return next((c for c in containers if c["name"] == "triton"), {})


def triton_arguments(template: dict[str, Any]) -> list[str]:
    _, arguments = replica_startup.launch_arguments(triton_container(template))
    return arguments


def startup_selected(arguments: list[str]) -> bool:
    # Prepared repositories contain exactly the declared versions. Explicit
    # deployments must name the models captured from the ready pod.
    if "--model-control-mode=none" in arguments:
        return "--model-repository=/models" in arguments
    models = [arg.removeprefix("--load-model=") for arg in arguments if arg.startswith("--load-model=")]
    return "--model-control-mode=explicit" in arguments and bool(models) and all(m and m != "*" for m in models)


@contextmanager
def locked(session: Session, instance_id: int) -> Iterator[None]:
    try:
        instances.lock_model_state(session, instance_id)
        yield
        session.commit()
    except BaseException:
        session.rollback()
        raise


def interactive_endpoint(session: Session, instance: TritonInstanceEntity) -> str:
    try:
        session.refresh(instance)
        with api_client() as api:
            provider = ModelStateProvider(api)
            raw, state, pods = observe(session, instance, provider)
            if not state.interactive_allowed:
                raise ConflictError("Interactive control requires one stable pod running Triton in explicit mode")
            return pod_endpoint(provider, raw, pods[0])
    except (ApiException, ConfigException, HTTPError) as error:
        raise BadGatewayError("Could not verify the managed deployment before model control") from error


def pod_endpoint(provider: ModelStateProvider, raw: dict[str, Any], expected: PodState) -> str:
    deployment = raw["metadata"]
    pod = provider.verify(
        deployment["namespace"], deployment["name"], deployment["uid"], expected,
        generation=deployment["generation"],
    )
    if pod["metadata"].get("deletionTimestamp") or not any(
        condition.get("type") == "Ready" and condition.get("status") == "True"
        for condition in pod.get("status", {}).get("conditions", [])
    ):
        raise ConflictError("The interactive pod is no longer ready")
    try:
        address = ip_address(pod.get("status", {}).get("podIP", ""))
    except ValueError as error:
        raise ConflictError("The interactive pod has no network address") from error
    host = f"[{address}]" if address.version == 6 else str(address)
    return f"http://{host}:8000"


def reconcile_scale(session: Session, instance: TritonInstanceEntity) -> None:
    if instance.id is None or not managed(instance) or not installation_policy.allowed("direct_deployment"):
        return
    namespace, name = instance.deployment_namespace, instance.deployment_name
    if not namespace or not name:
        return
    with api_client() as api:
        provider = ModelStateProvider(api)
        meta = provider.deployment(namespace, name)["metadata"]
        if SCALE_TARGET not in (meta.get("annotations") or {}):
            return
        with locked(session, instance.id):
            raw, state, _ = observe(session, instance, provider)
            if not state.pending_replicas or state.capacity_owner != "manual" or not state.release_digest:
                return
            # A previous scale may have succeeded before annotation cleanup.
            if state.replicas == state.pending_replicas:
                provider.clear_pending(raw)
            elif (state.rollout_complete and state.replicas == 1 and state.can_restore
                  and startup_selected(triton_arguments(raw["spec"]["template"]))):
                provider.scale(raw, state.pending_replicas)
                # The scale write changed resourceVersion. Only clear our own request.
                fresh = provider.deployment(namespace, name)
                meta = fresh["metadata"]
                if (meta["uid"] == raw["metadata"]["uid"]
                        and fresh["spec"]["replicas"] == state.pending_replicas
                        and (meta.get("annotations") or {}).get(SCALE_TARGET) == str(state.pending_replicas)):
                    provider.clear_pending(fresh)


def get_state(session: Session, claims: dict[str, Any], instance_id: int) -> ModelState:
    return change(session, claims, instance_id, action="read")


def change(
    session: Session, claims: dict[str, Any], instance_id: int, *,
    action: Literal["read", "declare", "restore", "scale", "restart"], release_digest: str = "", replicas: int = 1,
    expected_generation: int | None = None,
) -> ModelState:
    if action != "read":
        installation_policy.require("direct_deployment")
        require_member_or_admin(claims)
    try:
        instance = get_instance_or_404(session, instance_id, claims)
        if not managed(instance):
            raise BadRequestError("Model state and replica controls require a managed Kubernetes deployment")
        # Only the first observation needs to pin the deployment UID. Polling an
        # initialized instance must not compete with user commands for the lock.
        if action == "read" and (instance.model_state or {}).get("deployment_uid"):
            with api_client() as api:
                _, state, _ = observe(session, instance, ModelStateProvider(api), persist=False)
                return state
        with locked(session, instance_id):
            session.refresh(instance)
            with api_client() as api:
                provider = ModelStateProvider(api)
                raw, state, pods = observe(session, instance, provider)
                if action == "read":
                    return state
                if state.capacity_owner != "manual":
                    raise ConflictError("Replica capacity is owned by another controller")
                if action == "declare" and state.release_digest == release_digest:
                    return state  # Safe replay after a successful or ambiguous patch.
                if action == "declare":
                    if not state.can_declare:
                        raise ConflictError("Declaring startup state requires one stable interactive pod")
                    provider.declare(raw, release_digest)
                elif action == "restore":
                    if state.mode == "interactive":
                        return state
                    if not state.can_restore:
                        raise ConflictError(
                            "Wait for one stable declared pod or a failed single-replica rollout before restoring"
                        )
                    provider.restore(raw, raw["spec"]["template"]["metadata"]["annotations"][ROLLBACK_KEY])
                elif action == "restart":
                    if not state.rollout_complete or state.pending_replicas:
                        raise ConflictError("Wait for the current rollout to finish before restarting")
                    annotations = dict(raw["spec"]["template"]["metadata"].get("annotations") or {})
                    annotations["kubectl.kubernetes.io/restartedAt"] = datetime.now(timezone.utc).isoformat()
                    provider.patch(raw, "/spec/template/metadata/annotations", annotations)
                elif action == "scale":
                    if state.generation != expected_generation:
                        raise ConflictError("Deployment changed. Refresh and review the current replica count.")
                    if state.pending_replicas:
                        if replicas == state.pending_replicas:
                            return state
                        raise ConflictError("A rolling scale is already pending")
                    if replicas == state.replicas:
                        return state
                    if replicas > state.replicas and not state.can_scale_above_one:
                        raise ConflictError("Verify an explicitly prepared startup rollout before scaling above one")
                    if state.creating:
                        provider.reduce_creation(raw, replicas)
                    elif replicas > 1 and state.interactive_allowed:
                        endpoint = pod_endpoint(provider, raw, pods[0])
                        models = replica_startup.ready_models(endpoint)
                        current, fresh, active = observe(session, instance, provider)
                        if (not fresh.interactive_allowed or active[0].uid != pods[0].uid
                                or active[0].restarts != pods[0].restarts
                                or current["metadata"]["generation"] != raw["metadata"]["generation"]
                                or replica_startup.ready_models(pod_endpoint(provider, current, active[0])) != models):
                            raise ConflictError("The serving pod or its loaded models changed during capture")
                        provider.scale_serving(current, models, replicas)
                    else:
                        provider.scale(raw, replicas)
                _, accepted, _ = observe(session, instance, provider)
                return accepted
    except ApiException as error:
        if error.status == 403:
            raise ForbiddenError(
                "Kubernetes denied deployment access. Check the Triton Control service account permissions."
            ) from error
        if error.status in (409, 422):
            raise ConflictError("Kubernetes rejected the update; refresh the workload state") from error
        if error.status == 404:
            raise ConflictError("Managed Kubernetes deployment is unavailable") from error
        raise BadGatewayError("Could not read or update the managed Kubernetes deployment") from error
    except (ConfigException, HTTPError) as error:
        raise BadGatewayError("Could not connect to the managed Kubernetes deployment") from error
