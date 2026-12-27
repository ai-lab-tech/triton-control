"""Public requests contain catalog references only."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.lineage import Digest
from app.schemas.serving_metadata import Name


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateTarget(Strict):
    name: Name
    namespace: Name
    catalog: Name
    digest: Digest
    users: list[Annotated[int, Field(gt=0, strict=True)]] = Field(default_factory=list, max_length=1000)
    replicas: int = Field(default=1, ge=1, le=32, strict=True)


class ManageTarget(Strict):
    name: Name
    revision: int = Field(ge=0, strict=True)
    token: str
    action: Literal["access", "rebind", "scale", "stop", "delete"]
    replicas: int | None = Field(default=None, ge=1, le=32, strict=True)
    users: list[Annotated[int, Field(gt=0, strict=True)]] | None = Field(default=None, max_length=1000)


class ServeRelease(Strict):
    approve_deployment: bool = Field(default=False, strict=True)
    accept_breaking_change: bool = Field(default=False, strict=True)
    name: Name
    digest: Digest
    revision: int = Field(ge=0, strict=True)


class TargetStatus(Strict):
    can_manage_access: bool = False
    peer_review: bool = False
    governed: bool = False
    created_at: datetime | None = None
    token: str | None = None
    users: list[int] | None = None
    rotations: list[str] | None = None
    models: list[str] = Field(default_factory=list)
    release_id: str | None = None
    limits: str | None = None
    memory_floor: str | None = None
    name: str
    namespace: str
    catalog: str
    replicas: int
    revision: int
    applied: int
    phase: str
    detail: str
    ready: int
    preparing: int
    active: str | None
    requested: str | None
    endpoint: str | None
    history: list[str]
    breaking_paths: dict[str, list[str]] = Field(default_factory=dict)
    blocked_releases: list[str] = Field(default_factory=list)
    breaking_releases: list[str] = Field(default_factory=list)
    writable: bool
    source: str
    repository: str
    storage: str
    registry: str | None
