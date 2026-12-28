"""Pydantic/SQLModel schemas for S3 file-system operations.

Defines the response models used by the S3 browsing API:
  ``S3EntryDTO``           — a single S3 object or pseudo-folder entry
                              (name, path, type, optional size and modified).
  ``S3ListResponse``       — paginated listing response containing a ``prefix``
                              and a list of ``S3EntryDTO`` items.
  ``S3FileContentResponse``— response body for a file download (path + text
                              content).
  ``S3FileWriteResponse``  — confirmation response after a successful file
                              upload (echoes back the object path).
"""

from __future__ import annotations

from datetime import datetime
from typing import List, Literal, Optional

from pydantic import field_validator
from sqlmodel import Field, SQLModel

from app.schemas.certificates import validate_ca_certificate


class S3EntryDTO(SQLModel):
    name: str
    path: str
    type: Literal["folder", "file"]
    size: Optional[int] = None
    modified: Optional[datetime] = None


class S3ListResponse(SQLModel):
    prefix: str
    entries: List[S3EntryDTO]


class S3FileContentResponse(SQLModel):
    path: str
    content: str


class S3FileWriteResponse(SQLModel):
    path: str
    size: int


class S3DeleteResponse(SQLModel):
    path: str
    deleted: int


class S3ProfileDTO(SQLModel):
    publication_only: bool = False
    id: int
    name: str
    used_by_mlflow: bool = False
    used_by_publish_destination: bool = False
    workflow_credentials: list[str] = Field(default_factory=list)
    publish_destinations: list[str] = Field(default_factory=list)
    endpoint: str
    bucket: str
    region: str = "us-east-1"
    access_key: str
    secret_key: str
    prefix: str = ""
    force_path_style: bool = True
    ca_certificate: str = ""


class CreateS3ProfileRequest(SQLModel):
    publication_only: bool = False
    name: str
    endpoint: str
    bucket: str
    region: str = "us-east-1"
    access_key: str
    secret_key: str
    prefix: str = ""
    force_path_style: bool = True
    ca_certificate: str = ""

    @field_validator("ca_certificate")
    @classmethod
    def validate_ca(cls, value: str) -> str:
        return validate_ca_certificate(value)


class UpdateS3ProfileRequest(SQLModel):
    name: Optional[str] = None
    endpoint: Optional[str] = None
    bucket: Optional[str] = None
    region: Optional[str] = None
    access_key: Optional[str] = None
    secret_key: Optional[str] = None
    prefix: Optional[str] = None
    force_path_style: Optional[bool] = None
    ca_certificate: Optional[str] = None

    @field_validator("ca_certificate")
    @classmethod
    def validate_ca(cls, value: Optional[str]) -> Optional[str]:
        return None if value is None else validate_ca_certificate(value)
