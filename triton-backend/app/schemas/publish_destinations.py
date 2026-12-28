"""Development-side publication contracts. Writer secrets are input-only."""

from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from typing_extensions import Self

from app.schemas.certificates import validate_ca_certificate
from app.schemas.lineage import Digest, FileEntry
from app.schemas.serving_metadata import GitRef, Image, Name, Path, Resources, Uri


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


Label = Annotated[str, Field(min_length=1, max_length=100)]
Bucket = Annotated[str, Field(min_length=3, max_length=63, pattern=r"^[a-z0-9][a-z0-9.-]*[a-z0-9]$")]


class WriterConnection(Contract):
    name: Label
    kind: Literal["s3", "github", "gitlab"]
    endpoint: Uri
    region: str = Field(default="us-east-1", pattern=r"^[a-z0-9-]{1,63}$")
    addressing: Literal["auto", "path", "virtual"] = "auto"
    ca_pem: str = Field(default="", max_length=65536)
    workload_identity: bool = False

    @field_validator("ca_pem")
    @classmethod
    def public_certificates_only(cls, value: str) -> str:
        return validate_ca_certificate(value)

    @model_validator(mode="after")
    def check_endpoint(self) -> Self:
        parts = urlsplit(self.endpoint)
        if parts.scheme != "https":
            raise ValueError("A credential-free HTTPS endpoint is required")
        if self.kind == "s3" and parts.path.strip("/"):
            raise ValueError("Use the S3 service endpoint")
        segments = parts.path.strip("/").split("/")
        if self.kind == "github" and len(segments) != 2:
            raise ValueError("Use the GitHub repository URL with an owner and repository name")
        if self.kind != "s3" and (len(segments) < 2 or not all(segments) or self.workload_identity):
            raise ValueError("Select an HTTPS repository and Git credential")
        return self


class ConnectionDetails(WriterConnection):
    id: UUID
    publish_destinations: list[str] = Field(default_factory=list)


class WriterOptions(Contract):
    connections: list[ConnectionDetails]
    identity_endpoint: str | None


class PublishCredentials(Contract):
    access_key: SecretStr = Field(default=SecretStr(""), max_length=1024)
    secret: SecretStr = Field(default=SecretStr(""), max_length=16384)


class NewConnection(WriterConnection):
    credentials: PublishCredentials = Field(default_factory=PublishCredentials)


class GitRepository(NewConnection):
    kind: Literal["github", "gitlab"]


class StorageFolder(Contract):
    bucket: Bucket
    prefix: Path | Literal[""] = ""


class DestinationInput(Contract):
    materializer_image: Image | None = None
    serving_resources: Resources | None = None
    model_storage_binding: Name = "production-models"
    registry_binding: Name = "serving-registry"
    require_s3_versioning: bool = True
    target_name: Name | None = None
    name: Label
    team_id: UUID
    model_connection: UUID | int
    metadata_connection: UUID | int | GitRepository
    models: StorageFolder
    metadata: StorageFolder | None = None
    branch: GitRef | None = None


class Destination(DestinationInput):
    # Only emit an override when the release pointer differs from the endpoint.
    pointer_name: Name | None = Field(default=None, exclude_if=lambda value: value is None)
    id: UUID
    model_connection: UUID | int
    metadata_connection: UUID | int

    @property
    def publication_target(self) -> str | None:
        return self.pointer_name or self.target_name


class GitProfileUpdate(Contract):
    name: Label
    ca_pem: str = Field(default="", max_length=65536)

    @field_validator("ca_pem")
    @classmethod
    def validate_ca(cls, value: str) -> str:
        return validate_ca_certificate(value)


class ProbeResult(Contract):
    branch: GitRef | None = None


class PublishSelection(Contract):
    destination_id: UUID


class DestinationCheck(Contract):
    destination_id: UUID
    checked_at: datetime
    ok: bool
    detail: str = ""


class Choices(Contract):
    checks: list[DestinationCheck] = Field(default_factory=list)
    destinations: list[Destination]
    selected: UUID | None = None
    can_manage: bool


class FolderPreflight(Contract):
    serving_resources: Resources | None = None
    destination_revision: Digest
    image: Image
    runtime_version: str | None = Field(default=None, max_length=128)


class FolderPublish(FolderPreflight):
    files: list[FileEntry] = Field(min_length=1, max_length=10000)


class WorkspacePublish(Contract):
    transfer_from_candidate: bool = False
    serving_resources: Resources | None = None
    identity: Digest
    attempt: str | None = Field(default=None, min_length=1, max_length=64)
    destination_revision: Digest


class Preview(Contract):
    destination_revision: Digest | None = None
    target: Name | None = None
    model_location: str
    metadata_location: str
    ref: str | None
    startup_args: list[str]


class PublicationPlan(Contract):
    destination: Destination
    model_writer: WriterConnection
    metadata_writer: WriterConnection

class ProductionImage(Contract):
    image: Image
    label: str
    source: Literal["Workspace", "Task build"]


class PublicationResult(Contract):
    request: Digest
    release_link: str
    validation: str
    destination: str
    version: str


class MultipartUpload(Contract):
    part_size: int
    part_urls: list[str]
    complete_url: str
    abort_url: str


class SingleFileUpload(FileEntry):
    url: str


class MultipartFileUpload(FileEntry):
    multipart: MultipartUpload


class PreparedUploads(Contract):
    uploads: list[SingleFileUpload | MultipartFileUpload]
    ca_pem: str
