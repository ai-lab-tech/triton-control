"""Publication choices derived from saved task artifacts without running a model test."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlmodel import Session

from app.core.canonical import digest
from app.exceptions import ConflictError
from app.repositories import builds, engineering_queue
from app.schemas.candidate_import import ImportedCandidate
from app.services.candidates.profiles import matching_read_profiles


@dataclass(frozen=True)
class SourceLocation:
    bucket: str
    prefix: str
    endpoint: str


@dataclass
class UntestedChoice:
    imported: ImportedCandidate
    image: str

    def summary(self, identity: str) -> dict[str, Any]:
        models = [model.model_dump(include={"name", "versions"}) for model in self.imported.models]
        return {
            "identity": identity, "candidateDigest": self.imported.candidate_digest,
            "label": "Not tested", "image": self.image, "models": models,
        }


def choices(session: Session, task: UUID) -> tuple[dict[str, UntestedChoice], list[str]]:
    images = builds.validation_images(session, str(task))
    rows = engineering_queue.candidates(session, task)
    choices = {}
    for row in rows:
        imported = ImportedCandidate.model_validate(row.result)
        if imported.artifacts.kind != "s3":
            continue
        for image in images:
            identity = digest([str(task), imported.candidate_digest, image])
            choices[identity] = UntestedChoice(imported, image)
    missing = []
    if not any(row.result.get("artifacts", {}).get("kind") == "s3" for row in rows):
        missing.append("Save a model candidate in S3 for this task.")
    if not images:
        missing.append("Build and push a serving image for this task.")
    return choices, missing


def source_location(session: Session, claims: dict[str, Any], imported: ImportedCandidate) -> SourceLocation:
    ref = imported.artifacts.reference
    prefix = ref["prefix"] + "/repository"
    endpoints = {
        row.endpoint.rstrip("/") for row in matching_read_profiles(session, claims, ref["bucket"], prefix)
    }
    if len(endpoints) != 1:
        raise ConflictError("The saved candidate needs an unambiguous S3 read profile for its bucket and folder.")
    return SourceLocation(ref["bucket"], prefix, endpoints.pop())
