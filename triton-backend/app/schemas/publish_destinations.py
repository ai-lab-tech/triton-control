"""Development-side publication contracts. Writer secrets are input-only."""

import re
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from cryptography import x509
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from typing_extensions import Self

from app.schemas.serving_metadata import GitRef, Path, Uri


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
        if not value:
            return value
        certificate = r"-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\s]+-----END CERTIFICATE-----"
        if not re.fullmatch(rf"(?:{certificate}\s*)+", value):
            raise ValueError("Provide only public PEM certificates")
        x509.load_pem_x509_certificates(value.encode("ascii"))
        return value

    @model_validator(mode="after")
    def check_endpoint(self) -> Self:
        parts = urlsplit(self.endpoint)
        if parts.scheme != "https":
            raise ValueError("A credential-free HTTPS endpoint is required")
        if self.kind == "s3" and parts.path.strip("/"):
            raise ValueError("Use the S3 service endpoint")
        if self.kind != "s3" and (len(parts.path.strip("/").split("/")) < 2 or self.workload_identity):
            raise ValueError("Select an HTTPS repository and Git credential")
        return self


class ConnectionDetails(WriterConnection):
    id: UUID


class WriterOptions(Contract):
    connections: list[ConnectionDetails]
    identity_endpoint: str | None


class PublishCredentials(Contract):
    access_key: SecretStr = Field(default=SecretStr(""), max_length=1024)
    secret: SecretStr = Field(default=SecretStr(""), max_length=16384)


class NewConnection(WriterConnection):
    credentials: PublishCredentials = Field(default_factory=PublishCredentials)


class StorageFolder(Contract):
    bucket: Bucket
    prefix: Path | Literal[""] = ""


class DestinationInput(Contract):
    name: Label
    team_id: UUID
    model_connection: UUID
    metadata_connection: UUID
    models: StorageFolder
    metadata: StorageFolder | None = None
    branch: GitRef | None = None


class Destination(DestinationInput):
    id: UUID


class PublishSelection(Contract):
    destination_id: UUID


class Choices(Contract):
    destinations: list[Destination]
    selected: UUID | None = None
    can_manage: bool


class Preview(Contract):
    target: str
    model_location: str
    metadata_location: str
    ref: str | None
    startup_args: list[str]
