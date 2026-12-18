"""Merge independently sampled Kubernetes and Triton telemetry."""

from datetime import datetime
from math import isfinite
from typing import Any

from app.db.entities import TritonInstanceEntity

GPU_FIELDS = frozenset({
    "gpu_device_ids", "gpu_percent", "gpu_memory_used_bytes", "gpu_memory_total_bytes", "gpu_error",
})


def _record_inference(usage: dict[str, Any], sample: dict[str, Any]) -> None:
    """Keep up to one hour of server samples without issuing extra scrapes."""
    counters = sample.get("counters")
    checked = sample.get("checked_at")
    # A load-balanced scrape may switch servers between samples.
    if not counters or not isinstance(checked, datetime) or (usage.get("running_triton_containers") or 0) > 1:
        usage.pop("baseline", None)
        return
    now = int(checked.timestamp())
    previous = usage.get("baseline")
    if previous and 0 <= now - previous["timestamp"] < 15:
        return
    usage["baseline"] = {**counters, "timestamp": now}
    if not previous or previous["series"] != counters["series"]:
        return
    seconds = now - previous["timestamp"]
    success = counters["success"] - previous["success"]
    failed = counters["failure"] - previous["failure"]
    total = success + failed
    if not 0 < seconds <= 120 or min(success, failed) < 0 or not isfinite(total):
        return
    history = [point for point in usage.get("history", []) if now - 3600 <= point["timestamp"] < now]
    history.append({
        "timestamp": now, "requests_per_second": total / seconds,
        "error_percent": failed / total * 100 if total else None,
        "p95_ms": counters["p95_ms"],
    })
    usage["history"] = history[-241:]


def apply_triton_sample(instance: TritonInstanceEntity, sample: dict[str, Any]) -> None:
    usage = dict(instance.resource_usage or {})
    for field in GPU_FIELDS:
        usage.pop(field, None)
    usage.update(sample.get("resource_usage") or {})
    _record_inference(usage, sample)
    instance.resource_usage = usage
    instance.metrics_cpu = sample["cpu"]
    instance.metrics_ram = sample["ram"]
    instance.metrics_gpu = sample["gpu"]
    instance.metrics_last_checked_at = sample["checked_at"]
    instance.metrics_error = sample["error"]


def apply_workload_sample(instance: TritonInstanceEntity, workload: dict[str, Any]) -> None:
    keep = GPU_FIELDS | {"baseline", "history"}
    telemetry = {key: value for key, value in (instance.resource_usage or {}).items() if key in keep}
    instance.resource_usage = {**workload, **telemetry}
