"""Register the exact bytes of an authorized workspace export as a task candidate."""

import tempfile
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlmodel import Session

from app.core.canonical import digest
from app.core.identity import claims_from_user
from app.exceptions import ConflictError, ForbiddenError, UnprocessableEntityError
from app.repositories import candidate_imports, handoffs, preparation, s3_profiles, users
from app.schemas.candidate_import import PreparedImportRequest
from app.schemas.handoffs import MANUAL_REVIEW, ResolvedInput
from app.schemas.lineage import Origin
from app.services import conversion_exports, handoff_sources
from app.services.builds.contexts_storage import ContextStore, storage
from app.services.candidates.artifacts import CapturedSource, CaptureLimits, S3ArtifactStore, S3Source
from app.services.candidates.importer import import_repository
from app.services.handoffs import evaluation_signature
from app.services.preparation_settings import effective
from app.services.triton.config import _map_triton_version_to_release_branch


class ExportSource(S3Source):
    expected: dict[str, tuple[int, str, str]]
    evaluation: dict[str, Any]

    def capture(self, destination: Path, limits: CaptureLimits) -> CapturedSource:
        result = super().capture(destination, limits)
        actual = {
            f.path: (f.size, f.digest, result.receipt["objects"][f.path]["version_id"]) for f in result.inventory.files
        }
        if actual != self.expected:
            raise ConflictError("Model files changed during capture. Select the folder again.")
        result.receipt["evaluation"] = self.evaluation
        return result


def capture(session: Session, namespace: str, name: str, token: str, export_id: UUID,
            runtime_version: str | None = None) -> dict[str, str]:
    workspace, task_id = conversion_exports._workspace_task(session, namespace, name, token)
    receipt = conversion_exports.saved_receipt(session, namespace, name, token, export_id)
    if receipt["workspace"] != name or receipt["namespace"] != namespace:
        raise ConflictError("Choose a model saved in this workspace.")
    profile = s3_profiles.get(session, receipt["profile_id"])
    actor = users.find_by_id(session, workspace.owner_user_id)
    if not profile or profile.publication_only or not actor or not actor.is_active:
        raise ForbiddenError("A development storage profile and an active assignee are required")
    claims = claims_from_user(actor, {"build_task_id": str(task_id)})
    task = preparation.get(session, task_id)
    if task.assignee_user_id != actor.id or task.state != "claimed":
        raise ForbiddenError("Only the assigned engineer can prepare this model")
    revision = task.revision
    prefix = receipt["prefix"] + "/"
    wrapper = receipt["directory"].rsplit("/", 1)[-1] if receipt["directory"] != "." else "conversion"
    if not any(o["key"] == prefix + wrapper + "/config.pbtxt" for o in receipt["objects"]):
        prefix += wrapper + "/"
    tag = workspace.image.split("@", 1)[0].rsplit("/", 1)[-1].partition(":")[2]
    schema = _map_triton_version_to_release_branch(tag) or _map_triton_version_to_release_branch(runtime_version)
    if not schema:
        raise UnprocessableEntityError(
            "Use a Triton release tag or set NVIDIA_TRITON_SERVER_VERSION in the workspace image."
        )
    objects = {
        o["key"][len(prefix) :]: (o["size"], "sha256:" + o["sha256"], o["version_id"]) for o in receipt["objects"]
    }
    handoff = next(iter(handoffs.for_tasks(session, [task_id])), None)
    evaluation = {"signature": evaluation_signature(handoff.payload)} if handoff else {}
    policy = effective(session)
    limits = CaptureLimits(
        max_bytes=policy.max_workspace_storage_gib * 1024**3,
        max_file_bytes=policy.max_workspace_storage_gib * 1024**3,
        deadline_seconds=policy.transfer_timeout_seconds,
    )
    record = digest(
        [
            str(task_id),
            actor.id,
            profile.id,
            receipt["endpoint"],
            receipt["bucket"],
            schema,
            evaluation,
            {path: value[:2] for path, value in objects.items()},
        ]
    )[7:]
    installation = "workspace-" + str(task_id)
    with storage(session, receipt) as store:
        if not isinstance(store, ContextStore):
            raise ConflictError("A versioned workspace storage profile is required")
        root = "/".join(filter(None, (profile.prefix.strip("/"), "candidate-imports")))
        source = ExportSource(store.client, store.bucket, prefix.rstrip("/"), require_versioning=True)
        source.expected = objects
        source.evaluation = evaluation
        existing = candidate_imports.find(session, installation, record)
        if existing:
            return {"candidate_digest": existing.candidate_digest}
        if handoff and handoff.payload["dataset"] and (handoff.payload["baseline"] or
                handoff.payload["request"].get("acceptance_criteria") == MANUAL_REVIEW):
            with tempfile.TemporaryDirectory() as directory:
                for key in ("dataset", "baseline"):
                    if not handoff.payload[key]:
                        continue
                    artifact = ResolvedInput.model_validate(handoff.payload[key])
                    path = Path(directory) / key
                    handoff_sources.download(session, artifact, path)
                    object_key = f"{root}/evaluation/{task_id}/{artifact.file.digest[7:]}"
                    with path.open("rb") as stream:
                        store.client.upload_fileobj(stream, store.bucket, object_key)
                    evaluation[key] = object_key
        request = PreparedImportRequest(
            task_id=task_id,
            expected_task_revision=revision,
            triton_version=schema,
            missing_evaluation_inputs=tuple(task.missing_inputs),
            manual_source_origin=Origin(installation_id=installation, record_id="folder-" + record),
            capture_origin=Origin(installation_id=installation, record_id="capture-" + record),
            candidate_origin=Origin(installation_id=installation, record_id=record),
        )
        imported = import_repository(
            session, claims, request, source, S3ArtifactStore(store.client, store.bucket, root), limits=limits
        )
        return {"candidate_digest": imported.candidate_digest}
