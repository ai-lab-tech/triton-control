"""Request and response contracts for task-linked serving version preparation."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.candidate_import import ModelInventory
from app.schemas.engineering_queue import ConversionSummary
from app.schemas.lineage import Origin


class VersionSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_export: UUID | None = None
    model: str = Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
    predecessor: Origin | None = None
    predecessor_export: UUID | None = None


class AssembleVersions(VersionSelection):
    current_export: UUID
    expected_revision: int = Field(ge=1)
    include_previous: bool
    version: str = Field(pattern=r"^[1-9][0-9]{0,18}$")
    triton_release: str = Field(pattern=r"^[0-9]{2}\.[0-9]{2}$")
    config: str = Field(min_length=1, max_length=1024**2)


class PredecessorChoice(BaseModel):
    origin: Origin
    digest: str
    models: list[ModelInventory]
    exports: list[ConversionSummary]


class ServingConfiguration(BaseModel):
    config: str


class RegisteredVersions(BaseModel):
    digest: str
    models: list[ModelInventory]
