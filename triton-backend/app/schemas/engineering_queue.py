"""Read models for the engineering queue; statuses keep their original meaning."""
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.preparation import TaskDTO


class TaskSource(BaseModel):
    kind: str = "unavailable"
    revision: str | None = None
    models: list[str] = Field(default_factory=list)
    object_key: str | None = None
    selected_versions: dict[str, list[str]] = Field(default_factory=dict)
    mlflow_model_uri: str | None = None
    handoff_id: UUID | None = None
    snapshot_id: UUID | None = None
    instance_id: int | None = None

class TaskActions(BaseModel):
    select_destination: bool = False
    claim: bool = False
    release: bool = False
    request_information: bool = False
    read_validation: bool = False
    submit_validation: bool = False
    open_workspace: bool = False

class QueueEntry(BaseModel):
    task: TaskDTO
    source: TaskSource
    team_name: str
    submitter_name: str
    assignee_name: str | None
    actions: TaskActions

class CandidateSummary(BaseModel):
    installation_id: str
    record_id: str
    candidate_digest: str
    models: dict[str, list[str]] = Field(default_factory=dict)
    previous_serving_candidate: str | None = None
    created_at: datetime

class ConversionSummary(BaseModel):
    export_id: UUID
    directory: str
    status: str
    bucket: str | None = None
    prefix: str | None = None


class TaskOverview(QueueEntry):
    publish_destination: str | None = None
    conversions: list[ConversionSummary] = Field(default_factory=list)
    candidates: list[CandidateSummary] = Field(default_factory=list)
