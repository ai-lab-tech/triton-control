"""Schemas for per-user Kubernetes Development workspaces."""

from __future__ import annotations

import re
from typing import List, Literal, Optional
from uuid import UUID

from packaging.version import InvalidVersion, Version
from pydantic import field_validator
from sqlmodel import SQLModel


class CreateCodeServerRequest(SQLModel):
    """Request body for creating the caller's Development workspace."""

    name: str = "workspace"
    image: str = "nvcr.io/nvidia/tritonserver:26.06-py3"
    theme: Literal[
        "Default Dark+",
        "Default Light+",
        "Quiet Light",
        "Monokai",
        "Solarized Dark",
    ] = "Default Dark+"
    storage_size: str = "20Gi"
    cpu: Optional[str] = None
    cpu_limit: Optional[str] = None
    memory: Optional[str] = None
    memory_limit: Optional[str] = None
    gpu_count: Optional[int] = None
    dockerconfigjson: Optional[str] = None
    image_has_code_server: bool = False
    install_hf_builder: bool = True
    install_mlflow: bool = True
    mlflow_version: Optional[str] = None
    mlflow_triton_control_version: Optional[str] = None

    @field_validator("mlflow_version", "mlflow_triton_control_version")
    @classmethod
    def normalize_package_version(cls, value: str | None) -> str | None:
        if not value or not value.strip():
            return None
        try:
            return str(Version(value.strip()))
        except InvalidVersion as exc:
            raise ValueError("Enter an exact Python package version") from exc

    @field_validator("name", "image", "storage_size")
    @classmethod
    def strip_required_text(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if not cleaned:
            raise ValueError("value must not be empty")
        return cleaned

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        if not re.search(r"[a-zA-Z0-9]", value):
            raise ValueError("name must contain letters or numbers")
        normalized = re.sub(r"-+", "-", re.sub(r"[^a-z0-9-]+", "-", value.lower())).strip("-")
        return normalized[:40].strip("-") or "workspace"

    @field_validator("dockerconfigjson", "cpu", "cpu_limit", "memory", "memory_limit")
    @classmethod
    def normalize_optional_text(cls, value: str | None) -> str | None:
        cleaned = (value or "").strip()
        return cleaned or None


class CodeServerDTO(SQLModel):
    """Returned Development workspace owned by the authenticated user."""

    id: int
    name: str
    namespace: str
    statefulset_name: str
    service_name: str
    image: str
    url: str
    status: str
    status_message: str
    applied_resources: List[str]
    task_title: str | None = None
    storage_size: str | None = None


class CodeServerDeleteResponse(SQLModel):
    """Response after deleting a Development workload record."""

    task_id: UUID | None = None

    status: str
    message: str
    namespace: str


class CodeServerDeploymentNavigationRequest(SQLModel):
    """Handoff request after a Development extension created a deployment."""

    instance_id: int


class CodeServerDeploymentNavigationResponse(SQLModel):
    """One-shot pending deployment navigation target for the current user."""

    instance_id: Optional[int] = None
