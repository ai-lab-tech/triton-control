"""Attest reports in the validation controller with its configured issuer identity."""

import os
from datetime import timedelta
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.schemas.validation import EvidenceEnvelope, ValidationReport
from app.services.gate_evidence import signing_message
from app.services.validation import document_digest


def attest(report: ValidationReport) -> dict[str, Any]:
    key_file = os.environ.get("TRITON_VALIDATION_SIGNING_KEY_FILE")
    if not key_file or report.status != "passed":
        return {}
    key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(Path(key_file).read_text().strip()))
    issued = (report.engineer_review and report.engineer_review.reviewed_at) or report.completed_at
    envelope = EvidenceEnvelope.model_validate(
        {
            "apiVersion": report.api_version,
            "kind": "EvidenceEnvelope",
            "issuer": os.environ.get("TRITON_VALIDATION_ISSUER", "development-validation"),
            "policy": {"name": "task-validation", "version": "1"},
            "tools": [{"name": report.evaluator.name, "version": report.evaluator.version}],
            "subjects": report.subjects,
            "report": {"uri": "report.json", "digest": document_digest(report)},
            "issuedAt": issued,
            "validUntil": issued + timedelta(days=1),
        }
    )
    return {
        "envelope": envelope.model_dump(mode="json", by_alias=True),
        "signature": key.sign(signing_message(envelope)).hex(),
    }
