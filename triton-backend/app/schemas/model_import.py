"""Inputs for manual, read-only production imports."""

from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from typing_extensions import Self

from app.schemas.community_serving import TargetStatus
from app.schemas.lineage import Digest, ReleaseLineageV1
from app.schemas.serving_metadata import Name, Path, S3Location, ServingRelease, safe_uri


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ImportBinding(Strict):
    name: Name
    target: Name
    provider: Literal["git", "s3", "registry"]
    endpoint: str = Field(max_length=2048)
    bucket: str = ""
    storage_only: bool = False
    share_target: bool = False
    prefix: Path | None = None
    region: str = Field(default="us-east-1", pattern=r"^[a-zA-Z0-9-]{1,63}$")
    path_style: bool = True
    ca: str = Field(default="", max_length=65536)
    users: list[Annotated[int, Field(gt=0, strict=True)]] = Field(default_factory=list, max_length=1000)
    revision: int = Field(default=0, ge=0)
    username: SecretStr | None = Field(default=None, min_length=1, max_length=256)
    password: SecretStr | None = Field(default=None, min_length=1, max_length=16384)

    @model_validator(mode="after")
    def scope(self) -> Self:
        url = urlsplit(safe_uri(self.endpoint))
        if url.scheme != "https" or (self.provider != "git" and url.path):
            raise ValueError("Use HTTPS, with a repository path only for Git")
        if self.provider == "s3":
            S3Location(type="s3", bucket=self.bucket, key=self.prefix or "root")
        elif self.bucket or (self.ca and self.provider != "registry") or self.storage_only:
            raise ValueError("Bucket settings require S3. Private CAs require S3 or a registry.")
        if self.username and any(c in self.username.get_secret_value() for c in ":\r\n"):
            raise ValueError("Invalid read username")
        if self.provider == "git" and (self.prefix or not url.path.strip("/")):
            raise ValueError("Specify the repository HTTPS URL")
        if self.provider == "registry" and not self.prefix:
            raise ValueError("Scope registry access to a repository or organization")
        if bool(self.username) != bool(self.password) or (not self.revision and not self.username):
            raise ValueError("Supply both credential fields")
        return self


class ImportSource(Strict):
    target: Name
    metadata: Name


class ProfileAction(ImportSource):
    revision: int = Field(ge=1)


class ImportPreview(ImportSource):
    link: str = Field(min_length=1, max_length=4096)
    storage: Name | None = None
    registry: Name | None = None
    expected_hash: Digest | None = None


class ImportSelection(ImportPreview):
    expected_hash: Digest


class RolloutReview(Strict):
    target: Name
    digest: Digest


class RolloutApproval(RolloutReview):
    review: Digest
    approve: Literal[True]
    accept_breaking_change: bool = Field(default=False, strict=True)


class SavedBinding(Strict):
    revision: int


class CatalogProfile(Strict):
    name: str
    target: str
    provider: Literal["git", "s3", "registry"]
    endpoint: str
    bucket: str
    storage_only: bool
    share_target: bool = False
    prefix: str | None
    region: str
    path_style: bool
    ca: str | None = None
    users: list[int] | None = None
    revision: int
    editable: bool
    in_use: bool = False


class ImportedObject(Strict):
    content_hash: Digest
    path: str
    version_id: str | None


class CatalogEntry(Strict):
    imported_by_self: bool = False
    imported_by: str | None = None
    target: str
    link: str
    commit: str | None
    object: ImportedObject
    digest: Digest
    metadata: str
    storage: str | None
    registry: str | None
    revisions: dict[str, int]
    endpoint: str
    storage_endpoint: str | None
    validation: str
    lineage: ReleaseLineageV1 | None = None
    release: ServingRelease
    versions: dict[str, str | None]


class DeploymentStatus(Strict):
    digest: Digest
    status: Literal["progressing", "ready", "failed"]


class ModelCatalog(Strict):
    group_names: dict[str, str] = Field(default_factory=dict)
    use_cases: list[str] = Field(default_factory=list)
    namespace: str
    targets: list[TargetStatus]
    shared_catalogs: list[str] = Field(default_factory=list)
    review_targets: list[str] = Field(default_factory=list)
    role: str
    bindings: list[CatalogProfile]
    entries: list[CatalogEntry]
    live: dict[str, DeploymentStatus]


class ImportCheck(Strict):
    entry: CatalogEntry
    errors: dict[str, str]
    needs: list[Literal["metadata", "storage", "registry"]]


class ImportResult(Strict):
    entry: CatalogEntry
    reused: bool


class RolloutResult(Strict):
    action: Literal["current", "update", "rollback"]
    current: Digest
    status: str | None = None
    path: list[Digest] | None = None
    current_name: str | None = None
    target: str | None = None
    next: Digest | None = None
    breaking: bool = False
    namespace: str | None = None
    deployment: str | None = None
    uid: str | None = None
    generation: int | None = None
    review: Digest | None = None
