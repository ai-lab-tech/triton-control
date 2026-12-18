from datetime import datetime, timezone

from app.db.entities import TritonInstanceEntity
from app.services.triton.client import TritonService
from app.services.triton.resource_usage import apply_triton_sample, apply_workload_sample


def collect(instance, timestamp, success, failure, extra=""):
    sample = TritonService._parse_prometheus_metrics(
        f'nv_inference_request_success{{model="iris"}} {success}\n'
        f'nv_inference_request_failure{{model="iris",reason="OTHER"}} {failure}\n'
        f'nv_inference_request_failure{{model="iris",reason="BACKEND"}} 1\n' + extra
    )
    sample["checked_at"] = datetime.fromtimestamp(timestamp, timezone.utc)
    apply_triton_sample(instance, sample)


def test_rates_quantiles_idle_and_reset():
    instance = TritonInstanceEntity(name="iris", url="http://iris")
    collect(instance, 100, 8, 0)
    apply_workload_sample(instance, {"cpu_millicores": 2})
    collect(instance, 120, 26, 2, 'nv_inference_request_summary_us{model="iris",quantile="0.95"} 8000')
    assert instance.resource_usage["history"] == [
        {"timestamp": 120, "requests_per_second": 1, "error_percent": 10, "p95_ms": 8},
    ]
    collect(instance, 140, 26, 2)
    assert instance.resource_usage["history"][-1] == {
        "timestamp": 140, "requests_per_second": 0, "error_percent": None, "p95_ms": None,
    }
    collect(instance, 160, 1, 0)
    assert len(instance.resource_usage["history"]) == 2
    apply_workload_sample(instance, {"running_triton_containers": 2})
    collect(instance, 180, 90, 0)
    assert "baseline" not in instance.resource_usage


def test_history_is_limited_and_model_quantiles_are_not_combined():
    instance = TritonInstanceEntity(name="iris", url="http://iris")
    extra = ('nv_inference_request_summary_us{model="iris",quantile="0.95"} 8000\n'
             'nv_inference_request_summary_us{model="other",quantile="0.95"} 4000')
    for i in range(260):
        collect(instance, i * 20, i, 0, extra)
    points = instance.resource_usage["history"]
    assert points[-1]["timestamp"] - points[0]["timestamp"] == 3600
    assert points[-1]["p95_ms"] is None
