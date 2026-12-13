"""Shared release metadata read operation for import and discovery callers."""

from collections.abc import Callable
from contextlib import closing
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import urlsplit

from sqlmodel import Session

from app.exceptions import BadRequestError, ForbiddenError, NotFoundError
from app.repositories import release_sources
from app.schemas.serving_metadata import GitLocation, MetadataSource, S3Location, ServingRelease, ServingTarget
from app.services.local_bindings import ResolvedCredential, resolve_source_read
from app.services.release_reader.git import GitSnapshot
from app.services.release_reader.s3 import open_client, read_object
from app.services.release_reader.types import MetadataIntegrityError, MetadataObject, ReleaseSnapshot
from app.services.serving_metadata import MetadataError, load_metadata


def _release_path(target_path: str, reference: str, location: GitLocation | S3Location) -> str:
    uri = urlsplit(reference)
    if not uri.scheme:
        return str(PurePosixPath(target_path).parent / reference)
    if isinstance(location, S3Location) and uri.scheme == "s3" and uri.netloc == location.bucket:
        return uri.path.lstrip("/")
    raise ForbiddenError("Release reference must use the same authorized metadata source")


def _verified(
    source: MetadataSource,
    target: MetadataObject,
    read: Callable[[str], MetadataObject],
    expected_hash: str | None,
    *,
    commit: str | None = None,
    endpoint: str | None = None,
) -> ReleaseSnapshot:
    if expected_hash is not None and target.identity.content_hash != expected_hash:
        raise MetadataIntegrityError("Target content differs from the selected snapshot")
    try:
        pointer = load_metadata(target.data)
        if not isinstance(pointer.document, ServingTarget):
            raise MetadataIntegrityError("The selected document must be a ServingTarget")
        if pointer.document.metadata.name not in source.spec.allowed_targets:
            raise ForbiddenError("This target is outside the configured source allowlist")
        reference = pointer.document.spec.release
        release = read(_release_path(target.identity.path, reference.uri, source.spec.location))
        manifest = load_metadata(release.data)
        if not isinstance(manifest.document, ServingRelease) or manifest.digest != reference.digest:
            raise MetadataIntegrityError("Release content differs from the target's pinned release")
    except MetadataError as error:
        raise MetadataIntegrityError(f"Invalid release metadata: {error}") from None
    return ReleaseSnapshot(
        source_id=source.metadata.name,
        location=source.spec.location,
        endpoint=endpoint,
        commit=commit,
        target_object=target.identity,
        release_object=release.identity,
        target_digest=pointer.digest,
        release_digest=manifest.digest,
        target=pointer.document,
        release=manifest.document,
    )


def read_release(
    session: Session,
    claims: dict[str, Any],
    source_id: str,
    *,
    s3_version_id: str | None = None,
    s3_release_version_id: str | None = None,
    expected_target_hash: str | None = None,
) -> ReleaseSnapshot:
    """Read the registered target and its pinned release under the caller's current source grant."""
    row = release_sources.get(session, source_id)
    if row is None or row.retired:
        raise NotFoundError("Release source is not registered")
    source = MetadataSource.model_validate(row.document)
    binding = resolve_source_read(session, claims, source)
    return read_bound_release(
        source,
        binding,
        s3_version_id=s3_version_id,
        s3_release_version_id=s3_release_version_id,
        expected_target_hash=expected_target_hash,
    )


def read_bound_release(
    source: MetadataSource,
    binding: ResolvedCredential,
    *,
    s3_version_id: str | None = None,
    s3_release_version_id: str | None = None,
    expected_target_hash: str | None = None,
) -> ReleaseSnapshot:
    """Common provider operation after manual or scheduled source-read authorization."""
    location = source.spec.location
    if isinstance(location, GitLocation):
        if binding.provider != "git" or binding.scope.get("repository") != location.repository:
            raise ForbiddenError("Git repository is outside the read binding")
        if s3_version_id is not None or s3_release_version_id is not None:
            raise BadRequestError("S3 object versions apply only to S3 sources")
        with TemporaryDirectory() as directory:
            git = GitSnapshot(Path(directory), binding, location)
            return _verified(source, git.read(location.path), git.read, expected_target_hash, commit=git.commit)
    if binding.provider != "s3" or binding.scope.get("bucket") != location.bucket:
        raise ForbiddenError("S3 bucket is outside the read binding")
    with closing(open_client(binding)) as client:
        target = read_object(client, binding, location.key, s3_version_id)

        def read_release_object(key: str) -> MetadataObject:
            return read_object(client, binding, key, s3_release_version_id)

        return _verified(source, target, read_release_object, expected_target_hash, endpoint=binding.scope["endpoint"])
