"""Public requests contain catalog references only."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.capacity import COMMUNITY_MAX_COPIES
from app.schemas.lineage import Digest
from app.schemas.model_names import TritonModelName
from app.schemas.serving_metadata import Name


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateTarget(Strict):
    name: Name
    namespace: Name
    catalog: Name
    digest: Digest
    users: list[Annotated[int, Field(gt=0, strict=True)]] = Field(default_factory=list, max_length=1000)
    replicas: int = Field(default=1, ge=1, le=COMMUNITY_MAX_COPIES, strict=True)


class ManageTarget(Strict):
    name: Name
    revision: int = Field(ge=0, strict=True)
    token: str
    action: Literal["access", "rebind", "scale", "stop", "delete"]
    replicas: int | None = Field(default=None, ge=1, le=COMMUNITY_MAX_COPIES, strict=True)
    users: list[Annotated[int, Field(gt=0, strict=True)]] | None = Field(default=None, max_length=1000)


class ServeRelease(Strict):
    accept_breaking_change: bool = Field(default=False, strict=True)
    name: Name
    digest: Digest
    revision: int = Field(ge=0, strict=True)


class ModelPin(Strict):
    name: TritonModelName
    versions: list[str]
    digest: Digest
    release: str


class RevisionModels(Strict):
    revision: int
    models: list[ModelPin]


class ModelChange(Strict):
    name: Name
    revision: int = Field(ge=0, strict=True)
    releases: list[Digest] = Field(default_factory=list, max_length=32)
    remove: list[TritonModelName] = Field(default_factory=list, max_length=100)
    restore: int | None = Field(default=None, gt=0, strict=True)
    strategy: Literal["keep", "pause"] = "keep"


class ModelDifference(Strict):
    name: str
    before: list[str]
    after: list[str]
    action: Literal["Add", "Update", "Keep", "Remove"]
    impact: str


class ModelPreview(Strict):
    token: Digest
    image: str
    changes: list[ModelDifference]
    continuing: int
    extra_replicas: int
    resources: str
    warnings: list[str]
    breaking: bool


class ConfirmModels(Strict):
    change: ModelChange
    token: Digest
    confirm_removal: bool = Field(default=False, strict=True)
    accept_interruption: bool = Field(default=False, strict=True)
    accept_breaking_change: bool = Field(default=False, strict=True)


class TargetStatus(Strict):
    can_stop: bool = False
    can_manage_access: bool = False
    active_models: list[ModelPin] = Field(default_factory=list)
    requested_models: list[ModelPin] = Field(default_factory=list)
    retained: list[RevisionModels] = Field(default_factory=list)
    shared: bool = False
    governed: bool = False
    can_view_releases: bool = False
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
    group_name: str | None = None
    replicas: int
    cpu_request: str | None = None
    memory_request: str | None = None
    gpu_request: int | None = None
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
