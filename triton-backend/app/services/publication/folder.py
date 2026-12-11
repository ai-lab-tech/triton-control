"""Publish files from the task workspace directly to the selected model repository."""

import base64
import hashlib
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
from app.services.candidates.validation import partition, validate_layout
from app.services.preparation_settings import effective
from app.services.publication import workspace
from app.services.publication.images import task_images
from app.services.publication.models import model_prefix, require_versioning
from app.services.publication.storage import missing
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
    if not destination.materializer_image or not destination.serving_resources:
        raise ConflictError("Set the materializer image and serving resources in the publish destination.")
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
            materializer_image=destination.materializer_image,
            source_inventory=inventory,
            prepared_inventory=inventory,
            objects=tuple(ObjectVersion(path=f.path, version_id=None) for f in inventory.files),
        )
    except ValidationError:
        raise BadRequestError("Select a Triton model folder with valid repository paths.") from None
    limits = CaptureLimits(
        max_bytes=policy.max_workspace_storage_gib * 1024**3,
        max_file_bytes=5 * 1024**3,
        deadline_seconds=policy.transfer_timeout_seconds,
    )
    if sum(f.size for f in inventory.files) > limits.max_bytes or any(
        f.size > limits.max_file_bytes or (f.path.endswith("/config.pbtxt") and f.size > limits.max_config_bytes)
        for f in inventory.files
    ):
        raise BadRequestError("Model exceeds the workspace publication size limit.")
    identity = digest([str(task), inventory_digest(inventory), request.image, schema])
    request_id = digest([identity, request.destination_revision])
    previous = preparation.publication_receipt(session, task, request_id)
    if previous:
        return previous
    folder = destination.models
    prefix = model_prefix(folder.prefix, materialization)
    with ExitStack() as stack:
        client = workspace.s3_writer(stack, *workspace.writer(session, destination.model_connection))
        if destination.require_s3_versioning:
            require_versioning(client, folder.bucket)
        uploads = []
        objects = []
        root = Path(stack.enter_context(TemporaryDirectory()))
        for entry in inventory.files:
            location = {"Bucket": folder.bucket, "Key": prefix + "/" + entry.path}
            try:
                head = client.head_object(**location)
            except ClientError as error:
                if not missing(error):
                    raise
                if not prepare:
                    raise ConflictError("Model upload is incomplete. Choose Publish model again.") from None
                checksum = base64.b64encode(bytes.fromhex(entry.digest[7:])).decode()
                url = client.generate_presigned_url(
                    "put_object",
                    Params={
                        **location,
                        "ContentLength": entry.size,
                        "ChecksumSHA256": checksum,
                        "IfNoneMatch": "*",
                    },
                    ExpiresIn=3600,
                )
                uploads.append({"path": entry.path, "url": url})
                continue
            if head["ContentLength"] != entry.size:
                raise ConflictError("Stored model files differ from the selected folder.")
            if prepare:
                continue
            version = head.get("VersionId")
            if version == "null":
                version = None
            if destination.require_s3_versioning and not version:
                raise ConflictError("The destination requires versioned model files.")
            objects.append(ObjectVersion(path=entry.path, version_id=version))
            if entry.path.endswith("/config.pbtxt"):
                target = root / entry.path
                target.parent.mkdir(parents=True, exist_ok=True)
                with client.get_object(**location, **({"VersionId": version} if version else {}))["Body"] as body:
                    content = body.read(limits.max_config_bytes + 1)
                if len(content) != entry.size or "sha256:" + hashlib.sha256(content).hexdigest() != entry.digest:
                    raise ConflictError("Stored model configuration changed during publication.")
                target.write_bytes(content)
        if prepare:
            return {"uploads": uploads, "ca_pem": plan.model_writer.ca_pem}
        models = validate_layout(root, inventory, schema, {}, limits)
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
                "materializerImage": destination.materializer_image,
            },
            [m.model_dump(include={"name", "versions"}) for m in models],
            destination.serving_resources.model_dump(by_alias=True),
            {"status": "not_tested"},
        )
        link = workspace.export(
            stack, bundle, session, claims, None, plan, filename, allow_untested=True, limits=limits
        )
        return workspace.record_release(session, claims, task, request_id, link, filename, plan, None)
