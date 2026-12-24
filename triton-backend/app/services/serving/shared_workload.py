"""Load the approved S3 repositories directly in one Triton process."""

import os
from typing import Any

import httpx
from botocore.exceptions import BotoCoreError, ClientError
from kubernetes.client.rest import ApiException  # type: ignore[import-untyped]
from kubernetes.config.config_exception import ConfigException  # type: ignore[import-untyped]
from sqlmodel import Session
from urllib3.exceptions import HTTPError

from app.core.canonical import digest
from app.db.entities import ServingOperationEntity, ServingTargetEntity
from app.exceptions import BadGatewayError, ConflictError
from app.repositories import community_serving as store
from app.schemas.community_serving import ModelPin
from app.services import model_import
from app.services.candidates.artifacts import CaptureLimits
from app.services.deployment.replica_startup import configure_model_selection
from app.services.import_bindings import resolve
from app.services.local_bindings import ResolvedCredential
from app.services.materialization.kubernetes import direct_s3_pod, direct_s3_uri
from app.services.materialization.normalization import MaterializationError
from app.services.publication.errors import PublicationError
from app.services.serving.render import Workload, credentials, storage_binding
from app.services.serving.shared_inputs import Inputs, resolve_inputs
from app.services.storage.repository_pod import add_check, repository


def direct_spec(inputs: Inputs, namespace: str, name: str) -> dict[str, Any]:
    first, *others = inputs.sources
    pub = first.publication
    binding = storage_binding(first.storage, pub.release.spec.repository.uri, name)
    spec: dict[str, Any] = direct_s3_pod(pub.release, pub.plan, binding, name, namespace, CaptureLimits.direct(),
                         inputs.settings.runtime.architecture, resources=inputs.resources)["spec"]
    server = spec["containers"][0]
    repositories = [repository(pub.plan, binding)]
    for source in others:
        pub = source.publication
        binding = storage_binding(source.storage, pub.release.spec.repository.uri, name)
        uri = direct_s3_uri(pub.release, pub.plan, binding, CaptureLimits.direct())
        repositories.append(repository(pub.plan, binding))
        server["args"].append("--model-repository=" + uri)
    configure_model_selection(server, tuple(m for s in inputs.sources for m in s.publication.release.spec.models))
    add_check(spec, server, repositories, binding.endpoint)
    return spec


def assemble(inputs: Inputs, namespace: str, name: str, pull: ResolvedCredential | None = None) -> Workload:
    try:
        spec = direct_spec(inputs, namespace, name)
    except MaterializationError as exc:
        raise ConflictError("Check the published S3 paths and model files.") from exc
    except ValueError as exc:
        raise ConflictError("Check the S3 inventory and pin the backend image by registry digest.") from exc
    except (ApiException, ConfigException, HTTPError, OSError) as exc:
        raise BadGatewayError("Cannot read the installed verifier image. Check Kubernetes access.") from exc
    secrets = credentials(name, inputs.sources[0].storage, pull)
    spec["nodeSelector"] = {**inputs.settings.selector, **spec["nodeSelector"]}
    if pull:
        spec["imagePullSecrets"] = [{"name": name + "-pull"}]
    if inputs.resources.gpu_count and os.getenv("NVIDIA_RUNTIME_CLASS_NAME"):
        spec["runtimeClassName"] = os.environ["NVIDIA_RUNTIME_CLASS_NAME"]
    for container in [*spec.get("initContainers", []), *spec["containers"]]:
        container["terminationMessagePolicy"] = "FallbackToLogsOnError"
    return Workload({"metadata": {"annotations": {}}, "spec": spec}, secrets)


def fingerprint(inputs: Inputs) -> str:
    return digest({
        "profiles": inputs.profiles, "policy": inputs.settings.model_dump(mode="json"),
        "sources": [s.binding for s in inputs.sources],
    })


def prepare_set(db: Session, target: ServingTargetEntity, change: ServingOperationEntity, name: str) -> Workload:
    plan = change.model_set
    if not plan or digest(plan) != change.digest or (
        plan["base"] != target.applied or plan["replicas"] != target.replicas
        or plan["target"] != target.identity.hex or change.revision != target.revision
    ):
        raise ConflictError("This instance changed. Review the models again.")
    models = [ModelPin.model_validate(m) for m in plan["models"]]
    inputs = resolve_inputs(db, target, models, plan["image"])
    if fingerprint(inputs) != plan["inputs"]:
        raise ConflictError("The releases or serving settings changed. Review the models again.")
    registry = store.binding(db, target.catalog, target.registry) if target.registry else None
    pull = resolve(registry) if registry else None
    try:
        model_import.verify_image(plan["image"], pull)
        for source in inputs.sources:
            model_import.verify_files(source.storage, source.publication)
    except (PublicationError, BotoCoreError, ClientError, OSError):
        raise ConflictError("Check access to the published files and their S3 versions.") from None
    except (httpx.HTTPError, ValueError):
        raise ConflictError("Cannot verify the runtime image. Check registry access.") from None
    return assemble(inputs, target.namespace, name, pull)
