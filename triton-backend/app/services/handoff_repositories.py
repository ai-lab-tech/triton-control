"""Capture bounded Triton repository prefixes as inventories of verified bytes."""

import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any, Callable, NamedTuple

from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from pydantic import ValidationError
from sqlmodel import Session

from app.exceptions import BadGatewayError, BadRequestError, ConflictError, ForbiddenError
from app.schemas.handoffs import ResolvedRepository, S3Input, S3RepositoryInput
from app.schemas.lineage import FileEntry
from app.schemas.serving_metadata import StartupModel
from app.services import handoff_sources
from app.services.preparation_settings import effective
from app.services.storage.s3_client import build_s3_client

MAX_FILES = 998  # Workspace input limit leaves room for dataset and baseline.
MAX_MANIFEST_BYTES = 512 * 1024


class ListedObject(NamedTuple):
    version: str | None
    size: int
    etag: str | None


def _check_deadline(deadline: float) -> None:
    if time.monotonic() > deadline:
        raise BadRequestError("Repository capture exceeded its time limit")


def _scan(client: Any, bucket: str, prefix: str, deadline: float, max_bytes: int,
          checkpoint: Callable[[int], None], *, require_versioning: bool,
          model: StartupModel | None = None, pair: tuple[StartupModel, ...] = ()) -> dict[str, ListedObject]:
    """List only descendants and record each current object's identity."""
    files: dict[str, ListedObject] = {}
    selected = {m.name: m.versions for m in pair}
    entries, total = 0, 0
    pages = client.get_paginator("list_objects_v2").paginate(
        Bucket=bucket, Prefix=prefix, PaginationConfig={"PageSize": 100},
    )
    for page in pages:
        _check_deadline(deadline)
        for item in page.get("Contents", []):
            _check_deadline(deadline)
            checkpoint(0)
            entries += 1
            if entries > MAX_FILES * 2:
                raise BadRequestError("Repository contains too many entries")
            key = item["Key"]
            if not key.startswith(prefix):
                raise BadRequestError("Repository listing escaped the selected folder")
            relative = key[len(prefix):]
            if key.endswith("/") and item["Size"] == 0:
                continue  # S3 folder markers have no filesystem bytes to restore.
            if selected:
                folder, _, tail = relative.partition("/")
                version = tail.partition("/")[0]
                if folder not in selected or (version.isdigit() and version not in selected[folder]):
                    continue
            if not model and relative == "config.pbtxt":
                raise BadRequestError("This is a model folder. Select its parent Triton repository folder.")
            if model:
                directory = relative.split("/", 1)[0]
                if directory.isdigit() and directory not in model.versions:
                    continue
            try:
                FileEntry(path=relative, size=item["Size"], digest="sha256:" + "0" * 64)
            except ValidationError:
                raise BadRequestError("Repository contains an unsafe file path") from None
            if relative in files or len(files) >= MAX_FILES:
                raise BadRequestError("Repository contains duplicate paths or too many files")
            head = client.head_object(Bucket=bucket, Key=key)
            version, size = handoff_sources.version_id(head), head["ContentLength"]
            if version is None and require_versioning:
                raise MissingVersionError("Enable S3 bucket versioning before submitting a repository")
            etag = head.get("ETag") if version is None else None
            if version is None and not etag:
                raise BadRequestError("Source storage must provide an ETag for unversioned repository files")
            total += size
            if size < 0 or total > max_bytes:
                raise BadRequestError("Repository exceeds the configured capture size limit")
            files[relative] = ListedObject(version, size, etag)
    # Prevent a file/directory collision before writing anything into the workspace.
    for name in files:
        parts = name.split("/")
        if any("/".join(parts[:index]) in files for index in range(1, len(parts))):
            raise BadRequestError("Repository contains a file/directory path collision")
    for folder, versions in selected.items():
        if f"{folder}/config.pbtxt" not in files or any(
            not any(path.startswith(f"{folder}/{v}/") for path in files) for v in versions
        ):
            raise BadRequestError(f"Check that {folder} and the selected version are available.")
    if model:
        if "config.pbtxt" not in files or any(
            not any(path.startswith(version + "/") for path in files) for version in model.versions
        ):
            raise BadRequestError("The selected model configuration or version is missing from the S3 repository")
    elif not any(len(name.split("/")) == 2 and name.endswith("/config.pbtxt") for name in files):
        raise BadRequestError("Select a Triton repository folder containing model-name/config.pbtxt")
    return files


class MissingVersionError(BadRequestError):
    """The repository contains at least one unversioned file."""


class RepositoryInventory(NamedTuple):
    endpoint: str
    bucket: str
    key: str
    model_folder: str
    prefix: str
    deadline: float
    scan: Callable[[], dict[str, ListedObject]]


@contextmanager
def _inventory(session: Session, source: S3RepositoryInput,
               checkpoint: Callable[[int], None], require_versioning: bool | None) -> Iterator[RepositoryInventory]:
    config, bucket, key = handoff_sources.authorize(session, source)
    limits = effective(session)
    required = limits.require_s3_versioning is not False if require_versioning is None else require_versioning
    deadline = time.monotonic() + limits.transfer_timeout_seconds
    max_bytes = limits.max_input_gib * 1024**3
    client: Any = None
    try:
        client = build_s3_client(config, client_config=Config(
            connect_timeout=3, read_timeout=10, retries={"max_attempts": 1},
        ))
        root_prefix = key + "/" if key else ""
        pair = (source.model, source.additional_model) if source.model and source.additional_model else ()
        single = None if pair else source.model
        model_folder = single.name + "/" if single else ""
        if single:
            # Managed S3 sync also accepts a prefix rooted at config.pbtxt.
            root_config = root_prefix + "config.pbtxt"
            page = client.list_objects_v2(Bucket=bucket, Prefix=root_config, MaxKeys=1)
            if any(item["Key"] == root_config for item in page.get("Contents", [])):
                model_folder = ""
        prefix = root_prefix + model_folder

        def scan() -> dict[str, ListedObject]:
            return _scan(client, bucket, prefix, deadline, max_bytes, checkpoint,
                         require_versioning=required, model=single, pair=pair)

        yield RepositoryInventory(config["s3_endpoint"] or "", bucket, key, model_folder, prefix, deadline, scan)
    except ValidationError:
        raise BadRequestError("Repository contains an invalid object path") from None
    except ClientError as error:
        if str(error.response.get("Error", {}).get("Code")) in {"AccessDenied", "403", "NoSuchKey", "404"}:
            raise ForbiddenError("Repository is unavailable or access is denied") from None
        raise BadGatewayError("Repository storage could not be read") from None
    except (BotoCoreError, OSError):
        raise BadGatewayError("Repository storage could not be read") from None
    finally:
        if client is not None:
            client.close()


def check_source(session: Session, source: S3RepositoryInput, *, require_versioning: bool | None = None) -> bool:
    return inspect_source(session, source, require_versioning=require_versioning)[0]


def single_model(paths: Iterable[str]) -> tuple[str, list[str]] | None:
    files = [path.split("/", 2) for path in paths]
    models = [parts[0] for parts in files if parts[1:] == ["config.pbtxt"]]
    if len(models) != 1:
        return None
    versions = {parts[1] for parts in files if len(parts) == 3 and parts[0] == models[0]
                and parts[1].isascii() and parts[1].isdigit() and not parts[1].startswith("0")
                and len(parts[1]) <= 19}
    return (models[0], sorted(versions, key=int)) if versions else None


def inspect_source(
    session: Session, source: S3RepositoryInput, *, require_versioning: bool | None = None,
) -> tuple[bool, tuple[str, list[str]] | None]:
    with _inventory(session, source, lambda _: None, require_versioning) as inventory:
        files = inventory.scan()
        versioned = all(item.version is not None for item in files.values())
        return versioned, single_model(files) if not source.model else None


def resolve(session: Session, source: S3RepositoryInput, *,
            require_versioning: bool | None = None,
            checkpoint: Callable[[int], None] = lambda _: None) -> ResolvedRepository:
    with _inventory(session, source, checkpoint, require_versioning) as inventory:
        selected = inventory.scan()
        captured = []
        for relative, (version, size, etag) in sorted(selected.items()):
            local_path = (f"{source.model.name}/{relative}"
                          if source.model and not source.additional_model else relative)
            source_file = inventory.model_folder + relative
            path = source_file if source.path == "." else source.path + "/" + source_file
            _check_deadline(inventory.deadline)
            artifact = handoff_sources.resolve(session, S3Input(
                profile_id=source.profile_id, path=path, version_id=version,
            ), deadline=inventory.deadline, require_versioning=require_versioning,
                allow_empty=True, expected_etag=etag, checkpoint=checkpoint)
            if (artifact.endpoint, artifact.bucket, artifact.key, artifact.file.size, artifact.version_id) != (
                inventory.endpoint, inventory.bucket, inventory.prefix + relative, size, version,
            ):
                raise ConflictError("Repository source changed during capture; retry after publishing finishes")
            captured.append(artifact.model_copy(update={"file": artifact.file.model_copy(update={"path": local_path})}))
        if inventory.scan() != selected:
            raise ConflictError("Repository changed during capture; retry after publishing finishes")
        result = ResolvedRepository(source=source, endpoint=inventory.endpoint,
                                    bucket=inventory.bucket, key=inventory.key, files=captured)
        if len(result.model_dump_json().encode("utf-8")) > MAX_MANIFEST_BYTES:
            raise BadRequestError("Repository inventory exceeds the 512 KiB metadata limit")
        return result
