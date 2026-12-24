"""Single immutable pod-template path for validation and future release consumers.

The release entry point verifies admission before rendering. Validation and
development callers also use the lower-level pod-template renderer.
"""

import os
from dataclasses import asdict, dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

from app.core import installation_policy
from app.core.canonical import canonical_bytes, digest, inventory_digest
from app.schemas.materialization import MaterializationPlan, MaterializerPolicy, StorageBinding
from app.schemas.serving_metadata import Name, Repository, Resources, ServingRelease, StartupModel
from app.schemas.validation import HardwareRuntime
from app.services.candidates.artifacts import CaptureLimits
from app.services.contract_io import MetadataError
from app.services.deployment.replica_startup import configure_model_selection
from app.services.gate_evidence import POLICY_FILE, admit_release
from app.services.materialization.budgets import check_plan, storage_bytes
from app.services.materialization.normalization import MaterializationError
from app.services.materialization.qualification import require_qualified
from app.services.materialization.readiness import probe_timeout_seconds
from app.services.materialization.runtime import receipt_for
from app.services.materialization.startup import REPOSITORY_STARTUP_ARGS, VERIFIED_STARTUP_ARGS
from app.services.triton.s3_ca import SYSTEM_CA_BUNDLE, add_s3_ca_bundle

# Kubernetes mounts these pod-local emptyDir volumes into the Triton container.
_RUNTIME_TMP = "/tmp"  # nosec B108
_RUNTIME_SHM = "/dev/shm"  # nosec B108


@dataclass(frozen=True)
class ReleaseApproval:
    archive: bytes
    target: HardwareRuntime
    binding: str


def triton_container(
    image: str,
    resources: Resources | dict[str, Any],
    security: dict[str, Any],
    args: list[str],
    mounts: list[dict[str, Any]],
) -> dict[str, Any]:
    if isinstance(resources, Resources):
        requests = resources.requests.model_dump()
        runtime_limits = resources.limits.model_dump()
        if resources.gpu_count:
            requests["nvidia.com/gpu"] = runtime_limits["nvidia.com/gpu"] = str(resources.gpu_count)
        resources = {"requests": requests, "limits": runtime_limits}
    return {
        "name": "triton",
        "image": image,
        "command": ["tritonserver"],
        "startupProbe": {
            "httpGet": {"path": "/v2/health/live", "port": 8000},
            "periodSeconds": 5,
            "timeoutSeconds": 2,
            "failureThreshold": 360,
        },
        "readinessProbe": {
            "httpGet": {"path": "/v2/health/ready", "port": 8000},
            "periodSeconds": 5,
            "timeoutSeconds": 2,
            "failureThreshold": 1,
        },
        "livenessProbe": {
            "httpGet": {"path": "/v2/health/live", "port": 8000},
            "periodSeconds": 10,
            "timeoutSeconds": 2,
            "failureThreshold": 6,
        },
        "args": args,
        "env": [
            {"name": "HOME", "value": _RUNTIME_TMP},
            {"name": "XDG_CACHE_HOME", "value": f"{_RUNTIME_TMP}/.cache"},
            {"name": "TORCHINDUCTOR_CACHE_DIR", "value": f"{_RUNTIME_TMP}/torchinductor"},
        ],
        "securityContext": security,
        "resources": resources,
        "volumeMounts": mounts,
    }


def manifests(
    release: ServingRelease,
    plan: MaterializationPlan,
    policy: MaterializerPolicy | None,
    binding: StorageBinding,
    *,
    name: str,
    namespace: str,
    limits: CaptureLimits,
    approval: ReleaseApproval | None = None,
) -> list[dict[str, Any]]:
    if approval is not None:
        if policy and policy.platform != f"{approval.target.operating_system}/{approval.target.architecture}":
            raise MetadataError("release-approval-platform-mismatch")
        admit_release(release, approval.archive, target=approval.target, approved_binding=approval.binding)
    elif release.spec.security is not None or POLICY_FILE in os.environ or installation_policy.mode() == "production":
        raise MetadataError("release-approval-required")
    if release.spec.resources_per_replica is None:
        raise MaterializationError("Configure serving resources before deploying an untested release")
    if release.spec.repository_access == "direct-s3":
        return [
            direct_s3_pod(
                release,
                plan,
                binding,
                name,
                namespace,
                limits,
                approval.target.architecture if approval else policy.platform.split("/")[1] if policy else None,
            )
        ]
    if policy is None:
        raise MaterializationError("This release requires a materializer policy")
    return serving_manifests(
        plan,
        policy,
        binding,
        name=name,
        namespace=namespace,
        limits=limits,
        identity_digest=digest(release.model_dump(mode="json", by_alias=True)),
        image=release.spec.image,
        repository=release.spec.repository,
        models=release.spec.models,
        resources=release.spec.resources_per_replica,
    )


def _storage_env(binding: StorageBinding) -> list[dict[str, Any]]:
    return [
        *({"name": key, "valueFrom": {"secretKeyRef": {"name": binding.secret_name, "key": key}}}
          for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY")),
        {"name": "AWS_DEFAULT_REGION", "value": binding.region},
        {"name": "AWS_EC2_METADATA_DISABLED", "value": "true"},
    ]


def _runtime_mounts() -> list[dict[str, Any]]:
    return [
        {"name": "runtime-tmp", "mountPath": _RUNTIME_TMP},
        {"name": "dshm", "mountPath": _RUNTIME_SHM},
    ]


def _runtime_volumes(tmp: dict[str, str]) -> list[dict[str, Any]]:
    return [
        {"name": "runtime-tmp", "emptyDir": tmp},
        {"name": "dshm", "emptyDir": {"medium": "Memory", "sizeLimit": "1Gi"}},
    ]


def _pod_defaults(architecture: str | None) -> dict[str, Any]:
    selector = {"kubernetes.io/os": "linux"}
    if architecture:
        selector["kubernetes.io/arch"] = architecture
    return {
        "automountServiceAccountToken": False,
        "nodeSelector": selector,
        "securityContext": {
            "runAsNonRoot": True, "runAsUser": 10001, "runAsGroup": 10001, "fsGroup": 10001,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
    }


def _pod_metadata(name: str, namespace: str, subject: str, identity: str, inventory: str) -> dict[str, Any]:
    return {"name": name, "namespace": namespace, "annotations": {
        f"triton-control/{subject}-digest": identity, "triton-control/prepared-inventory-digest": inventory,
    }}


def direct_s3_uri(release: ServingRelease, plan: MaterializationPlan, binding: StorageBinding,
                  limits: CaptureLimits) -> str:
    check_plan(plan, limits)
    spec = release.spec
    checksum = inventory_digest(plan.source_inventory)
    if (
        plan.normalization.version != "identity/v1"
        or spec.repository.inventory_digest != checksum
        or spec.repository.prepared_inventory_digest != checksum
        or inventory_digest(plan.prepared_inventory) != checksum
        or plan.materializer_image != spec.repository.materializer_image
    ):
        raise MaterializationError("Direct S3 startup requires the published model inventory")
    path = f"{binding.bucket}/{binding.prefix}"
    if spec.repository.uri.rstrip("/") != "s3://" + path or not path.endswith("/models/" + checksum[7:]):
        raise MaterializationError("Published repository differs from the authorized storage binding")
    return s3_repository_uri(binding)


def s3_repository_uri(binding: StorageBinding) -> str:
    path = f"{binding.bucket}/{binding.prefix}"
    endpoint = (binding.endpoint or "").rstrip("/")
    if endpoint:
        # Triton's S3 filesystem recognizes custom endpoints only with an explicit port.
        parsed = urlsplit(endpoint)
        if parsed.port is None:
            endpoint += ":443" if parsed.scheme == "https" else ":80"
    return "s3://" + (endpoint + "/" if endpoint else "") + path


def s3_runtime(binding: StorageBinding, image: str, resources: Resources, models: tuple[StartupModel, ...],
               architecture: str | None) -> dict[str, Any]:
    uri = s3_repository_uri(binding)
    security = {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}}
    server = triton_container(
        image,
        resources,
        security,
        [f"--model-repository={uri}", "--model-control-mode=explicit", *REPOSITORY_STARTUP_ARGS],
        _runtime_mounts(),
    )
    configure_model_selection(server, models)
    server["env"].extend(_storage_env(binding))
    pod = {**_pod_defaults(architecture), "containers": [server], "volumes": _runtime_volumes({})}
    if binding.ca_secret_name:
        add_s3_ca_bundle(pod, image, binding.ca_secret_name, "ca.crt")
        server["env"].append({"name": "AWS_CA_BUNDLE", "value": SYSTEM_CA_BUNDLE})
    return pod


def direct_s3_pod(
    release: ServingRelease,
    plan: MaterializationPlan,
    binding: StorageBinding,
    name: str,
    namespace: str,
    limits: CaptureLimits,
    architecture: str | None,
    *, resources: Resources | None = None,
) -> dict[str, Any]:
    from pydantic import TypeAdapter

    TypeAdapter(Name).validate_python(name)
    TypeAdapter(Name).validate_python(namespace)
    direct_s3_uri(release, plan, binding, limits)
    spec = release.spec
    if spec.resources_per_replica is None:
        raise MaterializationError("Direct S3 startup requires published resource settings")
    checksum = inventory_digest(plan.source_inventory)
    pod = s3_runtime(binding, spec.image, resources or spec.resources_per_replica, spec.models, architecture)
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": _pod_metadata(name, namespace, "release", digest(release.model_dump(mode="json", by_alias=True)),
                                  checksum),
        "spec": pod,
    }


def serving_manifests(
    plan: MaterializationPlan,
    policy: MaterializerPolicy,
    binding: StorageBinding,
    *,
    name: str,
    namespace: str,
    limits: CaptureLimits,
    identity_digest: str,
    image: str,
    repository: Repository,
    models: tuple[StartupModel, ...],
    resources: Resources | dict[str, Any],
    subject: Literal["release", "validation-manifest"] = "release",
) -> list[dict[str, Any]]:
    from pydantic import TypeAdapter

    TypeAdapter(Name).validate_python(name)
    TypeAdapter(Name).validate_python(namespace)
    require_qualified(policy)
    check_plan(plan, limits)
    if (
        plan.materializer_image != policy.image
        or repository.materializer_image != policy.image
        or repository.inventory_digest != inventory_digest(plan.source_inventory)
        or repository.prepared_inventory_digest != inventory_digest(plan.prepared_inventory)
    ):
        raise MaterializationError("Release, plan and qualified materializer subjects differ")
    if repository.uri.rstrip("/") != f"s3://{binding.bucket}/{binding.prefix}".rstrip("/"):
        raise MaterializationError("Repository does not match the authorized storage binding")
    data = canonical_bytes(plan.model_dump(mode="json"))
    if len(data) > 512 * 1024:
        raise MaterializationError("Materialization plan exceeds Kubernetes document limit")
    budget_data = canonical_bytes(asdict(limits))
    readiness = {
        subject: identity_digest,
        "receipt": receipt_for(plan).model_dump(mode="json"),
        "models": [model.model_dump(mode="json") for model in models],
    }
    readiness_data = canonical_bytes(readiness)
    if len(data) + len(readiness_data) + len(budget_data) > 900 * 1024:
        raise MaterializationError("Release probe expectations exceed Kubernetes document limit")
    identity = digest({"name": name, subject: identity_digest, "plan": readiness["receipt"], "limits": asdict(limits)})
    config_name = name[:30].rstrip("-") + "-materialization-" + identity.removeprefix("sha256:")[:16]
    repository_storage = str(storage_bytes(plan))
    args = [
        "run",
        "--plan",
        "/plan/plan.json",
        "--limits",
        "/plan/limits.json",
        "--output",
        "/materialized",
        "--expected-image",
        policy.image,
        "--bucket",
        binding.bucket,
        "--prefix",
        binding.prefix,
    ]
    if binding.endpoint:
        args.extend(["--endpoint", binding.endpoint])
    if binding.allow_http:
        args.append("--allow-http")
    volumes: list[dict[str, Any]] = [
        {"name": "model-repository", "emptyDir": {"sizeLimit": repository_storage}},
        {"name": "materialization-plan", "configMap": {"name": config_name}},
        *_runtime_volumes({"sizeLimit": "1Gi"}),
    ]
    init_mounts: list[dict[str, Any]] = [
        {"name": "model-repository", "mountPath": "/materialized"},
        {"name": "materialization-plan", "mountPath": "/plan", "readOnly": True},
    ]
    if binding.ca_secret_name:
        volumes.append({"name": "storage-ca", "secret": {"secretName": binding.ca_secret_name}})
        init_mounts.append({"name": "storage-ca", "mountPath": "/storage-ca", "readOnly": True})
        args.extend(["--ca-bundle", "/storage-ca/ca.crt"])
    security = {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}}
    return [
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "immutable": True,
            "metadata": {"name": config_name, "namespace": namespace},
            "data": {
                "plan.json": data.decode(),
                "limits.json": budget_data.decode(),
                "readiness.json": readiness_data.decode(),
            },
        },
        {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": _pod_metadata(name, namespace, subject, identity_digest, repository.prepared_inventory_digest),
            "spec": {
                **_pod_defaults(policy.platform.split("/")[1]),
                "initContainers": [
                    {
                        "name": "materialize-models",
                        "image": policy.image,
                        "args": args,
                        "securityContext": security,
                        "env": _storage_env(binding),
                        "volumeMounts": init_mounts,
                        "resources": {
                            "requests": {"cpu": "100m", "memory": "128Mi", "ephemeral-storage": repository_storage},
                            "limits": {"cpu": "1", "memory": "512Mi"},
                        },
                    }
                ],
                "containers": [
                    triton_container(
                        image,
                        resources,
                        security,
                        list(VERIFIED_STARTUP_ARGS),
                        [
                            {
                                "name": "model-repository",
                                "mountPath": "/models",
                                "subPath": "ready/models",
                                "readOnly": True,
                            },
                            {
                                "name": "model-repository",
                                "mountPath": "/var/run/triton-materialization/receipt.json",
                                "subPath": "ready/receipt.json",
                                "readOnly": True,
                            },
                            *_runtime_mounts(),
                        ],
                    ),
                    {
                        "name": "release-readiness",
                        "image": policy.image,
                        "command": ["python", "-c", "import signal; signal.pause()"],
                        "securityContext": security,
                        "resources": {
                            "requests": {"cpu": "10m", "memory": "32Mi"},
                            "limits": {"cpu": "250m", "memory": "64Mi"},
                        },
                        "volumeMounts": [
                            {"name": "materialization-plan", "mountPath": "/plan", "readOnly": True},
                            {
                                "name": "model-repository",
                                "mountPath": "/var/run/triton-materialization/receipt.json",
                                "subPath": "ready/receipt.json",
                                "readOnly": True,
                            },
                        ],
                        "readinessProbe": {
                            "exec": {"command": ["python", "-m", "app.services.materialization.readiness"]},
                            "periodSeconds": 5,
                            "timeoutSeconds": probe_timeout_seconds(sum(len(m.versions) for m in models)),
                            "failureThreshold": 1,
                        },
                    },
                ],
                "volumes": volumes,
            },
        },
    ]
