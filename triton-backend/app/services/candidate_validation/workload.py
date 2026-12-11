"""Render one bounded, pod-local candidate and evaluator from approved inputs."""

import hashlib
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.canonical import canonical_bytes
from app.schemas.materialization import MaterializationPlan, MaterializerPolicy, StorageBinding
from app.schemas.serving_metadata import Name
from app.schemas.validation import Criterion, EvaluatorIdentity, ValidationManifest
from app.services.candidates.artifacts import CaptureLimits
from app.services.materialization.kubernetes import serving_manifests
from app.services.perf_analyzer.commands import inference_command
from app.services.perf_analyzer.jobs_kubernetes import default_image
from app.services.validation import document_digest

PERF_RUNNER = Path(__file__).with_name("perf_runner.py")
SDK_TAG = "nvcr.io/nvidia/tritonserver:26.06-py3-sdk"
SDK_PIN = "nvcr.io/nvidia/tritonserver@sha256:425cdeb34b99ade253a0c85c7200dc46bc9fa1517910d50e32245fc03b033883"


REVIEW_CRITERIA = (Criterion(metric="human-review", category="correctness", unit="decision",
                            operator="eq", threshold="1"),)


def perf_evaluator() -> EvaluatorIdentity:
    image = default_image()
    return EvaluatorIdentity.model_validate(
        {
            "name": "perf-analyzer",
            "version": "1",
            "image": SDK_PIN if image == SDK_TAG else image,
            "code": {
                "uri": "builtin/perf_runner.py",
                "digest": "sha256:" + hashlib.sha256(PERF_RUNNER.read_bytes()).hexdigest(),
            },
        }
    )


class Inputs(BaseModel):
    """Operator-controlled, task-specific source bindings; never accepted in the operation payload."""

    model_config = ConfigDict(extra="forbid")
    selected_objects: bool = False
    handoff_input_bytes: int = Field(default=0, ge=0, le=8192 * 1024**3)
    evaluation_keys: dict[Literal["dataset", "expected"], str] | None = None
    evaluator: EvaluatorIdentity = Field(default_factory=perf_evaluator)
    claim: Name | None = None
    plan: MaterializationPlan
    policy: MaterializerPolicy
    storage: StorageBinding


# Runs only in the qualified helper image. Copy verified bytes to a private
# volume so later writes to the source PVC cannot change evaluator inputs.
STAGE = """
import hashlib, json, sys, os
from contextlib import closing
from pathlib import Path
total = 0
for argument in sys.argv[1:]:
    name, expected = argument.split("=", 1)
    checksum = hashlib.sha256()
    dest = Path("/verified") / name
    keys = json.loads(os.environ.get("HANDOFF_KEYS", "{}"))
    if name in keys:
        import boto3
        from botocore.config import Config
        storage = boto3.client("s3", endpoint_url=os.environ.get("HANDOFF_ENDPOINT"),
                               config=Config(connect_timeout=5, read_timeout=30, retries={"max_attempts": 2},
                                             s3={"addressing_style": "path"}),
                               verify=os.environ.get("HANDOFF_CA") or True)
        src = storage.get_object(Bucket=os.environ["HANDOFF_BUCKET"], Key=keys[name])["Body"]
    else:
        src = open("/source/" + name, "rb")
    with closing(src), dest.open("wb") as out:
        while chunk := src.read(1024 * 1024):
            total += len(chunk)
            if total > int(os.environ["VERIFIED_BYTES"]):
                sys.exit("validation input budget exceeded")
            checksum.update(chunk)
            out.write(chunk)
    if checksum.hexdigest() != expected:
        sys.exit("validation input digest mismatch")
startup = json.loads(Path("/plan/manifest.json").read_bytes())["startup"]
expected = {key: startup[key] for key in ("models", "resourcesPerReplica")}
if not Path("/verified/startup").exists():
    encoded = json.dumps(expected, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    if "sha256:" + hashlib.sha256(encoded).hexdigest() != startup["configuration"]["digest"]:
        sys.exit("startup configuration digest mismatch")
    Path("/verified/startup").write_bytes(encoded)
if json.loads(Path("/verified/startup").read_bytes()) != expected:
    sys.exit("startup configuration mismatch")
"""


# This launcher is part of the owned Job; only the evaluator container imports project code.
RUN = """
import runpy
from pathlib import Path
from app.schemas.validation import ValidationManifest
manifest = ValidationManifest.model_validate_json(Path("/plan/manifest.json").read_bytes())
report = runpy.run_path("/verified/evaluator.py")["evaluate"](manifest)
print(report.model_dump_json(by_alias=True))
"""


def render(
    manifest: ValidationManifest, inputs: Inputs, name: str, namespace: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    identity = document_digest(manifest)
    if manifest.evaluator != inputs.evaluator:
        raise ValueError("Evaluator differs from trusted task binding")
    config, pod = serving_manifests(
        inputs.plan,
        inputs.policy,
        inputs.storage,
        name=name,
        namespace=namespace,
        limits=CaptureLimits(),
        identity_digest=identity,
        subject="validation-manifest",
        image=manifest.image,
        repository=manifest.repository,
        models=manifest.startup.models,
        resources=manifest.startup.resources_per_replica,
    )
    config["data"]["manifest.json"] = canonical_bytes(manifest.model_dump(mode="json", by_alias=True)).decode()
    spec = pod["spec"]
    if inputs.selected_objects:
        spec["initContainers"][0]["args"].append("--selected-objects")
    server, readiness = spec["containers"]
    # Native Job sidecars start in order. Gate the evaluator on the same exact
    # receipt/model-version probe used for production readiness.
    server["restartPolicy"] = readiness["restartPolicy"] = "Always"
    readiness["startupProbe"] = {**readiness["readinessProbe"], "failureThreshold": 360}
    builtin = manifest.evaluator.code.uri == "builtin/perf_runner.py"
    artifacts = {
        "dataset": manifest.dataset,
        "expected": manifest.expected_outputs,
    }
    if manifest.expected_outputs.uri == "builtin/engineer-review":
        if manifest.criteria != REVIEW_CRITERIA:
            raise ValueError("Engineer review requires a single human-review criterion")
        if builtin:
            del artifacts["expected"]
    if builtin:
        if manifest.evaluator != perf_evaluator():
            raise ValueError("Invalid built-in Perf Analyzer identity")
        config["data"]["perf_runner.py"] = PERF_RUNNER.read_text()
    else:
        artifacts["evaluator.py"] = manifest.evaluator.code
    if not re.fullmatch(r"candidates/[0-9a-f]{64}/startup[.]json", manifest.startup.configuration.uri):
        artifacts["startup"] = manifest.startup.configuration
    if manifest.source_code:
        artifacts["source"] = manifest.source_code
    mounts = [
        {"name": "inputs", "mountPath": "/source/" + key, "subPath": ref.digest.split(":")[1], "readOnly": True}
        for key, ref in artifacts.items()
        if key not in (inputs.evaluation_keys or {})
    ]
    resources = {"requests": {"cpu": "100m", "memory": "128Mi"}, "limits": {"cpu": "1", "memory": "1Gi"}}
    verified_bytes = 10 * 1024**3 + inputs.handoff_input_bytes
    stage: dict[str, Any] = {
        "name": "verify-inputs",
        "env": [{"name": "VERIFIED_BYTES", "value": str(verified_bytes)}],
        "image": inputs.policy.image,
        "command": ["python", "-I", "-c", STAGE],
        "args": [key + "=" + ref.digest.split(":")[1] for key, ref in artifacts.items()],
        "volumeMounts": [
            *mounts,
            {"name": "verified", "mountPath": "/verified"},
            {"name": "materialization-plan", "mountPath": "/plan", "readOnly": True},
        ],
        "securityContext": readiness["securityContext"],
        "resources": resources,
    }
    if inputs.evaluation_keys:
        helper = spec["initContainers"][0]
        stage["env"] += [
            *helper["env"],
            {"name": "HANDOFF_KEYS", "value": canonical_bytes(inputs.evaluation_keys).decode()},
            {"name": "HANDOFF_BUCKET", "value": inputs.storage.bucket},
        ]
        if inputs.storage.endpoint:
            stage["env"].append({"name": "HANDOFF_ENDPOINT", "value": inputs.storage.endpoint})
        if inputs.storage.ca_secret_name:
            stage["env"].append({"name": "HANDOFF_CA", "value": "/storage-ca/ca.crt"})
            stage["volumeMounts"].extend(m for m in helper["volumeMounts"] if m["name"] == "storage-ca")
    spec["initContainers"].append(stage)
    gpu_count = manifest.startup.resources_per_replica.gpu_count
    if builtin and gpu_count:
        spec["initContainers"].append(
            {
                "name": "measure-gpu",
                "image": manifest.evaluator.image,
                "command": ["python3", "-I", "-B", "/plan/perf_runner.py", "gpu"],
                "resources": {key: {**values, "nvidia.com/gpu": str(gpu_count)} for key, values in resources.items()},
                "securityContext": readiness["securityContext"],
                "volumeMounts": [
                    {"name": "verified", "mountPath": "/verified"},
                    {"name": "materialization-plan", "mountPath": "/plan", "readOnly": True},
                ],
            }
        )
    spec["initContainers"].extend([server, readiness])
    spec["volumes"].extend(
        [
            {"name": "verified", "emptyDir": {"sizeLimit": str(verified_bytes)}},
        ]
    )
    if mounts:
        if not inputs.claim:
            raise ValueError("Configure a validation input claim or supply both files in the handoff")
        spec["volumes"].append(
            {"name": "inputs", "persistentVolumeClaim": {"claimName": inputs.claim, "readOnly": True}}
        )
    spec["containers"] = [
        {
            "name": "evaluator",
            "image": manifest.evaluator.image,
            "command": ["python", "-I", "-B", "-c", RUN],
            "env": [{"name": "TRITON_VALIDATION_ENDPOINT", "value": "http://127.0.0.1:8000"}],
            "securityContext": readiness["securityContext"],
            "resources": resources,
            "volumeMounts": [
                {"name": "verified", "mountPath": "/verified", "readOnly": True},
                {
                    "name": "materialization-plan",
                    "mountPath": "/plan/manifest.json",
                    "subPath": "manifest.json",
                    "readOnly": True,
                },
            ],
        }
    ]
    if builtin:
        model = manifest.startup.models[0]
        for mode, port in (("http", 8000), ("grpc", 8001)):
            config["data"][mode + ".json"] = canonical_bytes(
                inference_command(
                    model.name,
                    model.versions[0],
                    f"localhost:{port}",
                    mode,
                    1,
                    "1",
                    1,
                    mode == "grpc",
                    "/tmp/case.json",  # nosec B108 - private emptyDir in the evaluator pod
                )
            ).decode()
        runner = spec["containers"][0]
        runner["command"] = ["python3", "-I", "-B", "/plan/perf_runner.py", identity]
        runner["volumeMounts"] = [
            {"name": "verified", "mountPath": "/verified", "readOnly": True},
            {"name": "materialization-plan", "mountPath": "/plan", "readOnly": True},
            {"name": "perf-temp", "mountPath": "/tmp"},  # nosec B108 - pod-local emptyDir
        ]
        spec["volumes"].append({"name": "perf-temp", "emptyDir": {"sizeLimit": "512Mi"}})
    if sum(len(value.encode()) for value in config["data"].values()) > 950 * 1024:
        raise ValueError("Validation configuration exceeds size budget")
    spec["restartPolicy"] = "Never"
    job = {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": name, "namespace": namespace},
        "spec": {
            "suspend": True,
            "backoffLimit": 0,
            "activeDeadlineSeconds": 3600,
            "template": {
                "metadata": {
                    "labels": {"triton-control/workload": "candidate-validation"},
                    "annotations": pod["metadata"]["annotations"],
                },
                "spec": spec,
            },
        },
    }
    return config, job
