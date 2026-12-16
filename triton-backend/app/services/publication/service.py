"""Offline publication using credentials supplied by the authorized publisher."""

from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.core.canonical import canonical_bytes, digest, inventory_digest
from app.schemas.gate_evidence import EvidenceArchive
from app.schemas.lineage import InventoryV1, ReleaseLineageV1, ServingCandidateV1
from app.schemas.materialization import MaterializationPlan
from app.schemas.publication import PublicationReceipt
from app.schemas.serving_metadata import EmbeddedLineage, NotTested, ServingRelease, ServingTarget
from app.services.candidates.artifacts import CaptureLimits
from app.services.contract_io import parse_json_document
from app.services.gate_evidence import MAX_ARCHIVE_BYTES
from app.services.publication.errors import PublicationError
from app.services.publication.models import promote_models, published_objects
from app.services.publication.storage import MetadataStore, checksum, target_document_name
from app.services.serving_metadata import load_metadata
from app.services.validation import check_release_binding, check_report, document_digest


def read_file(path: Path, limit: int = MAX_ARCHIVE_BYTES) -> bytes:
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise PublicationError(f"Publication input too large: {path.name}")
    return data


def checked_lineage(release: ServingRelease, data: bytes) -> ReleaseLineageV1:
    spec = release.spec
    if checksum(data) != spec.lineage_manifest.digest:
        raise PublicationError("Lineage manifest digest mismatch")
    try:
        lineage = ReleaseLineageV1.model_validate(parse_json_document(data))
    except ValidationError:
        raise PublicationError("Invalid lineage record. Recreate the bundle.") from None
    if (spec.lineage is not None and spec.lineage != lineage
            or lineage.runtime_image != spec.image or lineage.origin == lineage.replaces_release):
        raise PublicationError("Lineage manifest differs from release")
    return lineage


def publish(
    bundle: Path, store: MetadataStore, client: Any, bucket: str, prefix: str,
    limits: CaptureLimits, previous: str | None, *, target_name: str | None = None,
    source_client: Any = None, require_versions: bool = True, allow_untested: bool = False,
    prior_release: ServingRelease | None = None, metadata_only: bool = False, embed_lineage: bool = False,
) -> str:
    original = load_metadata(read_file(bundle / "release.json"))
    target_input = load_metadata(read_file(bundle / "target.json"))
    release, target = original.document, target_input.document
    if not isinstance(release, ServingRelease) or not isinstance(target, ServingTarget):
        raise PublicationError("Expected ServingRelease and ServingTarget")
    if target_name is not None and target.metadata.name != target_name:
        raise PublicationError("The frozen target name differs from the selected task destination")
    if target.spec.release.digest != original.digest:
        raise PublicationError("Target does not select the input release")
    spec = release.spec
    plan = MaterializationPlan.model_validate_json(read_file(bundle / "plan.json"))
    candidate = ServingCandidateV1.model_validate_json(read_file(bundle / "candidate.json"))
    lineage_bytes = read_file(bundle / "lineage.json")
    lineage = checked_lineage(release, lineage_bytes)
    if embed_lineage:
        try:
            embedded = EmbeddedLineage.from_record(lineage)
        except ValueError:
            raise PublicationError("Workspace publication requires a valid task ID. Recreate the bundle.") from None
        if embedded.expand(release.metadata.release, spec.image) != lineage:
            raise PublicationError("Workspace lineage does not match the release origin")
    candidate_data = candidate.model_dump(mode="json")
    if (candidate.origin != lineage.candidate or digest(candidate_data) != lineage.candidate_digest
            or candidate.output_inventory != inventory_digest(plan.source_inventory)
            or spec.repository.inventory_digest != candidate.output_inventory
            or spec.repository.prepared_inventory_digest != inventory_digest(plan.prepared_inventory)
            or spec.repository.materializer_image != plan.materializer_image):
        raise PublicationError("Candidate, plan and release inputs differ")
    archive_bytes = None
    archive = None
    if isinstance(spec.validation, NotTested):
        if spec.resources_per_replica is None:
            raise PublicationError("An untested release requires serving resources")
        if not allow_untested:
            raise PublicationError("This publication requires a tested release")
    else:
        archive_bytes = read_file(bundle / "validation-archive.json")
        archive = EvidenceArchive.model_validate(parse_json_document(archive_bytes))
        if archive.manifest.repository != spec.repository:
            raise PublicationError("Source repository differs from validation input")
        check_release_binding(release, archive.manifest, archive.envelope)
        check_report(archive.manifest, archive.report)
        if archive.report.status != "passed" or archive.envelope.report.digest != document_digest(archive.report):
            raise PublicationError("Archived validation report does not match passing evidence")

    artifacts: dict[str, bytes] = {}

    def retain(data: bytes) -> str:
        key = "artifact-" + checksum(data)[7:] + ".json"
        artifacts[key] = data
        return key

    release_data = release.model_dump(mode="json", by_alias=True, exclude_none=True)
    output = release_data["spec"]
    output.pop("lineage", None)
    if prior_release is not None:
        ref = prior_release.spec.lineage_manifest
        if ref.uri != "artifact-" + ref.digest[7:] + ".json":
            raise PublicationError("Invalid previous lineage reference")
        prior = prior_release.embedded_lineage
        if prior is None:
            prior_bytes = store.read(ref.uri)
            if prior_bytes is None:
                raise PublicationError("Missing previous lineage manifest")
            prior = checked_lineage(prior_release, prior_bytes)
        predecessor = prior.replaces_release if prior.origin == lineage.origin else prior.origin
        lineage = lineage.model_copy(update={"replaces_release": predecessor})
        lineage_bytes = canonical_bytes(lineage.model_dump(mode="json"))
        output["lineageManifest"]["digest"] = checksum(lineage_bytes)
    original = load_metadata(canonical_bytes(release_data))
    output["lineageManifest"]["uri"] = "artifact-" + checksum(lineage_bytes)[7:] + ".json"
    if archive is not None:
        output["validation"]["uri"] = retain(canonical_bytes(archive.envelope.model_dump(mode="json", by_alias=True)))
    if spec.security:
        security = read_file(bundle / "security.json")
        if digest(parse_json_document(security)) != spec.security.digest:
            raise PublicationError("Security evidence digest mismatch")
        output["security"]["uri"] = retain(security)

    inventories = [plan.source_inventory, plan.prepared_inventory]
    for file in sorted(bundle.glob("inventory-*.json")):
        inventories.append(InventoryV1.model_validate_json(read_file(file)))
    index = {inventory_digest(item): retain(canonical_bytes(item.model_dump(mode="json"))) for item in inventories}
    needed = {candidate.derived_from_snapshot.inventory}
    for attempt in candidate.attempts:
        needed.update((attempt.input_inventory, attempt.output_inventory))
    if not needed <= index.keys():
        raise PublicationError("Missing attempt inventory")

    if metadata_only:
        destination, promoted = published_objects(client, bucket, prefix, plan, limits, require_versions)
    else:
        destination, promoted = promote_models(
            client, spec.repository.uri, bucket, prefix, plan, limits,
            source_client=source_client, require_versions=require_versions,
        )
    output["repository"]["uri"] = destination
    if plan.normalization.version == "identity/v1":
        output["repositoryAccess"] = "direct-s3"
        del output["repository"]["preparedInventoryDigest"]
    release_bytes = canonical_bytes(release_data)
    published = load_metadata(release_bytes)
    release_key = f"release-{release.metadata.name}.{release.metadata.release}.json"
    # A retry must reuse an immutable release identity written by an older publisher,
    # including when publication stopped before writing the release or target.
    identity_key = "identity-" + release_key
    saved_identity = store.read(identity_key)
    if saved_identity is not None:
        saved = parse_json_document(saved_identity)
        if saved["release_digest"] != published.digest:
            output["lineage"] = lineage.model_dump(mode="json", exclude_none=True)
            output["repository"]["preparedInventoryDigest"] = spec.repository.prepared_inventory_digest
            release_bytes = canonical_bytes(release_data)
            published = load_metadata(release_bytes)
            if published.digest != saved["release_digest"]:
                raise PublicationError(f"Publication conflict at {identity_key}")
            origin_data = parse_json_document(original.canonical)
            origin_data["spec"]["lineage"] = output["lineage"]
            original = load_metadata(canonical_bytes(origin_data))
            # Legacy workspace bundles declared direct access only after promotion.
            if "artifact-" + original.digest[7:] + ".json" != saved["origin_release"]:
                origin_data["spec"].pop("repositoryAccess", None)
                original = load_metadata(canonical_bytes(origin_data))
    if isinstance(published.document, ServingRelease) and not published.document.spec.lineage:
        release_bytes = published.document.publication_bytes(lineage if embed_lineage else None)
    needs_lineage_file = not embed_lineage or bool(output.get("lineage"))
    if saved_identity is not None and not needs_lineage_file:
        # A retry may retain an older release that still references a separate artifact.
        existing = store.read(release_key)
        if existing is not None:
            stored = load_metadata(existing)
            if stored.digest != published.digest or not isinstance(stored.document, ServingRelease):
                raise PublicationError(f"Publication conflict at {release_key}")
            needs_lineage_file = stored.document.embedded_lineage is None
    if needs_lineage_file:
        retain(lineage_bytes)
    target_data = target.model_dump(mode="json", by_alias=True)
    target_data["spec"]["release"] = {"uri": release_key, "digest": published.digest}
    pointer = load_metadata(canonical_bytes(target_data))
    receipt = {
        "schema_version": 1, "origin_release": retain(original.canonical), "release_digest": published.digest,
        "candidate": retain(canonical_bytes(candidate_data)), "inventories": index,
        "origin_plan": retain(canonical_bytes(plan.model_dump(mode="json"))),
        "published_plan": retain(canonical_bytes(promoted.model_dump(mode="json"))),
        "validation_archive": retain(archive_bytes) if archive_bytes is not None else None,
        "target_digest": pointer.digest,
    }
    receipt_bytes = canonical_bytes(PublicationReceipt.model_validate(receipt).model_dump(mode="json"))
    for key, data in artifacts.items():
        store.write(key, data)
    identity = {key: value for key, value in receipt.items() if key != "target_digest"}
    store.write(identity_key, canonical_bytes(identity))
    origin_key = digest(lineage.origin.model_dump(mode="json"))[7:]
    store.write(f"origin-{origin_key}.json", canonical_bytes(published.digest))
    store.write(release_key, release_bytes)
    store.write("receipt-" + pointer.digest[7:] + ".json", receipt_bytes)
    store.write_target(target_document_name(target.metadata.name), pointer.canonical, previous)
    return pointer.digest
