"""Check serving namespace headroom before confirming a model change."""

from decimal import Decimal
from typing import Any

from kubernetes import client  # type: ignore[import-untyped]
from kubernetes.utils.quantity import parse_quantity  # type: ignore[import-untyped]

from app.db.entities import ServingTargetEntity
from app.exceptions import BadGatewayError, ConflictError
from app.services.kubernetes_client import api_client
from app.services.serving.executor import OWNER, REVISION


def demand(spec: dict[str, Any]) -> dict[str, Decimal]:
    result = {"pods": Decimal(1), "count/pods": Decimal(1)}
    for group in ("requests", "limits"):
        for resource in ("cpu", "memory", "nvidia.com/gpu"):
            def value(container: dict[str, Any]) -> Decimal:
                resources = container.get("resources") or {}
                values = resources.get(group) or {}
                fallback = (resources.get("limits") or {}).get(resource, "0")
                return Decimal(parse_quantity(values.get(resource, fallback)))

            running = sum((value(c) for c in spec["containers"]), Decimal(0))
            initial = [value(c) for c in spec.get("initContainers", [])]
            result[f"{group}.{resource}"] = max([running, *initial])
    result["cpu"] = result["requests.cpu"]
    result["memory"] = result["requests.memory"]
    return result


def check(target: ServingTargetEntity, spec: dict[str, Any], pause: bool) -> str:
    needed = demand(spec)
    released: dict[str, Decimal] = {}
    try:
        with api_client() as api:
            core = client.CoreV1Api(api)
            quotas = core.list_namespaced_resource_quota(target.namespace, _request_timeout=5).items
            if quotas and pause:
                selector = f"{OWNER}={target.identity.hex},{REVISION}={target.applied}"
                pods = core.list_namespaced_pod(target.namespace, label_selector=selector, _request_timeout=5)
                if len(pods.items) == 1 and pods.items[0].status.phase == "Running":
                    released = demand(api.sanitize_for_serialization(pods.items[0].spec))
    except Exception as exc:
        raise BadGatewayError("Cannot check available quota. Ask your administrator to check access.") from exc

    for quota in quotas:
        if set(quota.spec.scopes or []) & {"BestEffort", "Terminating"}:
            continue
        if quota.spec.scope_selector:
            continue
        used = quota.status.used if quota.status else None
        for key, limit in (quota.spec.hard or {}).items():
            if key not in needed:
                continue
            if not used or key not in used:
                raise ConflictError("Quota usage is still being calculated. Try again shortly.")
            available = parse_quantity(limit) - max(0, parse_quantity(used[key]) - released.get(key, 0))
            if needed[key] * target.replicas > available:
                resource = key.removeprefix("requests.").removeprefix("limits.")
                label = {"cpu": "CPU", "memory": "memory", "nvidia.com/gpu": "GPU",
                         "count/pods": "pod", "pods": "pod"}[resource]
                raise ConflictError(f"Not enough {label} quota for this change. Free capacity or ask your "
                                    "administrator to increase the quota.")
    if not quotas:
        return "No namespace quota is set. The cluster still needs room for the new replicas."
    return "Capacity is not reserved. Kubernetes checks available resources again at startup."
