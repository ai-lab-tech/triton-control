"""Resolve a task's captured source, authorized predecessor and development exports."""

import os
from contextlib import ExitStack
from typing import Any
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session

from app.core import installation_policy
from app.core.canonical import digest, inventory_digest
from app.db.entities import CandidateImportEntity, HandoffEntity
from app.exceptions import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from app.repositories import candidate_imports, conversion_exports, engineering_queue, handoffs, s3_profiles
from app.schemas.candidate_import import ImportedCandidate, PreparedImportRequest
from app.schemas.handoffs import HandoffRequest, ResolvedInput, ResolvedRepository
from app.schemas.lineage import EngineeringAttempt, InventoryV1, Origin, Snapshot
from app.services.builds.contexts_storage import ContextStore
from app.services.candidates.artifacts import CaptureLimits, S3ArtifactStore
from app.services.candidates.importer import authorize_import, import_repository
from app.services.candidates.profiles import source_from_profile
from app.services.candidates.validation import partition
from app.services.candidates.version_assembly import SavedModel, VersionAssembly
from app.services.preparation_settings import effective


class VersionSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_export: UUID | None = None
    model: str = Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
    predecessor: Origin | None = None
    predecessor_export: UUID | None = None


class AssembleVersions(VersionSelection):
    current_export: UUID
    expected_revision: int = Field(ge=1)
    include_previous: bool
    version: str = Field(pattern=r"^[1-9][0-9]{0,18}$")
    triton_release: str = Field(pattern=r"^[0-9]{2}\.[0-9]{2}$")
    config: str = Field(min_length=1, max_length=1024**2)


def _handoff(session: Session, claims: dict[str, Any], task: UUID) -> HandoffEntity:
    installation_policy.require("development_jobs")
    if claims.get("token_use") or (claims.get("build_task_id") and claims["build_task_id"] != str(task)):
        raise ForbiddenError("Use an interactive engineering session")
    authorize_import(session, claims, task, None, lock=False)
    rows = handoffs.for_tasks(session, [task])
    if len(rows) != 1:
        raise ConflictError("Version preparation requires a captured model handoff")
    return rows[0]


def _predecessors(session: Session, request: HandoffRequest) -> list[CandidateImportEntity]:
    rows = []
    if request.previous_handoff_id:
        previous = handoffs.get(session, request.previous_handoff_id)
        rows.extend(engineering_queue.candidates(session, previous.task_id))
    if request.lineage:
        previous_model = request.lineage.previous_serving_model
        if previous_model:
            origin = previous_model.candidate_origin or Origin(
                installation_id=previous_model.installation_id, record_id=previous_model.model_uri
            )
            row = candidate_imports.find(session, origin.installation_id, origin.record_id)
            variants = [row] if row else []
            if not previous_model.candidate_origin:
                variants.extend(
                    candidate_imports.for_source(session, previous_model.installation_id, previous_model.model_uri)
                )
            rows.extend(match for match in variants if match not in rows)
    return rows


def choices(session: Session, claims: dict[str, Any], task: UUID) -> list[dict[str, Any]]:
    handoff = _handoff(session, claims, task)
    options = []
    for row in _predecessors(session, HandoffRequest.model_validate(handoff.payload["request"])):
        if not row.task_id:
            continue
        try:
            authorize_import(session, claims, row.task_id, None, lock=False, allow_cancelled=True)
        except ForbiddenError:
            continue
        options.append(
            {
                "origin": {"installation_id": row.installation_id, "record_id": row.record_id},
                "digest": row.candidate_digest,
                "models": row.result["models"],
                "exports": [r for r in conversion_exports.statuses(session, row.task_id) if r["status"] == "verified"],
            }
        )
    return options


def _previous(
    session: Session, claims: dict[str, Any], request: HandoffRequest, selection: VersionSelection
) -> ImportedCandidate | None:
    if selection.predecessor is None:
        if selection.predecessor_export:
            raise BadRequestError("Select the predecessor candidate for this export")
        return None
    for row in _predecessors(session, request):
        if row.task_id and (row.installation_id, row.record_id) == (
            selection.predecessor.installation_id,
            selection.predecessor.record_id,
        ):
            authorize_import(session, claims, row.task_id, None, lock=False, allow_cancelled=True)
            return ImportedCandidate.model_validate(row.result)
    raise ForbiddenError("Predecessor is unavailable for this handoff")


def _saved(
    session: Session,
    claims: dict[str, Any],
    stack: ExitStack,
    task: UUID,
    export: UUID,
    model: str,
    limits: CaptureLimits,
) -> SavedModel:
    event = conversion_exports.latest_event(session, task, export, verified_only=True)
    if event is None:
        raise NotFoundError("Verified conversion export missing on the selected task")
    receipt = event.changes
    profile = s3_profiles.get(session, receipt["profile_id"])
    if not profile or profile.publication_only or profile.endpoint != receipt["endpoint"]:
        raise ConflictError("The saved development storage binding has changed")
    source = source_from_profile(session, claims, receipt["profile_id"], f"task-conversions/{task}/{export}")
    stack.callback(source.client.close)
    if (source.bucket, source.prefix.rstrip("/")) != (receipt["bucket"], receipt["prefix"]):
        raise ConflictError("The saved development storage location has changed")
    return SavedModel.from_receipt(receipt, ContextStore(source.client, source.bucket), model, limits)


def _verified_previous(
    session: Session,
    claims: dict[str, Any],
    stack: ExitStack,
    previous: ImportedCandidate | None,
    selection: VersionSelection,
    limits: CaptureLimits,
) -> SavedModel:
    if not previous or not previous.task_id or not selection.predecessor_export:
        raise ConflictError("Select the verified predecessor conversion or prepare the new version alone")
    saved = _saved(session, claims, stack, previous.task_id, selection.predecessor_export, selection.model, limits)
    repository, _ = partition(saved.inventory())
    if inventory_digest(repository) != previous.candidate.output_inventory:
        raise ConflictError("The selected saved export differs from the predecessor candidate inventory")
    return saved


def configuration(session: Session, claims: dict[str, Any], task: UUID, selection: VersionSelection) -> dict[str, str]:
    handoff = _handoff(session, claims, task)
    request = HandoffRequest.model_validate(handoff.payload["request"])
    limits = CaptureLimits()
    with ExitStack() as stack:
        previous = _previous(session, claims, request, selection)
        if selection.predecessor_export:
            source = _verified_previous(session, claims, stack, previous, selection, limits)
        elif selection.current_export:
            source = _saved(session, claims, stack, task, selection.current_export, selection.model, limits)
        else:
            raise BadRequestError("Select a verified conversion")
        try:
            content = source.config(selection.model, limits).decode("utf-8")
        except UnicodeDecodeError:
            raise ConflictError("Saved config.pbtxt must contain UTF-8 text") from None
        session.expire_all()
        authorize_import(session, claims, task, None, lock=False)
        if previous:
            authorize_import(session, claims, previous.task_id, None, lock=False, allow_cancelled=True)
        return {"config": content}


def assemble(session: Session, claims: dict[str, Any], task: UUID, selection: AssembleVersions) -> ImportedCandidate:
    handoff = _handoff(session, claims, task)
    authorize_import(session, claims, task, selection.expected_revision, lock=False)
    payload = handoff.payload
    request = HandoffRequest.model_validate(payload["request"])
    captured = (
        ResolvedRepository.model_validate(payload["source"])
        if "files" in payload["source"]
        else ResolvedInput.model_validate(payload["source"])
    )
    if isinstance(captured, ResolvedRepository):
        source_model = request.conversion_model or captured.source.model
        if not source_model:
            folders = {
                (p[0], p[1])
                for item in captured.files
                if len(p := item.file.path.split("/")) >= 3 and p[1].isascii() and p[1].isdigit()
            }
            if len(folders) != 1 or next(iter(folders))[1] != selection.version:
                raise ConflictError("Ask the scientist to select the Triton version folder in a revised handoff")
        elif selection.version not in source_model.versions:
            raise ConflictError("Requested version differs from the scientist's handoff selection")
    snapshot = Snapshot.model_validate(payload["source_snapshot"])
    source_inventory = InventoryV1(
        files=tuple(f.file for f in captured.files) if isinstance(captured, ResolvedRepository) else (captured.file,)
    )
    settings = effective(session)
    limits = CaptureLimits(
        max_bytes=settings.max_workspace_storage_gib * 1024**3, deadline_seconds=settings.transfer_timeout_seconds
    )
    installation = os.getenv("TRITON_INSTALLATION_ID") or os.getenv("TASK_WORKSPACE_INSTALLATION_ID")
    if not installation:
        raise ConflictError("Configure a stable installation ID before registering candidates")
    identity = uuid5(task, digest(selection.model_dump(mode="json")))

    def origin(label: str) -> Origin:
        return Origin(installation_id=installation, record_id=f"{identity}/{label}")

    with ExitStack() as stack:
        current = _saved(session, claims, stack, task, selection.current_export, selection.model, limits)
        previous = _previous(session, claims, request, selection)
        reuse = (
            _verified_previous(session, claims, stack, previous, selection, limits)
            if selection.include_previous
            else None
        )
        assembled = VersionAssembly(
            current,
            reuse,
            selection.model,
            selection.version,
            selection.config.encode(),
            selection.triton_release,
            limits,
        )
        converted, _ = partition(current.inventory())
        combined, _ = partition(assembled.inventory)
        converted_digest = inventory_digest(converted)
        operation = PreparedImportRequest(
            task_id=task,
            expected_task_revision=selection.expected_revision,
            candidate_origin=origin("candidate"),
            capture_origin=origin("import"),
            source_snapshot=snapshot,
            triton_version=selection.triton_release,
            previous_serving_candidate=selection.predecessor,
            prior_inventories=(source_inventory, converted),
            attempts=(
                EngineeringAttempt(
                    origin=Origin(installation_id=installation, record_id=str(selection.current_export)),
                    operation="conversion",
                    input_inventory=snapshot.inventory,
                    output_inventory=converted_digest,
                    tool="task-workspace",
                ),
                EngineeringAttempt(
                    origin=origin("assembly"),
                    operation="packaging",
                    input_inventory=converted_digest,
                    output_inventory=inventory_digest(combined),
                    tool="triton-control.version-assembly/v1",
                ),
            ),
        )
        # The destination stays within the authenticated Task 2 development profile.
        profile_root = current.receipt["prefix"].removesuffix(f"task-conversions/{task}/{selection.current_export}")
        store = S3ArtifactStore(current.store.client, current.store.bucket, profile_root + "candidate-imports")
        try:
            result = import_repository(session, claims, operation, assembled, store, limits=limits, commit=False)
            if previous:
                authorize_import(session, claims, previous.task_id, None, lock=True, allow_cancelled=True)
            session.commit()
            return result
        except Exception:
            session.rollback()
            raise
