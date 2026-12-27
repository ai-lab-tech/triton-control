"""User-facing messages derived from current Kubernetes scheduling or admission evidence."""

import json
import re
from datetime import datetime, timezone
from typing import Any

from kubernetes.client.rest import ApiException  # type: ignore[import-untyped]
from kubernetes.utils.quantity import parse_quantity  # type: ignore[import-untyped]
from urllib3.exceptions import HTTPError

from app.exceptions import BadRequestError

GPU = "nvidia.com/gpu"
SHORTAGE = re.compile(
    r"\b(?:insufficient|not enough)\s+(?:nvidia\.com/gpu(?![\w/-]|\.[\w-])|gpu (?:capacity|resources)\b|gpus\b)", re.I,
)
QUOTA_WAIT = "Waiting for GPU quota. Kubernetes could not create the pod because the GPU quota was exceeded."
REJECTED = "Your job could not start because there is insufficient GPU capacity. Try again later."


class CapacityRejected(BadRequestError):
    def __init__(self) -> None:
        super().__init__(REJECTED)


def capacity_rejection(error: Any) -> bool:
    """Only inspect the Status message from a definitive workload creation denial."""
    if error.status not in {400, 403, 422, 429}:
        return False
    try:
        body = json.loads(error.body or "{}")
    except (ValueError, TypeError):
        return False
    message = body.get("message") if isinstance(body, dict) else None
    if not isinstance(message, str):
        return False
    return bool(SHORTAGE.search(message)) or quota_exceeded(message)


def quota_exceeded(message: str) -> bool:
    # Kubernetes lists the exhausted resources after "limited:", independently of the request.
    limits = message.partition("limited:")[2]
    return "exceeded quota:" in message and any(
        field.strip().startswith((f"requests.{GPU}=", f"limits.{GPU}=", f"{GPU}=")) for field in limits.split(",")
    )


def quota_event(core: Any, namespace: str, uid: str) -> bool:
    """Jobs and StatefulSets report pod admission failures on the controller UID."""
    try:
        events = core.list_namespaced_event(
            namespace, field_selector=f"involvedObject.uid={uid}", _request_timeout=5,
        ).items
    except (ApiException, HTTPError, TimeoutError):
        return False

    def observed(event: Any) -> datetime:
        return (getattr(event.series, "last_observed_time", None) or event.last_timestamp
                or event.event_time or event.metadata.creation_timestamp or datetime.min.replace(tzinfo=timezone.utc))

    latest = max((e for e in events if e.reason in {"FailedCreate", "SuccessfulCreate"}),
                 key=observed, default=None)
    return latest is not None and latest.reason == "FailedCreate" and quota_exceeded(latest.message or "")


def is_gpu_resource(name: str) -> bool:
    return name in {GPU, "nvidia.com/gpu.shared"} or name.startswith("nvidia.com/mig-")


def requested_gpus(spec: dict[str, Any]) -> int:
    def count(container: dict[str, Any]) -> int:
        resources = container.get("resources") or {}
        resource_requests = resources.get("requests") or {}
        limits = resources.get("limits") or {}
        return int(parse_quantity(resource_requests.get(GPU, limits.get(GPU, 0))))

    # Restartable init containers keep their requests while subsequent containers run.
    sidecars = peak = 0
    for init in spec.get("initContainers", []):
        quantity = count(init)
        peak = max(peak, sidecars + quantity)
        if init.get("restartPolicy") == "Always":
            sidecars += quantity
    return max(peak, sidecars + sum(count(c) for c in spec.get("containers", [])))


def waiting_message(pod: dict[str, Any]) -> str:
    status = pod.get("status", {})
    if status.get("phase") != "Pending" or pod.get("metadata", {}).get("deletionTimestamp"):
        return ""
    if not any(c.get("type") == "PodScheduled" and c.get("status") == "False"
               and c.get("reason") == "Unschedulable" and SHORTAGE.search(c.get("message") or "")
               for c in status.get("conditions", [])):
        return ""
    count = requested_gpus(pod.get("spec", {}))
    if not count:
        return ""
    if count == 1:
        return "Waiting for a GPU. Your job needs 1 GPU and will start automatically when one becomes available."
    return f"Waiting for GPUs. Your job needs {count} GPUs and will start automatically when they become available."
