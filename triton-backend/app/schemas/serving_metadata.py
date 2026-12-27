"""S08-A wire contracts. Pure validation; no fetching, credentials or approval."""

import re
from decimal import Decimal
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ModelWrapValidatorHandler,
    PrivateAttr,
    StrictBool,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic.alias_generators import to_camel
from typing_extensions import Self

from app.schemas.canonical import digest
from app.schemas.lineage import Digest, Identity, Origin, ReleaseHandoff, ReleaseLineageV1
from app.schemas.model_names import TritonModelName

API_VERSION = "serving.triton-control/v1alpha1"
Name = Annotated[str, Field(min_length=1, max_length=63, pattern=r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")]
Image = Annotated[
    str,
    Field(max_length=512, pattern=r"^[a-z0-9][a-z0-9.:-]*(/[a-z0-9][a-z0-9._-]*)+@sha256:[0-9a-f]{64}$"),
]
Count = Annotated[int, Field(strict=True, ge=0, le=1_000_000)]
PositiveCount = Annotated[int, Field(strict=True, ge=1, le=1_000_000)]
RelativePath = Annotated[str, Field(min_length=1, max_length=1024, pattern=r"^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*$")]


def safe_path(value: str) -> str:
    if any(part in {".", ".."} for part in value.split("/")):
        raise ValueError("Relative path contains traversal")
    return value


Path = Annotated[RelativePath, AfterValidator(safe_path)]


def safe_uri(value: str) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"s3", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or "%" in value
        or "\\" in value
        or any(c.isspace() or ord(c) < 32 or ord(c) > 126 for c in value)
        or any(part in {".", ".."} for part in parsed.path.split("/"))
        or "//" in parsed.path
    ):
        raise ValueError("Expected a credential-free S3 or HTTPS URI")
    if parsed.port is not None and parsed.scheme == "s3":
        raise ValueError("S3 URI must not specify a port")
    if parsed.scheme == "s3" and not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", parsed.netloc):
        raise ValueError("Invalid S3 bucket")
    return value


Uri = Annotated[
    str,
    Field(min_length=1, max_length=2048, pattern=r"^(s3|https)://[A-Za-z0-9][A-Za-z0-9./:_-]*$"),
    AfterValidator(safe_uri),
]
Cpu = Annotated[str, Field(max_length=20, pattern=r"^((0|[1-9][0-9]*)(\.[0-9]{1,3})?|[1-9][0-9]*m)$")]
Memory = Annotated[str, Field(max_length=24, pattern=r"^[1-9][0-9]*(Ki|Mi|Gi|Ti|k|M|G|T)?$")]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, alias_generator=to_camel)


class Metadata(Contract):
    name: Name


class PublishedMetadata(Metadata):
    endpoint_name: Name | None = Field(default=None, exclude_if=lambda value: value is None)


class ReleaseMetadata(PublishedMetadata):
    release: Name


class Reference(Contract):
    uri: Uri | Path
    digest: Digest


class Repository(Contract):
    uri: Uri
    inventory_digest: Digest
    prepared_inventory_digest: Digest
    materializer_image: Image | None = None

    @model_validator(mode="after")
    def materializer_required(self) -> Self:
        if self.inventory_digest != self.prepared_inventory_digest and self.materializer_image is None:
            raise ValueError("Different prepared inventory requires a pinned materializer")
        return self


class DirectRepository(Contract):
    uri: Uri
    inventory_digest: Digest
    materializer_image: Image | None = None


class StartupModel(Contract):
    name: TritonModelName
    versions: tuple[Annotated[str, Field(max_length=19, pattern=r"^[1-9][0-9]*$")], ...] = Field(
        min_length=1, max_length=100
    )

    @model_validator(mode="after")
    def unique_versions(self) -> Self:
        if len(set(self.versions)) != len(self.versions):
            raise ValueError("Duplicate model version")
        return self


class Quantities(Contract):
    cpu: Cpu
    memory: Memory


def cpu_value(value: str) -> Decimal:
    return Decimal(value[:-1]) / 1000 if value.endswith("m") else Decimal(value)


def memory_value(value: str) -> int:
    match = re.fullmatch(r"([0-9]+)(Ki|Mi|Gi|Ti|k|M|G|T)?", value)
    if match is None:
        raise ValueError("Invalid memory quantity")
    suffix = match[2] or ""
    multipliers = {
        "": 1,
        "k": 1000,
        "M": 1000**2,
        "G": 1000**3,
        "T": 1000**4,
        "Ki": 1024,
        "Mi": 1024**2,
        "Gi": 1024**3,
        "Ti": 1024**4,
    }
    return int(match[1]) * multipliers[suffix]


class Resources(Contract):
    requests: Quantities
    limits: Quantities
    gpu_count: Count

    @model_validator(mode="after")
    def valid_quantities(self) -> Self:
        if not 0 < cpu_value(self.requests.cpu) <= cpu_value(self.limits.cpu):
            raise ValueError("CPU requests must be positive and no greater than limits")
        if memory_value(self.requests.memory) > memory_value(self.limits.memory):
            raise ValueError("Memory requests exceed limits")
        return self


class ArtifactSubjects(Contract):
    image: Digest
    inventory_digest: Digest
    prepared_inventory_digest: Digest
    materializer_image: Digest | None = None
    source_code: Digest | None = None
    validation_input: Digest | None = None


class Evidence(Reference):
    subjects: ArtifactSubjects


class NotTested(Contract):
    status: Literal["not_tested"]


class ReleaseSpec(Contract):
    model_config = ConfigDict(json_schema_extra={
        "if": {"required": ["repositoryAccess"], "properties": {"repositoryAccess": {"const": "direct-s3"}}},
        "else": {"properties": {"repository": {"required": ["preparedInventoryDigest"]}}},
    })

    repository_access: Literal["direct-s3"] | None = Field(default=None, exclude_if=lambda value: value is None)
    image: Image
    repository: Repository
    models: tuple[StartupModel, ...] = Field(min_length=1, max_length=100)
    resources_per_replica: Resources | None
    lineage: ReleaseLineageV1 | None = Field(default=None, exclude_if=lambda value: value is None)
    lineage_manifest: Reference
    validation: Evidence | NotTested
    security: Evidence | None = None

    @field_validator("repository", mode="before", json_schema_input_type=Repository | DirectRepository)
    @classmethod
    def direct_inventory(cls, value: object, info: ValidationInfo) -> object:
        if isinstance(value, dict) and info.data.get("repository_access") == "direct-s3":
            return {"preparedInventoryDigest": value.get("inventoryDigest"), **value}
        return value

    @model_validator(mode="after")
    def consistent_subjects(self) -> Self:
        if len({model.name for model in self.models}) != len(self.models):
            raise ValueError("Duplicate startup model")
        if self.lineage and self.lineage.runtime_image != self.image:
            raise ValueError("Lineage runtime differs from release image")
        if self.lineage and self.lineage.origin == self.lineage.replaces_release:
            raise ValueError("Release cannot replace itself")
        if isinstance(self.validation, Evidence) and self.resources_per_replica is None:
            raise ValueError("Validated releases require tested resource settings")
        repository = self.repository
        if (self.repository_access == "direct-s3"
                and repository.inventory_digest != repository.prepared_inventory_digest):
            raise ValueError("Direct S3 requires identical source and prepared inventories")
        for evidence in (self.validation, self.security):
            if not isinstance(evidence, Evidence):
                continue
            subjects = evidence.subjects
            materializer = repository.materializer_image
            if (
                subjects.image != self.image.split("@", 1)[1]
                or subjects.inventory_digest != repository.inventory_digest
                or subjects.prepared_inventory_digest != repository.prepared_inventory_digest
                or subjects.materializer_image != (materializer.split("@", 1)[1] if materializer else None)
            ):
                raise ValueError("Evidence subjects differ from release artifacts")
        return self


class PublishedRepository(Contract):
    uri: Annotated[Uri, Field(pattern=r"^s3://.+/models/[0-9a-f]{64}/$")]
    materializer_image: Image | None = None


class PublishedSettings(Contract):
    image: Image
    models: tuple[StartupModel, ...] = Field(min_length=1, max_length=100)
    resources_per_replica: Resources
    repository: PublishedRepository
    repository_access: Literal["direct-s3"] | None = None
    validation: Evidence | NotTested
    security: Evidence | None = None


class ReleaseIntegrity(Contract):
    release_id: Name
    lineage_file_checksum: Digest
    prepared_model_files_checksum: Digest | None = None
    notes: tuple[str, ...] = (
        "The last folder in spec.repository.uri is the model files checksum from paths, sizes and file checksums.",
        "In the lineage file, candidate_digest covers the model files checksum, origin and preparation history.",
        "Workspace releases calculate advanced.releaseId from the task, selection, destination and release name.",
        "advanced.lineageFileChecksum is the SHA-256 checksum of the lineage file.",
    )

    @field_validator("notes")
    @classmethod
    def check_notes(cls, notes: tuple[str, ...]) -> tuple[str, ...]:
        if notes != cls.model_fields["notes"].default:
            raise ValueError("Unexpected release notes")
        return notes


class EmbeddedLineage(Contract):
    handoff: ReleaseHandoff | None = Field(default=None, exclude_if=lambda value: value is None)
    schema_version: Literal[1]
    task_id: UUID
    source_installation_id: Identity | None = None
    candidate_record_id: Identity
    candidate_checksum: Digest
    previous_release: Origin | None = None

    def expand(self, release_id: str, image: str) -> ReleaseLineageV1:
        installation = self.source_installation_id or f"workspace-{self.task_id}"
        return ReleaseLineageV1(
            schema_version=self.schema_version,
            task_id=self.task_id if self.source_installation_id else None,
            origin=Origin(installation_id=installation, record_id=release_id),
            candidate=Origin(installation_id=installation, record_id=self.candidate_record_id),
            candidate_digest=self.candidate_checksum,
            runtime_image=image,
            handoff=self.handoff,
            replaces_release=self.previous_release,
        )

    @classmethod
    def from_record(cls, record: ReleaseLineageV1) -> Self:
        source = record.candidate.installation_id
        task = record.task_id
        if task is None:
            prefix, separator, identifier = source.partition("-")
            if prefix != "workspace" or not separator:
                raise ValueError("Missing publishing task ID")
            task = UUID(identifier)
        return cls.model_validate({
            "schemaVersion": record.schema_version,
            "taskId": task,
            "sourceInstallationId": source if record.task_id else None,
            "candidateRecordId": record.candidate.record_id,
            "candidateChecksum": record.candidate_digest,
            "handoff": record.handoff,
            "previousRelease": record.replaces_release,
        })


class WorkspaceIntegrity(Contract):
    release_id: Name
    lineage_checksum: Digest
    lineage: EmbeddedLineage
    prepared_model_files_checksum: Digest | None = None
    notes: tuple[str, ...] = (
        "The last folder in spec.repository.uri is the model files checksum from paths, sizes and file checksums.",
        "candidateChecksum covers the model files checksum, origin and preparation history.",
        "releaseId comes from the task, selection, destination and release name.",
        "lineageChecksum covers the full history record, including releaseId and spec.image.",
    )

    @field_validator("notes")
    @classmethod
    def check_notes(cls, notes: tuple[str, ...]) -> tuple[str, ...]:
        if notes != cls.model_fields["notes"].default:
            raise ValueError("Unexpected release notes")
        return notes


class PublishedRelease(Contract):
    """Human-readable publication format. Keep integrity fields together in the same file."""

    api_version: Literal["serving.triton-control/v1alpha1"]
    kind: Literal["ServingRelease"]
    metadata: PublishedMetadata
    spec: PublishedSettings
    advanced: WorkspaceIntegrity | ReleaseIntegrity

    def expanded(self) -> dict[str, object]:
        data = self.model_dump(mode="json", by_alias=True, exclude_none=True)
        details = data.pop("advanced")
        data["metadata"]["release"] = details.pop("releaseId")
        if isinstance(self.advanced, WorkspaceIntegrity):
            lineage = self.advanced.lineage_checksum
        else:
            lineage = self.advanced.lineage_file_checksum
        spec = data["spec"]
        spec["lineageManifest"] = {"uri": f"artifact-{lineage[7:]}.json", "digest": lineage}
        inventory = "sha256:" + self.spec.repository.uri.rstrip("/").rsplit("/", 1)[1]
        spec["repository"]["inventoryDigest"] = inventory
        spec["repository"]["preparedInventoryDigest"] = details.get("preparedModelFilesChecksum", inventory)
        return data


class ServingRelease(Contract):
    api_version: Literal["serving.triton-control/v1alpha1"]
    kind: Literal["ServingRelease"]
    metadata: ReleaseMetadata
    spec: ReleaseSpec

    # Keep the canonical digest and target pins identical for equivalent wire formats.
    _embedded_lineage: ReleaseLineageV1 | None = PrivateAttr(default=None)

    @property
    def embedded_lineage(self) -> ReleaseLineageV1 | None:
        return self._embedded_lineage

    @model_validator(mode="wrap")
    @classmethod
    def expand_publication(cls, value: object, handler: ModelWrapValidatorHandler[Self]) -> Self:
        if not isinstance(value, dict) or "advanced" not in value:
            return handler(value)
        publication = PublishedRelease.model_validate(value)
        release = handler(publication.expanded())
        details = publication.advanced
        if isinstance(details, WorkspaceIntegrity):
            record = details.lineage.expand(details.release_id, release.spec.image)
            if digest(record.model_dump(mode="json")) != details.lineage_checksum:
                raise ValueError("Embedded lineage checksum mismatch")
            if record.origin == record.replaces_release:
                raise ValueError("Release cannot replace itself")
            release._embedded_lineage = record
        return release

    def publication_bytes(self, lineage: ReleaseLineageV1 | None = None) -> bytes:
        """Serialize public fields while preserving the original canonical identity."""
        data = self.model_dump(mode="json", by_alias=True, exclude_none=True)
        spec = data["spec"]
        ref = spec.pop("lineageManifest")
        if ref["uri"] != "artifact-" + ref["digest"][7:] + ".json" or self.spec.lineage:
            raise ValueError("Expected a published lineage artifact")
        repository = spec["repository"]
        details = {"releaseId": data["metadata"].pop("release")}
        record = lineage or self.embedded_lineage
        if record:
            embedded = EmbeddedLineage.from_record(record)
            if (embedded.expand(self.metadata.release, self.spec.image) != record
                    or digest(record.model_dump(mode="json")) != ref["digest"]):
                raise ValueError("Cannot represent the supplied lineage without loss")
            details["lineageChecksum"] = ref["digest"]
            details["lineage"] = embedded.model_dump(mode="json", by_alias=True, exclude_none=True)
        else:
            details["lineageFileChecksum"] = ref["digest"]
        inventory = repository.pop("inventoryDigest")
        if not repository["uri"].endswith("/models/" + inventory[7:] + "/"):
            raise ValueError("Published S3 path differs from model inventory")
        prepared = repository.pop("preparedInventoryDigest")
        if prepared != inventory:
            details["preparedModelFilesChecksum"] = prepared
        data["advanced"] = details
        published = PublishedRelease.model_validate(data)
        return published.model_dump_json(by_alias=True, exclude_none=True, indent=2).encode()


class Credentials(Contract):
    model_storage: Name
    image_registry: Name


class Rollout(Contract):
    max_surge: Count
    max_unavailable: Count


class TargetSpec(Contract):
    release: Reference
    replicas: PositiveCount
    capacity_owner: Literal["source"] = "source"
    credentials: Credentials
    rollout: Rollout

    @model_validator(mode="after")
    def valid_rollout(self) -> Self:
        if self.rollout.max_surge + self.rollout.max_unavailable == 0:
            raise ValueError("Rollout must allow progress")
        if self.rollout.max_unavailable > self.replicas:
            raise ValueError("Unavailable replicas exceed target replicas")
        return self


class ServingTarget(Contract):
    api_version: Literal["serving.triton-control/v1alpha1"]
    kind: Literal["ServingTarget"]
    metadata: Metadata
    spec: TargetSpec


def safe_git_ref(value: str) -> str:
    if ".." in value or "//" in value or value.endswith(("/", ".", ".lock")):
        raise ValueError("Invalid Git ref")
    return value


GitRef = Annotated[str, Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9][A-Za-z0-9/_.-]*$"),
                   AfterValidator(safe_git_ref)]


class GitLocation(Contract):
    type: Literal["git"]
    repository: Uri
    ref: GitRef
    path: Path

    @model_validator(mode="after")
    def git_location(self) -> Self:
        if not self.repository.startswith("https://"):
            raise ValueError("Git repositories require HTTPS")
        return self


class S3Location(Contract):
    type: Literal["s3"]
    bucket: Annotated[str, Field(min_length=3, max_length=63, pattern=r"^[a-z0-9][a-z0-9.-]*[a-z0-9]$")]
    key: Path


class ApprovalPolicy(Contract):
    mode: Literal["manual", "independently-approved"] = "manual"


class SourceSpec(Contract):
    location: Annotated[GitLocation | S3Location, Field(discriminator="type")]
    read_credential: Name
    allowed_targets: tuple[Name, ...] = Field(min_length=1, max_length=1000)
    interval_seconds: Annotated[int, Field(strict=True, ge=1, le=2_592_000)] = 86400
    approval: ApprovalPolicy = Field(default_factory=ApprovalPolicy)
    enabled: StrictBool = False

    @model_validator(mode="after")
    def unique_targets(self) -> Self:
        if len(set(self.allowed_targets)) != len(self.allowed_targets):
            raise ValueError("Duplicate target")
        return self


class MetadataSource(Contract):
    api_version: Literal["serving.triton-control/v1alpha1"]
    kind: Literal["MetadataSource"]
    metadata: Metadata
    spec: SourceSpec


Document = ServingRelease | ServingTarget | MetadataSource
DOCUMENT_MODELS: dict[str, type[ServingRelease] | type[ServingTarget] | type[MetadataSource]] = {
    "ServingRelease": ServingRelease,
    "ServingTarget": ServingTarget,
    "MetadataSource": MetadataSource,
}
