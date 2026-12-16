"""Publish files from the task workspace directly to the selected model repository."""

import hashlib
import time
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlmodel import Session

from app.core.canonical import digest, inventory_digest
from app.exceptions import BadRequestError, ConflictError
from app.repositories import preparation, task_workspaces
from app.schemas.candidate_import import ModelInventory, PreparedImportRequest
from app.schemas.lineage import InventoryV1, Origin
from app.schemas.materialization import MaterializationPlan, ObjectVersion
from app.schemas.publish_destinations import FolderPreflight, FolderPublish, PublicationPlan
from app.schemas.serving_metadata import Resources
from app.services import publish_destinations
from app.services.candidates.artifacts import CaptureLimits
from app.services.candidates.importer import capture_candidate_record
from app.services.candidates.validation import partition, workspace_models
from app.services.preparation_settings import effective
from app.services.publication import workspace
from app.services.publication.errors import publication_errors
from app.services.publication.images import task_images
from app.services.publication.models import destination_files, model_prefix, require_versioning
from app.services.publication.workspace_bundle import handoff_history, write_bundle
from app.services.triton.config import parse_triton_config_pbtxt, workspace_release_branch


def _settings(
    session: Session, claims: dict[str, Any], task: UUID, request: FolderPreflight
) -> tuple[PublicationPlan, CaptureLimits, Resources, str]:
    plan = publish_destinations.publication_plan(session, claims, task)
    destination = plan.destination
    policy = effective(session, task)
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
    schema = workspace_release_branch(association.configuration.get("image", ""), request.runtime_version)
    if not schema:
        raise BadRequestError("The workspace image must identify its Triton version.")
    return plan, CaptureLimits.from_policy(policy), resources, schema


@publication_errors()
def preflight(session: Session, claims: dict[str, Any], task: UUID, request: FolderPreflight) -> None:
    plan, _, _, _ = _settings(session, claims, task, request)
    if plan.destination.require_s3_versioning:
        with ExitStack() as stack:
            client = workspace.s3_writer(stack, *workspace.writer(session, plan.destination.model_connection))
            require_versioning(client, plan.destination.models.bucket)


def checked_configs(client: Any, bucket: str, prefix: str, plan: MaterializationPlan,
                    models: tuple[ModelInventory, ...], schema: str, limits: CaptureLimits) -> None:
    versions = {obj.path: obj.version_id for obj in plan.objects}
    entries = {entry.path: entry for entry in plan.source_inventory.files}
    for model in models:
        path = model.name + "/config.pbtxt"
        version = versions[path]
        response = client.get_object(Bucket=bucket, Key=prefix + "/" + path,
                                     **({"VersionId": version} if version else {}))
        with response["Body"] as stream:
            content = stream.read(limits.max_config_bytes + 1)
        if (len(content) != entries[path].size or len(content) > limits.max_config_bytes
                or "sha256:" + hashlib.sha256(content).hexdigest() != entries[path].digest):
            raise ConflictError(f"Production config differs from the selected file: {path}")
        config = parse_triton_config_pbtxt(content, schema)
        if config.name and config.name != model.name:
            raise BadRequestError(f"Model {model.name} disagrees with its configured name")
        if model.name + "/model.py" in entries and config.backend != "python":
            raise BadRequestError(f"Root model.py requires the Python backend for {model.name}")


@publication_errors()
def publish_folder(
    session: Session, claims: dict[str, Any], task: UUID, request: FolderPublish, *, prepare: bool
) -> dict[str, Any]:
    plan, limits, resources, schema = _settings(session, claims, task, request)
    destination = plan.destination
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
        checked_configs(client, folder.bucket, prefix, materialization, models, schema, limits)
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
            },
            [m.model_dump(include={"name", "versions"}) for m in models],
            resources.model_dump(by_alias=True),
            {"status": "not_tested"},
            handoff_history(session, task),
        )
        link = workspace.export(
            stack, bundle, session, plan, filename, allow_untested=True, limits=limits
        )
        return workspace.record_release(session, claims, task, request_id, link, filename, plan, None)
