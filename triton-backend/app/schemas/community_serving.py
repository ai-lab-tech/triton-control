"""Public requests contain catalog references only."""

from typing import Annotated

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


class ServeRelease(Strict):
    name: Name
    digest: Digest
    revision: int = Field(ge=0, strict=True)


class TargetStatus(Strict):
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
    writable: bool
    source: str
    repository: str
    storage: str
    registry: str | None
