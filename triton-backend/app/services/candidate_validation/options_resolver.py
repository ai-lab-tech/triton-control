"""Resolve validation options from retained candidates and the configured task inputs."""

from dataclasses import dataclass
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from sqlmodel import Session

from app.core.canonical import digest, inventory_digest
from app.exceptions import ConflictError
from app.repositories import engineering_queue, handoffs, preparation
from app.schemas.candidate_import import ImportedCandidate
from app.schemas.handoffs import MANUAL_REVIEW, passing_criterion
from app.schemas.materialization import StorageBinding
from app.schemas.serving_metadata import Image, Name, Reference, Resources
from app.schemas.validation import Criterion, EvaluatorIdentity, HardwareRuntime, ValidationManifest
from app.services.candidate_validation.workload import REVIEW_CRITERIA, Inputs, perf_evaluator
from app.services.handoffs import evaluation_signature
from app.services.materialization.imports import from_import, repository_prefix
from app.services.preparation_settings import effective
from app.services.publication.images import task_images
from app.services.validation import document_digest


class Evaluation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(min_length=1, max_length=120)
    image: Image | None = None  # Omit to use successful registry builds of this task.
    dataset: Reference | None = None
    expected: Reference | None = None
    criteria: tuple[Criterion, ...] = Field(min_length=1, max_length=100)
    resources: Resources
    targets: tuple[HardwareRuntime, ...] = Field(min_length=1, max_length=100)


class SharedInputs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evaluator: EvaluatorIdentity = Field(default_factory=perf_evaluator)
    claim: Name | None = None
    test_secret: Name | None = None
    storage: StorageBinding

    def for_candidate(self, imported: ImportedCandidate) -> Inputs | None:
        if imported.artifacts.kind != "s3":
            return None
        ref = imported.artifacts.reference
        prefix = repository_prefix(ref)
        if ref["bucket"] != self.storage.bucket or (
            self.storage.prefix and not prefix.startswith(self.storage.prefix + "/")
        ):
            return None
        storage = self.storage.model_copy(update={"prefix": prefix})
        return Inputs(
            evaluator=self.evaluator,
            claim=self.claim,
            test_secret=self.test_secret,
            storage=storage,
            plan=from_import(imported, None),
        )


@dataclass
class Option:
    label: str
    candidate: str
    manifest: ValidationManifest
    inputs: Inputs
    base_manifest: ValidationManifest | None = None


def apply_resources(manifest: ValidationManifest, resources: Resources) -> ValidationManifest:
    targets = manifest.supported_targets
    if resources.gpu_count and any(not target.gpu_model for target in targets):
        raise ConflictError("Select a GPU validation profile to test this model with GPUs.")
    updated = []
    for target in targets:
        changes: dict[str, Any] = {"gpu_count": resources.gpu_count}
        if not resources.gpu_count:
            changes.update(gpu_model=None, driver_version=None, cuda_version=None)
        updated.append(target.model_copy(update=changes))
    startup = manifest.startup.model_copy(update={"resources_per_replica": resources})
    configuration = startup.configuration.model_copy(update={
        "digest": digest(startup.model_dump(mode="json", by_alias=True, exclude={"configuration"})),
    })
    return manifest.model_copy(update={
        "startup": startup.model_copy(update={"configuration": configuration}), "supported_targets": tuple(updated),
    })


def resolve(imported: ImportedCandidate, inputs: Inputs, evaluation: Evaluation) -> ValidationManifest | None:
    if imported.artifacts.kind != "s3":
        return None
    ref = imported.artifacts.reference
    if (ref["bucket"], repository_prefix(ref)) != (inputs.storage.bucket, inputs.storage.prefix):
        return None
    captured = from_import(imported, None)
    if inventory_digest(captured.source_inventory) != inventory_digest(inputs.plan.source_inventory) or set(
        captured.objects
    ) != set(inputs.plan.objects):
        return None
    models = [{"name": model.name, "versions": model.versions} for model in imported.models]
    startup = {"models": models, "resourcesPerReplica": evaluation.resources.model_dump(mode="json", by_alias=True)}
    return ValidationManifest.model_validate(
        {
            "apiVersion": "validation.triton-control/v1alpha1",
            "kind": "ValidationManifest",
            "image": evaluation.image,
            "repository": {
                "uri": f"s3://{inputs.storage.bucket}/{inputs.storage.prefix}",
                "inventoryDigest": inventory_digest(inputs.plan.source_inventory),
                "preparedInventoryDigest": inventory_digest(inputs.plan.prepared_inventory),
            },
            "dataset": evaluation.dataset,
            "expectedOutputs": evaluation.expected,
            "evaluator": inputs.evaluator,
            "criteria": evaluation.criteria,
            "supportedTargets": evaluation.targets,
            "startup": {
                **startup,
                "configuration": {
                    "uri": f"candidates/{imported.candidate_digest[7:]}/startup.json",
                    "digest": digest(startup),
                },
            },
        }
    )


SELECT_MODEL = "Right-click the model folder under Conversion and choose Validate Model."
BUILD_IMAGE = "Build a serving image and push it to the configured registry for this task."


def handoff_evaluation(task: UUID, payload: dict[str, Any], evaluation: Evaluation, manual: bool) -> Evaluation:
    dataset = Reference(uri=f"handoffs/{task}/dataset", digest=payload["dataset"]["file"]["digest"])
    if manual:
        return evaluation.model_copy(update={
            "label": "Engineer review", "criteria": REVIEW_CRITERIA, "dataset": dataset,
            "expected": Reference(uri="builtin/engineer-review", digest=digest(MANUAL_REVIEW)),
        })
    words = passing_criterion(payload["request"].get("acceptance_criteria"))
    if words is None:
        raise ConflictError("Use a measurable passing criterion in the handoff, for example accuracy >= 0.95.")
    criterion = next((c for c in evaluation.criteria if c.metric == words[0] and c.category == "correctness"), None)
    if criterion is None:
        raise ConflictError("The configured evaluator does not measure the handoff's requested metric.")
    threshold = Criterion.model_validate({**criterion.model_dump(by_alias=True), "operator": words[1],
                                         "threshold": words[2]})
    return evaluation.model_copy(update={
        "dataset": dataset,
        "expected": Reference(uri=f"handoffs/{task}/expected", digest=payload["baseline"]["file"]["digest"]),
        "criteria": tuple(threshold if c.metric == criterion.metric else c for c in evaluation.criteria),
    })


def evaluation_problem(imported: ImportedCandidate, inputs: Inputs, evaluation: Evaluation) -> str | None:
    if not evaluation.dataset or not evaluation.expected:
        return "Supply the test inputs and expected results for this model."
    review = evaluation.expected.uri == "builtin/engineer-review"
    if review and evaluation.criteria != REVIEW_CRITERIA:
        return "Engineer review requires a single human-review criterion."
    if inputs.evaluator.code.uri == "builtin/perf_runner.py":
        if sum(len(model.versions) for model in imported.models) != 1:
            return "Select one model version for the standard test."
        if not review and any((c.metric, c.category, c.unit) != ("accuracy", "correctness", "ratio")
                              for c in evaluation.criteria):
            return "The standard test measures accuracy. Choose an accuracy threshold for this task."
    return None


def available(session: Session, task: UUID, binding: Any) -> tuple[dict[str, Option], list[str]]:
    rows = engineering_queue.candidates(session, task)
    missing = [] if rows else [SELECT_MODEL]
    handoff = next(iter(handoffs.for_tasks(session, [task])), None)
    manual = bool(handoff and handoff.payload.get("request", {}).get("acceptance_criteria") == MANUAL_REVIEW)
    keys = ("dataset",) if manual else ("dataset", "baseline")
    if handoff and any(not handoff.payload.get(key) for key in keys):
        if manual:
            return {}, ["Ask the submitter to add test inputs to this handoff."]
        return {}, ["Ask the submitter to add test data and expected outputs to this handoff."]
    if not binding or not binding.immutable:
        return {}, [*missing, "Ask an administrator to configure the validation profile for this installation."]
    data = binding.data or {}
    shared = binding.metadata.name == "validation-defaults"
    options: dict[str, Option] = {}
    try:
        defaults = SharedInputs.model_validate_json(data["inputs.json"]) if shared else None
        scoped = None if shared else Inputs.model_validate_json(data["inputs.json"])
        evaluations: list[Evaluation] = TypeAdapter(Annotated[list[Evaluation], Field(max_length=32)]).validate_json(
            data.get("evaluations.json", "[]")
        )
        images = []
        if any(evaluation.image is None for evaluation in evaluations):
            images = task_images(session, task)
        stale_evaluation = False
        current_evaluation = False
        overrides = preparation.model_resources(session, task)
        for row in reversed(rows):
            imported = ImportedCandidate.model_validate(row.result)
            inputs = defaults.for_candidate(imported) if defaults else scoped
            if inputs is None:
                continue
            if imported.artifacts.reference.get("layout") == "workspace-export":
                inputs = inputs.model_copy(update={"selected_objects": True})
            configured = evaluations
            if handoff:
                payload = handoff.payload
                attached = imported.source_receipt.get("evaluation", {})
                if attached.get("signature") != evaluation_signature(payload) or not all(
                    attached.get(key) and payload.get(key) for key in keys
                ):
                    stale_evaluation = True
                    continue
                if not inputs.test_secret or inputs.test_secret == inputs.storage.secret_name:
                    return {}, ["Ask an administrator to configure separate read access for the test data."]
                current_evaluation = True
                handoff_bytes = sum(payload[key]["file"]["size"] for key in keys)
                if handoff_bytes > effective(session).max_input_gib * 1024**3:
                    missing = ["The handoff test data exceed the configured preparation limit."]
                    continue
                inputs = inputs.model_copy(
                    update={
                        "handoff_input_bytes": handoff_bytes,
                        "evaluation_keys": {
                            "dataset": attached["dataset"],
                            **({} if manual else {"expected": attached["baseline"]}),
                        },
                    }
                )
                if manual:
                    inputs = inputs.model_copy(update={"evaluator": perf_evaluator()})
                configured = []
                for evaluation in evaluations:
                    try:
                        configured.append(handoff_evaluation(task, payload, evaluation, manual))
                    except ConflictError as exc:
                        missing = [exc.detail]
            for evaluation in configured:
                problem = evaluation_problem(imported, inputs, evaluation)
                if problem:
                    missing = [problem]
                    continue
                for image in [evaluation.image] if evaluation.image else images:
                    manifest = resolve(imported, inputs, evaluation.model_copy(update={"image": image}))
                    if manifest:
                        base = manifest
                        override = overrides.get(document_digest(base))
                        if override:
                            manifest = apply_resources(base, Resources.model_validate(override))
                        options[document_digest(manifest)] = Option(
                            evaluation.label, imported.candidate_digest, manifest, inputs, base
                        )
    except (ValidationError, ValueError, KeyError):
        return {}, [*missing, "The retained validation inputs are incomplete or inconsistent."]
    if stale_evaluation and not current_evaluation:
        missing.append("Right-click the folder and choose Validate Model to use the current handoff test data.")
    if not evaluations:
        missing.append("The validation profile needs a dataset, expected outputs and correctness criteria.")
    elif not images and all(e.image is None for e in evaluations):
        missing.append(BUILD_IMAGE)
    elif rows and not options and not missing:
        missing.append("Save the candidate in the versioned S3 repository configured for validation.")
    return options, [] if options else missing
