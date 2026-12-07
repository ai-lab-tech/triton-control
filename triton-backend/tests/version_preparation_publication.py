"""Construct #40 contract-test inputs from an actual registered candidate and #94 manifest."""

import json
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.core.canonical import canonical_bytes
from app.repositories import lineage
from app.schemas.validation import EvidenceEnvelope, ValidationReport
from app.services.candidates.artifacts import CaptureLimits
from app.services.gate_evidence import package_evidence, signing_message
from app.services.publication.service import publish
from app.services.publication.storage import checksum
from app.services.serving_metadata import load_metadata
from app.services.validation import artifact_subjects, document_digest
from tests.test_validation_contracts import ROOT, data


def publish_fixture(session, client, store, folder: Path, candidate, inputs, manifest, label, previous=None):
    """Use synthetic signed passing evidence only for publisher contract conformance."""
    folder.mkdir()

    def write(name, value):
        (folder / (name + ".json")).write_bytes(canonical_bytes(value))

    subjects = artifact_subjects(manifest).model_dump(by_alias=True)
    report_data = data("report-passed")
    report_data.update(manifestDigest=document_digest(manifest), subjects=subjects)
    report = ValidationReport.model_validate(report_data)
    envelope_data = data("evidence")
    envelope_data["subjects"] = subjects
    envelope_data["report"]["digest"] = document_digest(report)
    envelope = EvidenceEnvelope.model_validate(envelope_data)
    key = Ed25519PrivateKey.generate()
    (folder / "validation-archive.json").write_bytes(
        package_evidence(manifest, report, envelope, key.sign(signing_message(envelope)).hex())
    )
    write("candidate", candidate.candidate.model_dump(mode="json"))
    write("plan", inputs.plan.model_dump(mode="json"))
    ref = candidate.candidate.origin
    row = lineage.find(session, ref.installation_id, ref.record_id)
    for i, inventory in enumerate(json.loads(row.inventories)):
        write(f"inventory-{i}", inventory)
    release = data("release")
    release["metadata"]["release"] = label
    spec = release["spec"]
    spec.update(
        repository=manifest.repository.model_dump(by_alias=True),
        image=manifest.image,
        models=[m.model_dump() for m in manifest.startup.models],
    )
    spec["lineage"].update(
        candidate=ref.model_dump(),
        candidate_digest=candidate.candidate_digest,
        origin={"installation_id": "dev", "record_id": label},
        runtime_image=manifest.image,
        replaces_release={"installation_id": "dev", "record_id": previous[0]} if previous else None,
    )
    write("lineage", spec["lineage"])
    spec["lineageManifest"]["digest"] = checksum((folder / "lineage.json").read_bytes())
    spec["validation"].update(subjects=subjects, digest=document_digest(envelope))
    write("release", release)
    target = json.loads((ROOT / "contracts/serving/v1alpha1/fixtures/target.json").read_bytes())
    target["spec"]["release"]["digest"] = load_metadata((folder / "release.json").read_bytes()).digest
    write("target", target)
    return publish(folder, store, client, "production", "serving", CaptureLimits(), previous[1] if previous else None)
