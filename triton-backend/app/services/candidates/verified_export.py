"""Register server-verified workspace object versions without restaging model weights."""

import hashlib
import time
from pathlib import Path
from typing import Any

from app.exceptions import BadRequestError, ConflictError
from app.schemas.candidate_import import ArtifactLocation
from app.schemas.lineage import FileEntry, InventoryV1
from app.services.builds.contexts_storage import ContextStore
from app.services.candidates.artifacts import ArtifactSource, ArtifactStore, CapturedSource, CaptureLimits, safe_path


class VerifiedExport(ArtifactSource, ArtifactStore):
    """Use the immutable object versions already checked by conversion_exports.record."""

    def __init__(
        self, store: ContextStore, prefix: str, objects: dict[str, tuple[int, str, str]], evaluation: dict[str, Any]
    ) -> None:
        self.store = store
        self.prefix = prefix
        self.objects = objects
        self.evaluation = evaluation

    def capture(self, destination: Path, limits: CaptureLimits) -> CapturedSource:
        if len(self.objects) > limits.max_files or sum(size for size, _, _ in self.objects.values()) > limits.max_bytes:
            raise BadRequestError("Workspace export exceeds capture limits")
        deadline = time.monotonic() + limits.deadline_seconds
        files = []
        for path, (size, checksum, version) in sorted(self.objects.items()):
            safe_path(path, limits)
            if not version or version == "null" or size > limits.max_file_bytes:
                raise ConflictError("Invalid workspace export object version or size")
            files.append(FileEntry(path=path, size=size, digest=checksum))
            location = dict(Bucket=self.store.bucket, Key=self.prefix + path, VersionId=version)
            if path.count("/") == 1 and path.endswith("/config.pbtxt"):
                if size > limits.max_config_bytes:
                    raise BadRequestError("config.pbtxt exceeds capture limits")
                response = self.store.client.get_object(**location)
                with response["Body"] as stream:
                    data = stream.read(size + 1)
                if (
                    response.get("VersionId") != version
                    or len(data) != size
                    or "sha256:" + hashlib.sha256(data).hexdigest() != checksum
                ):
                    raise ConflictError("Workspace model configuration differs from its verified version")
                target = destination / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            else:
                head = self.store.client.head_object(**location)
                if head.get("VersionId") != version or head["ContentLength"] != size:
                    raise ConflictError("Workspace model file differs from its verified version")
            if time.monotonic() >= deadline:
                raise ConflictError("Workspace export capture timed out")
        return CapturedSource(
            InventoryV1(files=tuple(files)),
            {"kind": "s3", "bucket": self.store.bucket, "prefix": self.prefix, "evaluation": self.evaluation},
        )

    def _location(self, inventory: InventoryV1, metadata: InventoryV1) -> ArtifactLocation:
        objects = [
            {
                "area": area,
                "path": entry.path,
                "key": self.prefix + entry.path,
                "version_id": self.objects[entry.path][2],
            }
            for area, group in (("repository", inventory), ("source-metadata", metadata))
            for entry in group.files
        ]
        return ArtifactLocation(
            kind="s3",
            reference={
                "layout": "workspace-export",
                "bucket": self.store.bucket,
                "prefix": self.prefix.rstrip("/"),
                "objects": objects,
            },
        )

    def publish(
        self,
        staging: Path,
        inventory: InventoryV1,
        metadata: InventoryV1,
        manifest: dict[str, Any],
        limits: CaptureLimits,
    ) -> ArtifactLocation:
        return self._location(inventory, metadata)

    def verify(
        self, location: ArtifactLocation, inventory: InventoryV1, metadata: InventoryV1, limits: CaptureLimits
    ) -> None:
        if self._location(inventory, metadata) != location:
            raise ConflictError("Stored workspace export references differ from the verified receipt")
