"""Publish files from the task workspace directly to the selected model repository."""

import time
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import UUID

from botocore.exceptions import BotoCoreError, ClientError
from pydantic import ValidationError
from sqlmodel import Session

from app.core.canonical import digest, inventory_digest
from app.exceptions import BadRequestError, ConflictError
from app.repositories import preparation, task_workspaces
from app.schemas.candidate_import import PreparedImportRequest
from app.schemas.lineage import InventoryV1, Origin
from app.schemas.materialization import MaterializationPlan, ObjectVersion
from app.schemas.publish_destinations import FolderPublish
from app.services import publish_destinations
from app.services.candidates.artifacts import CaptureLimits
from app.services.candidates.importer import capture_candidate_record
from app.services.candidates.validation import partition, workspace_models
from app.services.preparation_settings import effective
from app.services.publication import workspace
from app.services.publication.images import task_images
from app.services.publication.models import destination_files, model_prefix, require_versioning
from app.services.publication.workspace_bundle import write_bundle
from app.services.triton.config import _map_triton_version_to_release_branch


def publish_folder(
    session: Session, claims: dict[str, Any], task: UUID, request: FolderPublish, *, prepare: bool
) -> dict[str, Any]:
    try:
        return _publish_folder(session, claims, task, request, prepare)
    except (BotoCoreError, ClientError, OSError, ValueError) as error:
        raise BadRequestError(
            "Publication failed. Check destination access, versioning and model verification before retrying."
        ) from error


def _publish_folder(
    session: Session, claims: dict[str, Any], task: UUID, request: FolderPublish, prepare: bool
) -> dict[str, Any]:
    plan = publish_destinations.publication_plan(session, claims, task)
    destination = plan.destination
    policy = effective(session)
    if policy.require_model_validation:
        raise ConflictError("A passing model test is required before publication.")
    if request.destination_revision != digest(plan.model_dump(mode="json")):
        raise ConflictError("The destination changed. Review it again.")
    resources = request.serving_resources or destination.serving_resources
    if not resources:
        raise ConflictError("Choose CPU, RAM and GPUs for this model.")
    if request.image not in task_images(session, task):
        raise ConflictError("The selected candidate or serving image is no longer available.")
    association = task_workspaces.get(session, task)
    if not association or not association.workspace_id or association.recovery_reason:
        raise ConflictError("Open the assigned task workspace before publishing.")
    configured = association.configuration.get("image", "").split("@")[0].rsplit("/", 1)[-1].partition(":")[2]
    schema = _map_triton_version_to_release_branch(configured) or _map_triton_version_to_release_branch(
        request.runtime_version
    )
    if not schema:
        raise BadRequestError("The workspace image must identify its Triton version.")
    try:
        inventory, _ = partition(InventoryV1(files=tuple(request.files)))
        materialization = MaterializationPlan(
            materializer_image=None,
            source_inventory=inventory,
            prepared_inventory=inventory,
            objects=tuple(ObjectVersion(path=f.path, version_id=None) for f in inventory.files),
        )
    except ValidationError:
        raise BadRequestError("Select a Triton model folder with valid repository paths.") from None
    limits = CaptureLimits(
        max_bytes=policy.max_workspace_storage_gib * 1024**3,
        max_file_bytes=policy.max_workspace_storage_gib * 1024**3,
        deadline_seconds=policy.transfer_timeout_seconds,
    )
    if sum(f.size for f in inventory.files) > limits.max_bytes or any(
        f.size > limits.max_file_bytes or (f.path.endswith("/config.pbtxt") and f.size > limits.max_config_bytes)
        for f in inventory.files
    ):
        raise BadRequestError("Model exceeds the workspace publication size limit.")
    models = workspace_models(inventory, limits)
    identity = digest([str(task), inventory_digest(inventory), request.image, schema, resources.model_dump()])
    request_id = digest([identity, request.destination_revision])
    previous = preparation.publication_receipt(session, task, request_id)
    folder = destination.models
    prefix = model_prefix(folder.prefix, materialization)
    with ExitStack() as stack:
        client = workspace.s3_writer(stack, *workspace.writer(session, destination.model_connection))
        if destination.require_s3_versioning:
            require_versioning(client, folder.bucket)
        uploads, objects = destination_files(client, folder.bucket, prefix, inventory,
                                            time.monotonic() + limits.deadline_seconds, prepare=prepare,
                                            require_versions=destination.require_s3_versioning)
        if previous and not uploads:
            return previous
        if prepare:
            return {"uploads": uploads, "ca_pem": plan.model_writer.ca_pem}
        materialization = materialization.model_copy(update={"objects": tuple(objects)})
        record_id = inventory_digest(inventory)[7:]
        installation = "workspace-" + str(task)
        capture = PreparedImportRequest(
            manual_source_origin=Origin(installation_id=installation, record_id="folder-" + record_id),
            capture_origin=Origin(installation_id=installation, record_id="capture-" + record_id),
            candidate_origin=Origin(installation_id=installation, record_id=record_id),
            triton_version=schema,
        )
        candidate, inventories = capture_candidate_record(capture, inventory)
        bundle = Path(stack.enter_context(TemporaryDirectory()))
        filename = write_bundle(
            bundle,
            task,
            identity,
            request.destination_revision,
            destination,
            candidate,
            [i.model_dump(mode="json") for i in inventories],
            request.image,
            materialization,
            {
                "uri": f"s3://{folder.bucket}/{prefix}/",
                "inventoryDigest": inventory_digest(inventory),
                "preparedInventoryDigest": inventory_digest(inventory),
                "materializerImage": None,
            },
            [m.model_dump(include={"name", "versions"}) for m in models],
            resources.model_dump(by_alias=True),
            {"status": "not_tested"},
        )
        link = workspace.export(
            stack, bundle, session, plan, filename, allow_untested=True, limits=limits
        )
        return workspace.record_release(session, claims, task, request_id, link, filename, plan, None)
