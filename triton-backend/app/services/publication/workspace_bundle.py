"""Freeze the selected task records into the same inputs used by the offline publisher."""

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlmodel import Session

from app.core.canonical import canonical_bytes, digest
from app.exceptions import ConflictError
from app.repositories import engineering_queue, handoffs, lineage, operations, preparation
from app.schemas.candidate_import import ImportedCandidate
from app.schemas.lineage import ReleaseHandoff, ReleaseSource, ServingCandidateV1
from app.schemas.materialization import MaterializationPlan
from app.schemas.publish_destinations import Destination
from app.schemas.serving_metadata import API_VERSION, Resources
from app.schemas.validation import EvidenceEnvelope, ValidationReport
from app.services.candidate_validation import workspace
from app.services.gate_evidence import package_evidence
from app.services.materialization.imports import from_import, repository_prefix
from app.services.operations import dto
from app.services.preparation_settings import effective
from app.services.publication import untested
from app.services.publication.storage import checksum
from app.services.serving_metadata import load_metadata
from app.services.validation import document_digest


def freeze(
    root: Path,
    session: Session,
    claims: dict[str, Any],
    task: UUID,
    identity: str,
    attempt: str | None,
    destination: str,
    config: Destination,
    selected_resources: Resources | None = None,
) -> str:
    imported: ImportedCandidate | None
    if attempt is None:
        if effective(session, task).require_model_validation:
            raise ConflictError("A passing model test is required before publication.")
        candidates, _ = untested.choices(session, task)
        selected = candidates.get(identity)
        if selected is None:
            raise ConflictError("The selected candidate or serving image is no longer available.")
        imported = selected.imported
        image = selected.image
        quotas = selected_resources or config.serving_resources
        if quotas is None:
            raise ConflictError("Choose CPU, RAM and GPUs for this model.")
        plan = from_import(imported, None)
        reference = imported.artifacts.reference
        repository = {
            "uri": f"s3://{reference['bucket']}/{repository_prefix(reference)}",
            "inventoryDigest": imported.candidate.output_inventory,
            "preparedInventoryDigest": imported.candidate.output_inventory,
        }
        models = [model.model_dump(include={"name", "versions"}) for model in imported.models]
        resources = quotas.model_dump(by_alias=True)
        validation: dict[str, Any] = {"status": "not_tested"}
    else:
        options, _ = workspace.choices(session, claims, task)
        option = options.get(identity)
        row = next((r for r in operations.latest_validation_results(session, task) if str(r.id) == attempt), None)
        if not option or not row or not workspace.passing_evidence(option, dto(row)):
            raise ConflictError("Validate this model again before publishing.")
        result = row.result
        if not result.get("envelope") or not result.get("signature"):
            raise ConflictError("Configure the validation signing key and validate this model again.")
        report = ValidationReport.model_validate(result["report"])
        envelope = EvidenceEnvelope.model_validate(result["envelope"])
        if envelope.valid_until <= datetime.now(timezone.utc):
            raise ConflictError("Validation evidence expired. Validate this model again.")
        manifest = option.manifest
        archive = package_evidence(manifest, report, envelope, result["signature"])
        imported = next(
            (
                ImportedCandidate.model_validate(r.result)
                for r in engineering_queue.candidates(session, task)
                if r.result.get("candidate_digest") == option.candidate
            ),
            None,
        )
        if not imported:
            raise ConflictError("The tested candidate is unavailable.")
        (root / "validation-archive.json").write_bytes(archive)
        image = manifest.image
        plan = option.inputs.plan
        repository = manifest.repository.model_dump(mode="json", by_alias=True, exclude_none=True)
        models = [model.model_dump(mode="json") for model in manifest.startup.models]
        if selected_resources and selected_resources != manifest.startup.resources_per_replica:
            raise ConflictError("Validate this model with the selected CPU, RAM and GPUs before publishing.")
        resources = manifest.startup.resources_per_replica.model_dump(mode="json", by_alias=True)
        validation = {"uri": "evidence.json", "digest": document_digest(envelope),
                      "subjects": envelope.subjects.model_dump(mode="json", by_alias=True, exclude_none=True)}
    candidate = imported.candidate
    record = lineage.find(session, candidate.origin.installation_id, candidate.origin.record_id)
    if not record or record.digest != imported.candidate_digest:
        raise ConflictError("The saved candidate lineage is unavailable.")
    release_id = attempt or identity
    if selected_resources:
        release_id = digest([release_id, resources])
    return write_bundle(root, task, release_id, destination, config, candidate, json.loads(record.inventories),
                        image, plan, repository, models, resources, validation, handoff_history(session, task))


def handoff_history(session: Session, task: UUID) -> ReleaseHandoff | None:
    receipts = handoffs.for_tasks(session, [task])
    if not receipts:
        return None
    row = receipts[0]
    request = row.payload["request"]
    task_row = preparation.get(session, task)
    engineer = task_row.assignee_user_id
    people = {task_row.submitter_user_id}
    if engineer:
        people.add(engineer)
    users, _ = engineering_queue.names(session, people, set())
    return ReleaseHandoff(
        source=ReleaseSource(
            submitted_by=users.get(task_row.submitter_user_id),
            engineer=users.get(engineer) if engineer else None,
            training=row.payload.get("training"),
            model_page=request.get("model_page"),
            client_changes=request.get("client_changes"),
        ),
        handoff_id=row.id,
        previous_handoff_id=request.get("previous_handoff_id") or row.payload.get("inferred_handoff_id"),
        revision=request["revision"], breaking_api_change=request.get("breaking_api_change", False),
        mlflow_origin=(request.get("lineage") or {}).get("origin"),
    )


def release_name(models: list[dict[str, Any]]) -> str:
    """Label the primary startup model while retaining its full version suffix."""
    model = models[0]
    base = re.sub("[^a-z0-9]+", "-", model["name"].lower()).strip("-") or "model"
    versions = model["versions"]
    suffix = "-v" + versions[0] if len(versions) == 1 else "-multi-version"
    if len(models) > 1:
        suffix += "-bundle"
    return base[:63 - len(suffix)].rstrip("-") + suffix


def write_bundle(
    root: Path, task: UUID, identity: str, destination: str, config: Destination, candidate: ServingCandidateV1,
    inventories: list[Any], image: str, plan: MaterializationPlan, repository: dict[str, Any],
    models: list[dict[str, Any]], resources: dict[str, Any], validation: dict[str, Any],
    history: ReleaseHandoff | None = None,
) -> str:
    name = release_name(models)
    metadata = {"name": name}
    if config.target_name and not re.fullmatch(r"task-[0-9a-f]{32}", config.target_name):
        metadata["endpointName"] = config.target_name
    if history:
        identity = digest([identity, history.model_dump(mode="json")])
    fingerprint = digest([str(task), identity, destination, name])[7:]
    version = "r-" + fingerprint[:40]
    origin = candidate.origin.model_dump(mode="json")
    ancestry = {
        "schema_version": 1,
        "origin": {**origin, "record_id": version},
        "candidate": origin,
        "candidate_digest": digest(candidate.model_dump(mode="json")),
        "runtime_image": image,
    }

    if history:
        ancestry["handoff"] = history.model_dump(mode="json")
    if origin["installation_id"] != f"workspace-{task}":
        ancestry["task_id"] = str(task)

    def write(filename: str, data: Any) -> bytes:
        raw = canonical_bytes(data)
        (root / filename).write_bytes(raw)
        return raw

    write("candidate.json", candidate.model_dump(mode="json"))
    write("plan.json", plan.model_dump(mode="json"))
    for number, inventory in enumerate(inventories):
        write(f"inventory-{number}.json", inventory)
    # Preserve the lineage artifact digest used by already published bundles.
    lineage_bytes = write("lineage.json", {**ancestry, "replaces_release": None})
    if plan.normalization.version == "identity/v1":
        repository = {k: v for k, v in repository.items() if k != "preparedInventoryDigest"}
    release = write(
        "release.json",
        {
            "apiVersion": API_VERSION,
            "kind": "ServingRelease",
            "metadata": {**metadata, "release": version},
            "spec": {
                "image": image,
                "repository": repository,
                "models": models,
                "resourcesPerReplica": resources,
                **({"repositoryAccess": "direct-s3"} if plan.normalization.version == "identity/v1" else {}),
                "lineageManifest": {"uri": "lineage.json", "digest": checksum(lineage_bytes)},
                "validation": validation,
            },
        },
    )
    write(
        "target.json",
        {
            "apiVersion": API_VERSION,
            "kind": "ServingTarget",
            "metadata": {"name": config.publication_target or "task-" + task.hex},
            "spec": {
                "release": {"uri": "release.json", "digest": load_metadata(release).digest},
                "replicas": 1,
                "credentials": {"modelStorage": config.model_storage_binding, "imageRegistry": config.registry_binding},
                "rollout": {"maxSurge": 0, "maxUnavailable": 1},
            },
        },
    )
    return f"release-{name}.{version}.json"
