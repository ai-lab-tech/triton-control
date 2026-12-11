"""Publication choices derived from saved task artifacts without running a model test."""

from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from sqlmodel import Session

from app.core.canonical import digest
from app.repositories import engineering_queue
from app.schemas.candidate_import import ImportedCandidate
from app.services.publication.images import task_images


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


def choices(
    session: Session, task: UUID
) -> tuple[dict[str, UntestedChoice], Literal["select_model", "build_image"] | None]:
    images = task_images(session, task)
    rows = engineering_queue.candidates(session, task)
    choices = {}
    for row in rows:
        imported = ImportedCandidate.model_validate(row.result)
        if imported.artifacts.kind != "s3":
            continue
        for image in images:
            identity = digest([str(task), imported.candidate_digest, image])
            choices[identity] = UntestedChoice(imported, image)
    if not any(row.result.get("artifacts", {}).get("kind") == "s3" for row in rows):
        return choices, "select_model"
    if not images:
        return choices, "build_image"
    return choices, None
