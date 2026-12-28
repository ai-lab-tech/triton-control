"""Pydantic/SQLModel schemas for Kubernetes Triton deployments.

Defines the public DTOs used by the deployment API:
  ``CreateDeploymentRequest`` - minimal UI payload for deploying Triton
                                against an S3 model repository.
  ``DeploymentResponse``      - Kubernetes object names applied by the
                                backend. Secrets are never echoed back.

Pure schema module - no service, repository, or HTTP imports.
"""

from __future__ import annotations

import json
import re
import shlex
from typing import Any, List, Literal, Optional
from urllib.parse import urlsplit

from packaging.requirements import Requirement
from pydantic import StrictInt, field_validator, model_validator
from sqlmodel import Field, SQLModel

from app.schemas.capacity import DEVELOPMENT_MAX_COPIES
from app.schemas.control_lineage import ControlLineage
from app.schemas.deployment_access import DeploymentAccessRequest
from app.schemas.lineage import Digest
from app.schemas.model_names import valid_model_name

MAX_EXAMPLE_BYTES = 256 * 1024
MAX_EXAMPLE_DEPTH = 64


def validate_example_payload(value: dict[str, Any]) -> dict[str, Any]:
    """Keep stored JSON examples finite, serializable, and small enough for instance responses."""
    # JSON parser/encoder recursion limits vary across supported Python versions.
    # Walk containers iteratively so this limit also handles cyclic Python inputs.
    pending: list[tuple[Any, int]] = [(value, 1)]
    while pending:
        container, depth = pending.pop()
        if depth > MAX_EXAMPLE_DEPTH:
            raise ValueError(f"Example request must not exceed {MAX_EXAMPLE_DEPTH} nesting levels")
        children = container.values() if isinstance(container, dict) else container
        pending.extend((child, depth + 1) for child in children if isinstance(child, (dict, list, tuple)))
    try:
        encoded = json.dumps(value, allow_nan=False).encode("utf-8")
    except (TypeError, RecursionError) as exc:
        raise ValueError("Example request must be a serializable JSON object") from exc
    if len(encoded) > MAX_EXAMPLE_BYTES:
        raise ValueError(f"Example request must not exceed {MAX_EXAMPLE_BYTES} bytes")
    return value


class CreateDeploymentRequest(DeploymentAccessRequest):
    """Request body for ``POST /api/deployments``."""

    deployment_name: str
    s3_url: str = ""
    s3_access_key: str = ""
    s3_secret_key: str = ""
    s3_profile_id: Optional[int] = Field(default=None, gt=0)
    repository_prefix: Optional[str] = None
    model_uri: Optional[str] = None
    candidate_inventory_digest: Digest | None = None
    lineage: ControlLineage | None = None
    s3_region: str = "us-east-1"
    s3_ca_certificate: Optional[str] = None
    s3_address_style: Literal["path", "virtual", "auto"] = "path"
    image: str
    dockerconfigjson: Optional[str] = None
    model_control_mode: Literal["explicit", "poll"] = "explicit"
    repository_poll_secs: int = Field(default=15, gt=0)
    repository_sync_mode: Literal["direct", "init", "sidecar"] = "direct"
    repository_sync_image: Optional[str] = None
    model_name: Optional[str] = None
    example_model_name: Optional[str] = None
    example_request: Optional[dict[str, Any]] = None
    allow_metrics: bool = True
    requirements_txt: Optional[str] = None
    replicas: StrictInt = Field(default=1, ge=1, le=DEVELOPMENT_MAX_COPIES)
    gpu_count: Optional[int] = None
    cpu: Optional[str] = None
    cpu_limit: Optional[str] = None
    memory: Optional[str] = None
    memory_limit: Optional[str] = None

    @model_validator(mode="after")
    def validate_repository_modes(self) -> CreateDeploymentRequest:
        if self.lineage is not None and not self.model_uri:
            raise ValueError("MLflow lineage requires a model URI deployment")
        if self.example_request is not None:
            if not self.example_model_name or not valid_model_name(self.example_model_name):
                raise ValueError("A valid example_model_name is required with example_request")
        if self.repository_sync_mode == "init" and self.model_control_mode != "explicit":
            raise ValueError("init repository sync supports only explicit model control mode")
        if self.s3_profile_id is None:
            # Also used internally after resolving an admin-managed profile.
            if not all((self.s3_url, self.s3_access_key, self.s3_secret_key)):
                raise ValueError("Select an admin-configured S3 profile")
            if self.repository_prefix is not None or self.model_uri is not None:
                raise ValueError("profile repository fields require s3_profile_id")
            return self
        if any((self.s3_url, self.s3_access_key, self.s3_secret_key, self.s3_ca_certificate)):
            raise ValueError("S3 connection settings must be configured in an S3 profile")
        if self.model_uri:
            if not all((self.repository_prefix, self.model_name)):
                raise ValueError("repository_prefix and model_name are required with model_uri")
            if self.model_control_mode != "explicit":
                raise ValueError("model URI deployments require explicit model control")
        return self

    @field_validator(
        "deployment_name",
        "s3_region",
        "image",
    )
    @classmethod
    def strip_required_text(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if not cleaned:
            raise ValueError("value must not be empty")
        return cleaned

    @field_validator("example_request")
    @classmethod
    def validate_example_json(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is not None:
            validate_example_payload(value)
        return value

    @field_validator("deployment_name")
    @classmethod
    def normalize_deployment_name(cls, value: str) -> str:
        if not re.search(r"[a-zA-Z0-9]", value):
            raise ValueError("deployment_name must contain letters or numbers")
        normalized = re.sub(r"-+", "-", re.sub(r"[^a-z0-9-]+", "-", value.lower())).strip("-")
        return normalized[:63].strip("-") or "triton"

    @field_validator("s3_url")
    @classmethod
    def validate_s3_url(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            return ""
        if normalized.startswith("http://") or normalized.startswith("https://"):
            normalized = f"s3://{normalized}"
        if not normalized.startswith("s3://"):
            raise ValueError("s3_url must start with s3:// (or use http:// / https:// endpoint form)")
        return normalized.rstrip()

    @field_validator("model_name", "example_model_name", "dockerconfigjson", "repository_sync_image")
    @classmethod
    def normalize_optional_text(cls, value: str | None) -> str | None:
        cleaned = (value or "").strip()
        return cleaned or None

    @field_validator("s3_access_key", "s3_secret_key")
    @classmethod
    def normalize_credential_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("repository_prefix", "model_uri")
    @classmethod
    def normalize_profile_text(cls, value: str | None) -> str | None:
        return (value or "").strip() or None

    @field_validator("cpu", "cpu_limit")
    @classmethod
    def validate_cpu(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        quantity = value.strip()
        if not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]{1,3})?|\.[0-9]{1,3}|[0-9]+m)", quantity) or not re.search(
            "[1-9]", quantity
        ):
            raise ValueError("Enter a positive CPU amount such as 0.5 or 500m")
        return quantity

    @field_validator("memory", "memory_limit", mode="before")
    @classmethod
    def normalize_memory_quantity(cls, value: Any) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        if not cleaned:
            return None
        numeric = re.fullmatch(r"([1-9][0-9]*)", cleaned)
        if numeric:
            return f"{numeric.group(1)}Gi"
        with_unit = re.fullmatch(r"([1-9][0-9]*)\s*([gG]i?)", cleaned)
        if with_unit:
            return f"{with_unit.group(1)}Gi"
        if re.fullmatch(r"[1-9][0-9]*Mi", cleaned):
            return cleaned
        if re.fullmatch(r"[1-9][0-9]*Gi", cleaned):
            return cleaned
        raise ValueError("memory must be a positive Gi number, for example 16 or 16Gi")

    @field_validator("s3_ca_certificate")
    @classmethod
    def normalize_optional_certificate(cls, value: str | None) -> str | None:
        cleaned = (value or "").strip()
        return cleaned or None

    @field_validator("requirements_txt")
    @classmethod
    def normalize_requirements_txt(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        error = _validate_requirements_txt(cleaned)
        if error:
            raise ValueError(error)
        return cleaned

def _validate_requirements_txt(value: str) -> str:
    for index, raw_line in enumerate(value.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        error = _validate_requirement_line(line)
        if error:
            return f"Line {index}: {error}"
    return ""


def _validate_requirement_line(line: str) -> str:
    try:
        requirement_arguments(line)
    except ValueError as exc:
        return str(exc)
    return ""


def requirement_arguments(line: str) -> list[str]:
    """Validate one package requirement or a remote, package-specific wheel source."""
    requirement = line.split(" #", 1)[0].strip()
    if not requirement.startswith("-"):
        Requirement(requirement)
        return [requirement]
    parts = shlex.split(requirement)
    if len(parts) == 1:
        if parts[0].startswith("--find-links="):
            parts = ["--find-links", parts[0].split("=", 1)[1]]
        elif parts[0].startswith("-f"):
            parts = ["-f", parts[0][2:]]
    if len(parts) != 2 or parts[0] not in {"--find-links", "-f"}:
        raise ValueError("Only package requirements and HTTP(S) --find-links sources are supported")
    location = urlsplit(parts[1])
    if (
        location.scheme not in {"http", "https"}
        or not location.netloc
        or any(character.isspace() for character in parts[1])
    ):
        raise ValueError("Wheel sources must be HTTP(S) URLs")
    return ["--find-links", parts[1]]


class DeploymentResponse(SQLModel):
    """Accepted creation, with compatible resource references and durable status."""

    lineage: ControlLineage | None = None
    instance_id: int
    namespace: str
    deployment_name: str
    service_name: str
    secret_name: str
    image: str
    s3_url: str
    applied_resources: List[str]
    operation_id: Optional[str] = None
    status_url: Optional[str] = None
    operation_state: Optional[str] = None
    external_url: Optional[str] = None


class DeploymentDeleteResponse(SQLModel):
    """Response after deleting a Kubernetes-managed Triton deployment."""

    status: str
    message: str
    namespace: str
