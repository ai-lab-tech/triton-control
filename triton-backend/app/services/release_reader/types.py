"""Domain results and failure categories for metadata reads."""

from dataclasses import dataclass
from hashlib import sha256

from app.exceptions import ConflictError, NotFoundError
from app.schemas.serving_metadata import GitLocation, S3Location, ServingRelease, ServingTarget


class IncompletePublication(NotFoundError):
    """The selected ref, target, or referenced release is missing."""


class MetadataIntegrityError(ConflictError):
    """A selected document failed its size, contract, version or hash check."""


@dataclass(frozen=True)
class ObjectIdentity:
    path: str
    content_hash: str
    version_id: str | None


@dataclass(frozen=True)
class MetadataObject:
    data: bytes
    identity: ObjectIdentity

    @classmethod
    def from_bytes(cls, path: str, data: bytes, version_id: str | None = None) -> "MetadataObject":
        return cls(data, ObjectIdentity(path, "sha256:" + sha256(data).hexdigest(), version_id))


@dataclass(frozen=True)
class ReleaseSnapshot:
    source_id: str
    location: GitLocation | S3Location
    endpoint: str | None
    commit: str | None
    target_object: ObjectIdentity
    release_object: ObjectIdentity
    target_digest: str
    release_digest: str
    target: ServingTarget
    release: ServingRelease
