"""Publication providers. All metadata mutations use compare-and-swap."""

import hashlib
import os
import shutil
import subprocess  # nosec B404  # Git CLI is required for branch publication.
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from botocore.exceptions import ClientError

from app.exceptions import ServiceUnavailableError
from app.services.publication.errors import PublicationError
from app.services.serving_metadata import MetadataError, load_metadata


def run_git(*args: str, cwd: Path | None = None, environment: dict[str, str] | None = None) -> bytes:
    executable = shutil.which("git", path=os.defpath)
    if executable is None:
        raise ServiceUnavailableError(
            "The backend image is missing Git. Install the updated backend image to publish to Git."
        )
    # Only built-in publication transports are allowed. All arguments stay separate.
    env = {**os.environ, "GIT_ALLOW_PROTOCOL": "file:https:ssh", **(environment or {})}
    return subprocess.run(  # nosec B603  # system executable, fixed subcommands, no shell.
        [executable, *args], cwd=cwd, env=env, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ).stdout


def checksum(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def target_document_name(target_name: str) -> str:
    return f"target-{target_name}.json"


class MetadataStore(ABC):
    @abstractmethod
    def read(self, key: str) -> bytes | None: ...

    def write(self, key: str, data: bytes) -> None:
        self._write(key, data, None)

    def write_target(self, key: str, data: bytes, previous: str | None) -> None:
        self._write(key, data, previous)

    @abstractmethod
    def _write(self, key: str, data: bytes, previous: str | None) -> None: ...


def _requires_write(key: str, current: bytes | None, data: bytes, previous: str | None) -> bool:
    if current == data:
        return False
    # Preserve the original bytes and object version on equivalent release retries.
    if current is not None and key.startswith("release-"):
        try:
            if load_metadata(current).digest == load_metadata(data).digest:
                return False
        except MetadataError as exc:
            raise PublicationError(f"Publication conflict at {key}") from exc
    if current is None:
        if previous is None:
            return True
    elif previous is not None and load_metadata(current).digest == previous:
        return True
    raise PublicationError(f"Publication conflict at {key}")


class GitStore(MetadataStore):
    """A private temporary clone of the publisher-selected branch."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def read(self, key: str) -> bytes | None:
        path = self.root / key
        if any(p.is_symlink() for p in (path, *path.parents) if p.is_relative_to(self.root)):
            raise PublicationError("Symlink in publication path")
        return path.read_bytes() if path.exists() else None

    def _write(self, key: str, data: bytes, previous: str | None) -> None:
        path = self.root / key
        current = self.read(key)
        if not _requires_write(key, current, data, previous):
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        run_git("add", "--", key, cwd=self.root)
        run_git("commit", "--no-gpg-sign", "-m", f"Publish {key}", cwd=self.root)
        blob = run_git("show", f"HEAD:{key}", cwd=self.root)
        if blob != data:
            raise PublicationError("Committed bytes differ from publication input")


def missing(error: ClientError) -> bool:
    return error.response["Error"]["Code"] in {"404", "NoSuchKey", "NotFound"}


class S3Store(MetadataStore):
    def __init__(self, client: Any, bucket: str, prefix: str, *, require_versions: bool = True) -> None:
        self.require_versions = require_versions
        self.client, self.bucket = client, bucket
        self.prefix = prefix.rstrip("/") + "/" if prefix else ""

    def read(self, key: str) -> bytes | None:
        try:
            found = self.client.get_object(Bucket=self.bucket, Key=self.prefix + key)
        except ClientError as error:
            if missing(error):
                return None
            raise
        with found["Body"] as stream:
            data: bytes = stream.read(4 * 1024**2 + 1)
            return data

    def _write(self, key: str, data: bytes, previous: str | None) -> None:
        location = dict(Bucket=self.bucket, Key=self.prefix + key)
        try:
            found = self.client.get_object(**location)
        except ClientError as error:
            if not missing(error):
                raise
            current = None
            condition = {"IfNoneMatch": "*"}
        else:
            with found["Body"] as stream:
                current = stream.read(max(len(data), 4 * 1024**2) + 1)
            condition = {"IfMatch": found["ETag"]}
        if not _requires_write(key, current, data, previous):
            return
        written = self.client.put_object(**location, Body=data, **condition)
        version = written.get("VersionId")
        if self.require_versions and (not version or version == "null"):
            raise PublicationError("Publication requires S3 versioning")
        with self.client.get_object(**location, **({"VersionId": version} if version else {}))["Body"] as stream:
            if stream.read(len(data) + 1) != data:
                raise PublicationError("Published metadata verification failed")
