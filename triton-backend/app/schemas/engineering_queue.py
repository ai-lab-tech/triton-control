"""Read models for the engineering queue; statuses keep their original meaning."""
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.lineage import TrainingSummary
from app.schemas.preparation import TaskDTO


class TaskSource(BaseModel):
    kind: str = "unavailable"
    location: str | None = None
    model_version: str | None = None
    revision: str | None = None
    models: list[str] = Field(default_factory=list)
    previous_handoff_id: UUID | None = None
    previous_label: str | None = None
    breaking_api_change: bool = False
    mlflow_model: str | None = None
    model_page: str | None = None
    client_changes: str | None = None
    training: TrainingSummary | None = None
    previous_training: TrainingSummary | None = None
    previous_mlflow_model: str | None = None
    handoff_id: UUID | None = None
    snapshot_id: UUID | None = None
    instance_id: int | None = None

class TaskActions(BaseModel):
    select_destination: bool = False
    add_test_data: bool = False
    claim: bool = False
    release: bool = False
    request_information: bool = False
    read_validation: bool = False
    submit_validation: bool = False
    open_workspace: bool = False
    workspace_blocked_reason: str | None = None

class QueueEntry(BaseModel):
    stage: str = "Queued"
    validation_status: str = ""
    validation_method: str = ""
    current_release_link: str | None = None
    submitted_by_me: bool = False
    assigned_to_me: bool = False
    engineer: bool = False
    can_edit_tests: bool = False
    task: TaskDTO
    source: TaskSource
    team_name: str
    submitter_name: str
    assignee_name: str | None
    actions: TaskActions
    test_data_needed: bool = False
    last_published_at: datetime | None = None

class CandidateModelSummary(BaseModel):
    name: str
    versions: list[str]


class CandidateSummary(BaseModel):
    models: list[CandidateModelSummary] = Field(default_factory=list)
    installation_id: str
    record_id: str
    candidate_digest: str
    created_at: datetime

class ConversionSummary(BaseModel):
    export_id: UUID
    directory: str
    status: str
    bucket: str | None = None
    prefix: str | None = None


class PublishedRelease(BaseModel):
    release_link: str
    destination: str
    validation: str | None = None


class CapturedFile(BaseModel):
    path: str
    size: int


class HandoffInputs(BaseModel):
    model_files: list[CapturedFile]
    dataset: CapturedFile | None
    baseline: CapturedFile | None
    acceptance_criteria: str | None
    invalid_criteria: bool
    manual_review: bool
    identical_files: bool
    test_inputs_provided: bool


class TaskOverview(QueueEntry):
    test_data_requested: bool = False
    handoff_inputs: HandoffInputs | None = None
    workspace_state: Literal["not_created", "created", "deleted"] = "not_created"
    last_test_state: str | None = None
    test_valid_until: str | None = None
    release_current: bool = True
    validation_required: bool = True
    versioning_required: bool | None = None
    published_release: PublishedRelease | None = None
    publish_destination: str | None = None
    conversions: list[ConversionSummary] = Field(default_factory=list)
    candidates: list[CandidateSummary] = Field(default_factory=list)
