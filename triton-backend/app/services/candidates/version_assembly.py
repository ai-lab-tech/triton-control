"""Assemble retained, version-pinned conversion outputs for a task-linked import."""

import hashlib
import io
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from app.exceptions import BadRequestError, ConflictError, ForbiddenError, ServiceUnavailableError
from app.schemas.lineage import FileEntry, InventoryV1
from app.services.builds.contexts_storage import ContextStore
from app.services.candidates.artifacts import ArtifactSource, CapturedSource, CaptureLimits, safe_path
from app.services.conversion_exports import ExportObject, read_verified_object
from app.services.triton.config import parse_triton_config_pbtxt


@dataclass
class SavedModel:
    receipt: dict[str, Any]
    store: ContextStore
    files: dict[str, ExportObject]

    @classmethod
    def from_receipt(
        cls, receipt: dict[str, Any], store: ContextStore, model: str, limits: CaptureLimits
    ) -> "SavedModel":
        prefix = receipt["prefix"] + "/"
        objects = {}
        for record in receipt["objects"]:
            obj = ExportObject.model_validate(record)
            if not obj.key.startswith(prefix) or obj.version_id == "null":
                raise ConflictError("Conversion receipt contains an unpinned object or invalid prefix")
            path = safe_path(obj.key[len(prefix) :], limits)
            if path in objects:
                raise ConflictError("Duplicate conversion object")
            objects[path] = obj
        configs = [
            path for path in objects if path.endswith(f"/{model}/config.pbtxt") or path == f"{model}/config.pbtxt"
        ]
        if len(configs) != 1:
            raise ConflictError("Select an export with exactly one configuration for the converted model")
        root = configs[0].removesuffix(f"{model}/config.pbtxt")
        if any(not path.startswith(root) for path in objects):
            raise ConflictError("Saved export contains files outside its repository")
        return cls(receipt, store, {path[len(root) :]: obj for path, obj in objects.items()})

    def inventory(self) -> InventoryV1:
        return InventoryV1(
            files=tuple(
                FileEntry(path=path, size=obj.size, digest="sha256:" + obj.sha256)
                for path, obj in sorted(self.files.items())
            )
        )

    def read(self, obj: ExportObject, output: Any, deadline: float) -> None:
        try:
            read_verified_object(self.store, obj, deadline, output)
        except ClientError as error:
            code = error.response.get("Error", {}).get("Code")
            if code in {"NoSuchKey", "NoSuchVersion", "404", "NotFound"}:
                raise ConflictError("Saved conversion object version is missing") from None
            if code in {"AccessDenied", "403"}:
                raise ForbiddenError("Access to the saved conversion was denied") from None
            raise ServiceUnavailableError("Conversion storage is unavailable") from None
        except BotoCoreError:
            raise ServiceUnavailableError("Conversion storage is unavailable") from None

    def config(self, model: str, limits: CaptureLimits) -> bytes:
        obj = self.files[f"{model}/config.pbtxt"]
        if obj.size > limits.max_config_bytes:
            raise ConflictError("Saved model configuration exceeds the configured limit")
        buffer = io.BytesIO()
        self.read(obj, buffer, time.monotonic() + limits.deadline_seconds)
        return buffer.getvalue()


class VersionAssembly(ArtifactSource):
    def __init__(
        self,
        current: SavedModel,
        previous: SavedModel | None,
        model: str,
        version: str,
        config: bytes,
        release: str,
        limits: CaptureLimits,
    ):
        self.model, self.release, self.config = model, release, config
        self.config_path = f"{model}/config.pbtxt"
        if len(config) > limits.max_config_bytes:
            raise ConflictError("Reviewed model configuration exceeds the configured limit")
        self.sources = {path: (current, obj) for path, obj in current.files.items() if path != self.config_path}
        selected = self._versions(current)
        if selected != {version}:
            raise ConflictError("Save only the newly converted Triton version in the current export")
        reviewed_config = parse_triton_config_pbtxt(config, release)
        converted_config = parse_triton_config_pbtxt(current.config(model, limits), release)
        for field in ("backend", "platform", "runtime", "input", "output", "default_model_filename"):
            if getattr(converted_config, field, None) != getattr(reviewed_config, field, None):
                raise ConflictError(f"The reviewed {field} differs from the new conversion")
        self.versions = set(selected)
        if previous:
            older = self._versions(previous)
            if not older or version in older:
                raise ConflictError("The predecessor must contain distinct earlier Triton versions")
            self.versions.update(older)
            # One config serves every version. Keep observable model/runtime settings
            # identical to the predecessor; the engineer can review a different version policy.
            old_config = parse_triton_config_pbtxt(previous.config(model, limits), release)
            reviewed = parse_triton_config_pbtxt(config, release)
            for message in (old_config, reviewed):
                message.ClearField("version_policy")
            if old_config != reviewed:
                raise ConflictError(
                    "Shared Triton settings differ from the predecessor; review the tuned configuration"
                )
            for path, obj in previous.files.items():
                if path == self.config_path:
                    continue
                other = self.sources.get(path)
                if other and (other[1].size, other[1].sha256) != (obj.size, obj.sha256):
                    raise ConflictError(f"Incompatible shared dependency: {path}")
                self.sources[path] = (previous, obj)
        policy = parse_triton_config_pbtxt(config, release).version_policy
        choice = policy.WhichOneof("policy_choice")
        if choice == "specific":
            callable_versions = {str(number) for number in policy.specific.versions}
        elif choice == "all":
            callable_versions = self.versions
        else:
            count = policy.latest.num_versions or 1
            callable_versions = set(sorted(self.versions, key=int)[-count:])
        if callable_versions != self.versions:
            raise ConflictError("The reviewed Triton version policy must serve every included version")
        entries = [FileEntry(path=p, size=o.size, digest="sha256:" + o.sha256) for p, (_, o) in self.sources.items()]
        entries.append(
            FileEntry(path=self.config_path, size=len(config), digest="sha256:" + hashlib.sha256(config).hexdigest())
        )
        self.inventory = InventoryV1(files=tuple(sorted(entries, key=lambda e: e.path)))
        if len(entries) > limits.max_files or sum(e.size for e in entries) > limits.max_bytes:
            raise ConflictError("Combined candidate exceeds the configured storage limit")
        self.exports = [source.receipt for source in (current, previous) if source]

    def _versions(self, source: SavedModel) -> set[str]:
        return {
            parts[1]
            for path in source.files
            if len(parts := path.split("/")) >= 3
            and parts[0] == self.model
            and parts[1].isascii()
            and parts[1].isdigit()
        }

    def capture(self, destination: Path, limits: CaptureLimits) -> CapturedSource:
        deadline = time.monotonic() + limits.deadline_seconds
        # The importer owns this private temporary directory. Apply the same
        # containment check to receipt paths and to the reviewed configuration.
        root = destination.resolve(strict=True)

        def target_for(relative: str) -> Path:
            path = root / safe_path(relative, limits)
            resolved = os.path.realpath(path)
            if not resolved.startswith(str(root) + os.sep) or Path(resolved) != path:
                raise BadRequestError("Assembly output must stay inside the staging directory")
            target = Path(resolved)
            target.parent.mkdir(parents=True, exist_ok=True)
            return target

        for path, (source, obj) in self.sources.items():
            with target_for(path).open("xb") as output:
                source.read(obj, output, deadline)
        with target_for(self.config_path).open("xb") as output:
            output.write(self.config)
        return CapturedSource(self.inventory, {"kind": "verified-conversions", "exports": self.exports})
