"""Versioned explicit handoff contracts. No storage or authorization I/O."""

import re
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, StrictBool, field_validator, model_validator

from app.schemas.control_lineage import ControlLineage
from app.schemas.lineage import Digest, FileEntry, ModelPage, Origin, Snapshot, TrainingSummary
from app.schemas.preparation import Request, TaskDTO
from app.schemas.serving_metadata import StartupModel


class S3Input(Request):
    kind: Literal["s3"] = "s3"
    profile_id: int = Field(strict=True, ge=1)
    path: str = Field(min_length=1, max_length=1024, pattern=r"^[^\x00-\x1f]+$")
    version_id: str | None = Field(default=None, min_length=1, max_length=1024)
    expected_digest: Digest | None = None


class S3RepositoryInput(Request):
    kind: Literal["s3_repository"]
    profile_id: int = Field(strict=True, ge=1)
    path: str = Field(min_length=1, max_length=1024, pattern=r"^[^\x00-\x1f]+$")

    model: StartupModel | None = Field(default=None, exclude_if=lambda value: value is None)

    additional_model: StartupModel | None = Field(default=None, exclude_if=lambda value: value is None)

    additional_models: tuple[StartupModel, ...] = Field(default=(), exclude_if=lambda value: not value)

    @property
    def companions(self) -> tuple[StartupModel, ...]:
        return (self.additional_model,) if self.additional_model else self.additional_models

    @model_validator(mode="after")
    def distinct_models(self) -> "S3RepositoryInput":
        if self.additional_model and self.additional_models:
            raise ValueError("Use only one additional model selector.")
        if self.companions:
            names = {item.name for item in self.companions}
            if not self.model or self.model.name in names or len(names) != len(self.companions):
                raise ValueError("Choose distinct models and include a primary model.")
        return self

    @field_validator("path")
    @classmethod
    def folder_path(cls, value: str) -> str:
        # One optional trailing slash is a folder spelling, not a different identity.
        value = value.removesuffix("/")
        if not value:
            raise ValueError("Select a repository folder within the profile")
        return value


class PreviousHandoff(Request):
    id: UUID
    title: str
    version: str
    created_at: datetime


class RepositoryHistory(Request):
    model: str
    versions: list[str]
    previous: list[PreviousHandoff]


class SourceCheck(Request):
    versioned: bool
    require_s3_versioning: bool
    repository: RepositoryHistory | None = None


class HandoffRequirements(Request):
    require_s3_versioning: StrictBool
    require_model_validation: StrictBool


class HandoffRequest(Request):
    require_s3_versioning: StrictBool | None = Field(default=None, exclude_if=lambda value: value is None)
    require_model_validation: StrictBool | None = Field(default=None, exclude_if=lambda value: value is None)
    schema_version: Literal[1] = 1
    origin: Origin
    new_model: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    breaking_api_change: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    previous_handoff_id: UUID | None = None
    revision: str = Field(min_length=1, max_length=256)
    title: str = Field(min_length=1, max_length=200)
    source: S3Input | S3RepositoryInput
    lineage: ControlLineage | None = None
    model_page: ModelPage | None = Field(default=None, exclude_if=lambda v: v is None)
    client_changes: str | None = Field(default=None, min_length=1, max_length=500, exclude_if=lambda v: v is None)
    dataset: S3Input | None = None
    baseline: S3Input | None = None
    expected_behavior: str | None = Field(default=None, min_length=1, max_length=8000)
    acceptance_criteria: str | None = Field(default=None, min_length=1, max_length=8000)


    @model_validator(mode="after")
    def lineage_origin(self) -> "HandoffRequest":
        if self.lineage and self.model_page:
            raise ValueError("Choose either an MLflow model or a public model page")
        if self.client_changes and not self.breaking_api_change:
            raise ValueError("Describe client changes only for a breaking API change")
        if self.new_model and (self.previous_handoff_id or self.lineage or self.breaking_api_change):
            raise ValueError("A new model cannot update a previous submission")
        if (self.breaking_api_change and not self.previous_handoff_id
                and not (self.lineage and self.lineage.previous_serving_model)):
            raise ValueError("Link the previous handoff for a breaking API change")
        if self.lineage and (self.origin != self.lineage.origin or not isinstance(self.source, S3RepositoryInput)):
            raise ValueError("MLflow handoffs require the logged-model origin and a repository source")
        return self


MANUAL_REVIEW = "human-review == 1"


def missing_evaluation_inputs(
    dataset: object | None, baseline: object | None,
    acceptance_criteria: str | None,
) -> list[str]:
    return [
        name for name, value in (
            ("evaluation_dataset", dataset), ("baseline", baseline),
            ("acceptance_criteria", acceptance_criteria),
        ) if value is None and not (name == "baseline" and acceptance_criteria == MANUAL_REVIEW)
    ]


class ResolvedInput(Request):
    source: S3Input
    bucket: str
    key: str
    endpoint: str
    version_id: str | None
    file: FileEntry


def passing_criterion(value: str | None) -> tuple[str, str, str] | None:
    match = re.fullmatch(
        r"([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)\s*(>=|<=|==)\s*(-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?)",
        (value or "").strip(),
    )
    if not match or len(match[3]) > 80:
        return None
    return match[1], {">=": "gte", "<=": "lte", "==": "eq"}[match[2]], match[3]


class EvaluationUpdate(Request):
    expected_revision: int = Field(ge=1)
    dataset: S3Input
    baseline: S3Input | None = None
    acceptance_criteria: str = Field(min_length=1, max_length=8000)
    expected_behavior: str | None = Field(default=None, max_length=8000)


class HandoffSubmissionPolicy(Request):
    versioning_optional: bool = False
    validation_optional: bool = False
    require_model_validation: bool = True
    require_s3_versioning: bool


class ResolvedRepository(Request):
    source: S3RepositoryInput
    bucket: str
    key: str
    endpoint: str
    files: list[ResolvedInput] = Field(min_length=1, max_length=998)


class HandoffReceipt(Request):
    training: TrainingSummary | None = None
    inferred_handoff_id: UUID | None = None
    api_target_id: UUID | None = None
    requirements: HandoffRequirements
    can_claim: bool = False
    can_open_workspace: bool = False
    can_update_test_data: bool = False
    schema_version: Literal[1] = 1
    id: UUID
    request_digest: Digest
    request: HandoffRequest
    source_snapshot: Snapshot
    source: ResolvedInput | ResolvedRepository
    dataset: ResolvedInput | None
    baseline: ResolvedInput | None
    task: TaskDTO
    created_at: datetime


class NotificationDTO(Request):
    id: UUID
    handoff_id: UUID
    created_at: datetime
    read_at: datetime | None
    message: Literal[
        "A model handoff is ready for engineering review.", "Engineering requested test data for your handoff."
    ] = "A model handoff is ready for engineering review."
