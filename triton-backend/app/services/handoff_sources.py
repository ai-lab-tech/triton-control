"""Authorized, bounded capture and verification of S3 handoff inputs."""

import hashlib
import shutil
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Callable, NamedTuple
from unicodedata import normalize

from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from sqlmodel import Session

from app.exceptions import BadGatewayError, BadRequestError, ConflictError, ForbiddenError
from app.repositories import s3_profiles
from app.schemas.handoffs import ResolvedInput, S3Input, S3RepositoryInput
from app.schemas.lineage import FileEntry
from app.schemas.preparation_settings import PreparationLimits
from app.schemas.s3 import S3EntryDTO, S3ListResponse
from app.services.preparation_settings import effective
from app.services.storage.s3_client import S3Config, build_s3_client


def authorize(session: Session, source: S3Input | S3RepositoryInput) -> tuple[S3Config, str, str]:
    root = isinstance(source, S3RepositoryInput) and source.model is not None and source.path == "."
    return _location(session, source.profile_id, "" if root else source.path)


def _location(session: Session, profile_id: int, path: str) -> tuple[S3Config, str, str]:
    profile = s3_profiles.get(session, profile_id)
    if profile is None:
        raise ForbiddenError("Source profile is unavailable")
    session.refresh(profile)
    if path and (
        path.startswith("/")
        or "\\" in path
        or ":" in path
        or path != normalize("NFC", path)
        or any(part in {"", ".", ".."} for part in path.split("/"))
    ):
        raise BadRequestError("Source path must be relative to the configured profile prefix")
    prefix = (profile.prefix or "").strip("/")
    key = prefix if not path else "/".join(part for part in (prefix, path) if part)
    if len(key.encode("utf-8")) > 1024:
        raise BadRequestError("Source object key exceeds the S3 length limit")
    return (
        S3Config(
            s3_endpoint=profile.endpoint,
            s3_bucket=profile.bucket,
            s3_access_key=profile.access_key,
            s3_secret_key_enc=profile.secret_key_enc,
            s3_region=profile.region,
            s3_use_https=profile.endpoint.startswith("https://"),
            s3_verify_ssl=True,
            s3_ca_certificate=profile.ca_certificate or "",
            s3_address_style="path" if profile.force_path_style else "auto",
        ),
        profile.bucket,
        key,
    )


def browse(session: Session, profile_id: int, prefix: str) -> S3ListResponse:
    config, bucket, key = _location(session, profile_id, prefix)
    root = key + "/" if key else ""
    entries = []
    try:
        with closing(build_s3_client(
            config, client_config=Config(connect_timeout=3, read_timeout=10, retries={"max_attempts": 1})
        )) as client:
            pages = client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=root, Delimiter="/")
            for page in pages:
                for kind, group, field in (("folder", "CommonPrefixes", "Prefix"), ("file", "Contents", "Key")):
                    for item in page.get(group, []):
                        value = item[field]
                        name = value[len(root):].removesuffix("/") if kind == "folder" else value[len(root):]
                        if (not value.startswith(root) or name in {"", ".", ".."} or "/" in name
                                or ":" in name or "\\" in name or not name.isprintable()):
                            continue
                        entries.append(S3EntryDTO(name=name, path=prefix, type=kind, size=item.get("Size")))
                        if len(entries) > 2000:
                            raise BadRequestError("Too many entries. Enter a narrower folder path.")
    except (BotoCoreError, ClientError):
        raise BadGatewayError("Cannot list this folder. Check S3 list access or enter the path directly.") from None
    return S3ListResponse(prefix=prefix, entries=sorted(entries, key=lambda e: (e.type != "folder", e.name)))


def version_id(metadata: dict[str, Any]) -> str | None:
    value = metadata.get("VersionId")
    return value if isinstance(value, str) and value not in {"", "null"} else None


class ObjectMetadata(NamedTuple):
    client: Any
    bucket: str
    key: str
    endpoint: str
    version: str | None
    etag: str | None
    size: int


@contextmanager
def _inspect(session: Session, source: S3Input, limits: PreparationLimits, *,
             allow_empty: bool = False) -> Iterator[ObjectMetadata]:
    if source.version_id == "null":
        raise BadRequestError("Omit the version ID when submitting an unversioned object")
    config, bucket, key = authorize(session, source)
    client = None
    try:
        client = build_s3_client(
            config, client_config=Config(connect_timeout=3, read_timeout=10, retries={"max_attempts": 1})
        )
        args = {"Bucket": bucket, "Key": key}
        if source.version_id:
            args["VersionId"] = source.version_id
        head = client.head_object(**args)
        version = version_id(head)
        if source.version_id and version != source.version_id:
            raise ConflictError("Handoff input version changed during capture")
        size = head["ContentLength"]
        if size < (0 if allow_empty else 1) or size > limits.max_input_gib * 1024**3:
            raise BadRequestError(
                f"Handoff input exceeds the configured {limits.max_input_gib} GiB total input limit or is empty"
            )
        etag = head.get("ETag")
        if not version and not etag and not limits.require_s3_versioning:
            raise BadRequestError("Source storage must provide an ETag for unversioned handoff inputs")
        yield ObjectMetadata(client, bucket, key, config["s3_endpoint"] or "", version, etag, size)
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code"))
        if code in {"PreconditionFailed", "412"}:
            raise ConflictError("Handoff input changed during capture; retry after publishing finishes") from None
        if code in {
            "AccessDenied",
            "403",
            "NoSuchKey",
            "NoSuchVersion",
            "404",
        }:
            raise ForbiddenError("Source object is unavailable or access is denied") from None
        raise BadGatewayError("Source storage could not be read") from None
    except (BotoCoreError, OSError, RuntimeError):
        raise BadGatewayError("Source storage could not be read") from None
    finally:
        if client is not None:
            client.close()


def check_source(session: Session, source: S3Input, *, require_versioning: bool | None = None) -> bool:
    limits = effective(session)
    if require_versioning is not None:
        limits.require_s3_versioning = require_versioning
    with _inspect(session, source, limits) as metadata:
        return metadata.version is not None


def resolve(session: Session, source: S3Input, *, deadline: float | None = None,
            require_versioning: bool | None = None, allow_empty: bool = False, expected_etag: str | None = None,
            checkpoint: Callable[[int], None] = lambda _: None) -> ResolvedInput:
    limits = effective(session)
    if require_versioning is not None:
        limits.require_s3_versioning = require_versioning
    started = time.monotonic()
    checkpoint(0)
    with _inspect(session, source, limits, allow_empty=allow_empty) as metadata:
        client, bucket, key, endpoint, version, etag, size = metadata
        if version is None and limits.require_s3_versioning:
            raise BadRequestError("Enable S3 bucket versioning before submitting immutable handoff inputs")
        get_args: dict[str, Any] = {"Bucket": bucket, "Key": key}
        if version is not None:
            get_args["VersionId"] = version
        else:
            if expected_etag is not None and etag != expected_etag:
                raise ConflictError("Repository source changed during capture; retry after publishing finishes")
            get_args["IfMatch"] = etag
        checkpoint(0)
        response = client.get_object(**get_args)
        with closing(response["Body"]) as body:
            measured, checksum = 0, hashlib.sha256()
            while True:
                if time.monotonic() > (deadline if deadline is not None else started + limits.transfer_timeout_seconds):
                    raise BadRequestError("Handoff input capture exceeded its time limit")
                chunk = body.read(1024 * 1024)
                if not chunk:
                    break
                measured += len(chunk)
                if measured > size:
                    raise BadRequestError("Handoff input exceeded its size limit")
                checksum.update(chunk)
                checkpoint(len(chunk))
        actual = "sha256:" + checksum.hexdigest()
        if measured != size or version_id(response) != version:
            raise BadRequestError("Handoff input changed during capture")
        if source.expected_digest is not None and actual != source.expected_digest:
            raise BadRequestError("Handoff input checksum does not match")
        return ResolvedInput(
            source=source,
            bucket=bucket,
            key=key,
            endpoint=endpoint,
            version_id=version,
            file=FileEntry(path=source.path, size=measured, digest=actual),
        )



def _changed_input(artifact: ResolvedInput) -> ConflictError:
    return ConflictError(f"Unversioned input {artifact.file.path} changed or disappeared. Submit a new handoff.")


def download(session: Session, artifact: ResolvedInput, destination: Path) -> None:
    """Verify captured bytes before exposing an input to a workspace."""
    limits = effective(session)
    config, bucket, key = authorize(session, artifact.source)
    if (config["s3_endpoint"], bucket, key) != (artifact.endpoint, artifact.bucket, artifact.key):
        raise ForbiddenError("Captured source profile changed")
    if not 0 <= artifact.file.size <= limits.max_input_gib * 1024**3:
        raise BadRequestError("Workspace input exceeds the configured size limit")
    get_args: dict[str, Any] = {"Bucket": bucket, "Key": key}
    if artifact.version_id is not None:
        get_args["VersionId"] = artifact.version_id
    if shutil.disk_usage(destination.parent).free < artifact.file.size + 64 * 1024**2:
        raise BadRequestError("Insufficient backend temporary storage; increase the backend staging disk")
    client: Any = None
    body: Any = None
    try:
        client = build_s3_client(config, client_config=Config(
            connect_timeout=3, read_timeout=10, retries={"max_attempts": 1},
        ))
        response = client.get_object(**get_args)
        body = response["Body"]
        measured, checksum = 0, hashlib.sha256()
        started = time.monotonic()
        with destination.open("wb") as output:
            while True:
                if time.monotonic() - started > limits.transfer_timeout_seconds:
                    raise BadRequestError("Workspace input download exceeded its time limit")
                chunk = body.read(1024 * 1024)
                if not chunk:
                    break
                measured += len(chunk)
                if measured > artifact.file.size:
                    if artifact.version_id is None:
                        raise _changed_input(artifact)
                    raise BadRequestError("Workspace input size does not match its snapshot")
                checksum.update(chunk)
                output.write(chunk)
        if (measured != artifact.file.size or "sha256:" + checksum.hexdigest() != artifact.file.digest
                or (artifact.version_id is not None and version_id(response) != artifact.version_id)):
            if artifact.version_id is None:
                raise _changed_input(artifact)
            raise BadRequestError("Workspace input hash or version does not match its snapshot")
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code"))
        if artifact.version_id is None and code in {"NoSuchKey", "NoSuchVersion", "404"}:
            raise _changed_input(artifact) from None
        raise BadGatewayError("Workspace input storage is unavailable") from None
    except (BotoCoreError, OSError):
        raise BadGatewayError("Workspace input storage is unavailable") from None
    finally:
        if body is not None:
            body.close()
        if client is not None:
            client.close()
