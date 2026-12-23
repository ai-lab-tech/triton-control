"""Render one bounded, pod-local candidate and evaluator from approved inputs."""

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.canonical import canonical_bytes, inventory_digest
from app.schemas.materialization import MaterializationPlan, StorageBinding
from app.schemas.serving_metadata import Name
from app.schemas.validation import Criterion, EvaluatorIdentity, ValidationManifest
from app.services.candidates.artifacts import CaptureLimits
from app.services.candidates.validation import METADATA_DIRECTORIES, METADATA_FILES
from app.services.materialization.budgets import check_plan
from app.services.materialization.kubernetes import s3_runtime
from app.services.perf_analyzer.commands import inference_command
from app.services.perf_analyzer.jobs_kubernetes import default_image
from app.services.storage.repository_pod import add_check, verifier_image
from app.services.storage.repository_pod import repository as repository_identity
from app.services.validation import document_digest

_PERF_TMP = "/tmp"  # nosec B108  # Pod-local emptyDir for the evaluator.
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


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Older immutable ConfigMaps may still contain this unused field.
    policy: Any = Field(default=None, exclude=True, repr=False)
    test_secret: Name | None = None
    storage: StorageBinding


class Inputs(Profile):
    """Operator-controlled, task-specific source bindings; never accepted in the operation payload."""

    model_config = ConfigDict(extra="forbid")
    handoff_input_bytes: int = Field(default=0, ge=0, le=8192 * 1024**3)
    evaluation_keys: dict[Literal["dataset", "expected"], str] | None = None
    evaluator: EvaluatorIdentity = Field(default_factory=perf_evaluator)
    claim: Name | None = None
    plan: MaterializationPlan
    selected_objects: bool = False

    @model_validator(mode="after")
    def direct_profile(self) -> "Inputs":
        if self.policy is not None and self.plan.normalization.version == "identity/v1":
            self.plan = self.plan.model_copy(update={"materializer_image": None})
        return self


# Verify current S3 versions without building a second copy of the model repository.
# Freeze test files separately so changes to a source PVC cannot affect evaluation.
STAGE = """
import base64, hashlib, json, sys, os
from contextlib import closing
from pathlib import Path
import boto3
from botocore.config import Config
def client(**auth):
    return boto3.client("s3", endpoint_url=os.environ.get("S3_ENDPOINT"),
                        config=Config(connect_timeout=5, read_timeout=30, retries={"max_attempts": 2},
                                      s3={"addressing_style": "path"}),
                        verify=os.environ.get("AWS_CA_BUNDLE") or True, **auth)

storage = client()
bucket = os.environ["BUCKET"]
prefix = os.environ["PREFIX"] + "/"
files = json.loads(Path("/plan/files.json").read_bytes())
metadata = json.loads(os.environ["METADATA"])
seen = set()
for page in storage.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
    for obj in page.get("Contents", []):
        path = obj["Key"][len(prefix):]
        if path in metadata["files"] or path.split("/", 1)[0] in metadata["directories"]:
            continue
        if path not in files:
            sys.exit("unexpected model file")
        seen.add(path)
if seen != set(files):
    sys.exit("missing model file")
for path, (version, size, expected) in files.items():
    loc = dict(Bucket=bucket, Key=prefix + path)
    head = storage.head_object(**loc, ChecksumMode="ENABLED")
    if head.get("VersionId") != version or head["ContentLength"] != size:
        sys.exit("model version or size changed")
    sha = head.get("ChecksumSHA256", "")
    if sha and "-" not in sha and head.get("ChecksumType") != "COMPOSITE":
        actual = base64.b64decode(sha, validate=True).hex()
    else:
        checksum = hashlib.sha256()
        with closing(storage.get_object(**loc, VersionId=version)["Body"]) as src:
            while chunk := src.read(1024 * 1024):
                checksum.update(chunk)
        actual = checksum.hexdigest()
    if "sha256:" + actual != expected:
        sys.exit("model checksum mismatch")

total = 0
keys = json.loads(os.environ.get("HANDOFF_KEYS", "{}"))
if keys:
    storage = client(aws_access_key_id=os.environ["TEST_ACCESS"], aws_secret_access_key=os.environ["TEST_SECRET"])
for argument in sys.argv[1:]:
    name, expected = argument.split("=", 1)
    checksum = hashlib.sha256()
    dest = Path("/verified") / name
    if name in keys:
        src = storage.get_object(Bucket=bucket, Key=keys[name])["Body"]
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
    plan, storage = inputs.plan, inputs.storage
    check_plan(plan, CaptureLimits.direct())
    repository = manifest.repository
    checksum = inventory_digest(plan.source_inventory)
    if (repository.uri.rstrip("/") != f"s3://{storage.bucket}/{storage.prefix}" or not storage.prefix
            or repository.materializer_image or plan.materializer_image or plan.normalization.version != "identity/v1"
            or repository.inventory_digest != checksum or repository.prepared_inventory_digest != checksum
            or inventory_digest(plan.prepared_inventory) != checksum):
        raise ValueError("Select an unchanged Triton model folder for direct S3 validation")
    versions = {obj.path: obj.version_id for obj in plan.objects}
    if not all(versions.values()):
        raise ValueError("Validation requires versioned S3 objects")
    files = {f.path: [versions[f.path], f.size, f.digest] for f in plan.source_inventory.files}
    config: dict[str, Any] = {
        "apiVersion": "v1", "kind": "ConfigMap", "immutable": True,
        "metadata": {"name": name, "namespace": namespace},
        "data": {"files.json": canonical_bytes(files).decode(),
                 "manifest.json": canonical_bytes(manifest.model_dump(mode="json", by_alias=True)).decode()},
    }
    spec = s3_runtime(storage, manifest.image, manifest.startup.resources_per_replica,
                      manifest.startup.models, manifest.supported_targets[0].architecture)
    server = spec["containers"][0]
    server["restartPolicy"] = "Always"
    # Kubernetes starts the evaluator only after every requested model version is ready.
    server["startupProbe"] = {**server["readinessProbe"], "failureThreshold": 360}
    spec["volumes"].append({"name": "validation", "configMap": {"name": name}})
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
        "env": [*server["env"], {"name": "VERIFIED_BYTES", "value": str(verified_bytes)},
                {"name": "BUCKET", "value": storage.bucket}, {"name": "PREFIX", "value": storage.prefix}],
        "image": verifier_image(),
        "command": ["python3", "-I", "-B", "-c", STAGE],
        "args": [key + "=" + ref.digest.split(":")[1] for key, ref in artifacts.items()],
        "volumeMounts": [
            *mounts,
            {"name": "verified", "mountPath": "/verified"},
            {"name": "validation", "mountPath": "/plan", "readOnly": True},
        ],
        "securityContext": server["securityContext"],
        "resources": resources,
    }
    metadata = {
        "files": sorted(METADATA_FILES) if inputs.selected_objects else [],
        "directories": sorted(METADATA_DIRECTORIES) if inputs.selected_objects else [],
    }
    stage["env"].append({"name": "METADATA", "value": json.dumps(metadata)})
    if storage.endpoint:
        stage["env"].append({"name": "S3_ENDPOINT", "value": storage.endpoint})
    if storage.ca_secret_name:
        stage["volumeMounts"].extend(m for m in server["volumeMounts"] if m["name"] == "s3-ca-bundle")
    if inputs.evaluation_keys:
        if not inputs.test_secret or inputs.test_secret == storage.secret_name:
            raise ValueError("Supply a separate read-only connection for test data")
        stage["env"].append({"name": "HANDOFF_KEYS", "value": canonical_bytes(inputs.evaluation_keys).decode()})
        for key, field in (("TEST_ACCESS", "AWS_ACCESS_KEY_ID"), ("TEST_SECRET", "AWS_SECRET_ACCESS_KEY")):
            stage["env"].append({"name": key, "valueFrom": {
                "secretKeyRef": {"name": inputs.test_secret, "key": field},
            }})
    spec.setdefault("initContainers", []).append(stage)
    gpu_count = manifest.startup.resources_per_replica.gpu_count
    if builtin and gpu_count:
        spec["initContainers"].append(
            {
                "name": "measure-gpu",
                "image": manifest.evaluator.image,
                "command": ["python3", "-I", "-B", "/plan/perf_runner.py", "gpu"],
                "resources": {key: {**values, "nvidia.com/gpu": str(gpu_count)} for key, values in resources.items()},
                "securityContext": server["securityContext"],
                "volumeMounts": [
                    {"name": "verified", "mountPath": "/verified"},
                    {"name": "validation", "mountPath": "/plan", "readOnly": True},
                ],
            }
        )
    spec["initContainers"].append(server)
    # The native sidecar startup probe gates this check on completed model loading.
    loaded = repository_identity(plan, storage)
    loaded.update(metadata)
    add_check(spec, server, [loaded], storage.endpoint)
    spec["volumes"].append({"name": "verified", "emptyDir": {"sizeLimit": str(verified_bytes)}})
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
            "securityContext": server["securityContext"],
            "resources": resources,
            "volumeMounts": [
                {"name": "verified", "mountPath": "/verified", "readOnly": True},
                {
                    "name": "validation",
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
                    f"{_PERF_TMP}/case.json",
                )
            ).decode()
        runner = spec["containers"][0]
        runner["command"] = ["python3", "-I", "-B", "/plan/perf_runner.py", identity]
        runner["volumeMounts"] = [
            {"name": "verified", "mountPath": "/verified", "readOnly": True},
            {"name": "validation", "mountPath": "/plan", "readOnly": True},
            {"name": "perf-temp", "mountPath": _PERF_TMP},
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
                    "annotations": {"triton-control/validation-manifest": identity},
                },
                "spec": spec,
            },
        },
    }
    return config, job
