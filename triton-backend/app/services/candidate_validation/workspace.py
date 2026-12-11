"""Resolve the engineer's selection against retained task records before queueing a job."""

from dataclasses import dataclass
from typing import Annotated, Any
from uuid import UUID

from kubernetes import client  # type: ignore[import-untyped]
from kubernetes.client.rest import ApiException  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from sqlmodel import Session

from app.core.canonical import digest, inventory_digest
from app.core.identity import require_user_entity
from app.exceptions import ConflictError, ServiceUnavailableError
from app.repositories import engineering_queue, handoffs, operations
from app.schemas.candidate_import import ImportedCandidate
from app.schemas.handoffs import passing_criterion
from app.schemas.lineage import Digest
from app.schemas.materialization import MaterializerPolicy, StorageBinding
from app.schemas.operations import OperationResponse
from app.schemas.serving_metadata import Image, Name, Reference, Resources
from app.schemas.validation import Criterion, EvaluatorIdentity, HardwareRuntime, ValidationManifest, ValidationReport
from app.services.builds.access import task_scope
from app.services.candidate_validation import attempts
from app.services.candidate_validation.execution import approved_binding, validation_namespace
from app.services.candidate_validation.workload import Inputs
from app.services.handoffs import evaluation_signature
from app.services.kubernetes_client import api_client
from app.services.materialization.imports import from_import
from app.services.operations import dto, service
from app.services.preparation_settings import effective
from app.services.publication import untested
from app.services.publication.images import task_images
from app.services.validation import check_report, document_digest


class Evaluation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(min_length=1, max_length=120)
    image: Image | None = None  # Omit to use successful registry builds of this task.
    dataset: Reference
    expected: Reference
    criteria: tuple[Criterion, ...] = Field(min_length=1, max_length=100)
    resources: Resources
    targets: tuple[HardwareRuntime, ...] = Field(min_length=1, max_length=100)


class SharedInputs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evaluator: EvaluatorIdentity
    claim: Name
    policy: MaterializerPolicy
    storage: StorageBinding

    def for_candidate(self, imported: ImportedCandidate) -> Inputs | None:
        if imported.artifacts.kind != "s3":
            return None
        ref = imported.artifacts.reference
        prefix = ref["prefix"] + "/repository"
        if ref["bucket"] != self.storage.bucket or (
            self.storage.prefix and not prefix.startswith(self.storage.prefix + "/")
        ):
            return None
        storage = self.storage.model_copy(update={"prefix": prefix})
        return Inputs(
            evaluator=self.evaluator,
            claim=self.claim,
            policy=self.policy,
            storage=storage,
            plan=from_import(imported, self.policy.image),
        )


@dataclass
class Option:
    label: str
    candidate: str
    manifest: ValidationManifest
    inputs: Inputs


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    identity: Digest


def resolve(imported: ImportedCandidate, inputs: Inputs, evaluation: Evaluation) -> ValidationManifest | None:
    if imported.artifacts.kind != "s3":
        return None
    ref = imported.artifacts.reference
    if (ref["bucket"], ref["prefix"] + "/repository") != (inputs.storage.bucket, inputs.storage.prefix):
        return None
    captured = from_import(imported, inputs.policy.image)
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
                "materializerImage": inputs.policy.image,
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


def available(session: Session, task: UUID, binding: Any) -> tuple[dict[str, Option], list[str]]:
    rows = engineering_queue.candidates(session, task)
    missing = [] if rows else [SELECT_MODEL]
    handoff = next(iter(handoffs.for_tasks(session, [task])), None)
    if handoff and (not handoff.payload.get("dataset") or not handoff.payload.get("baseline")):
        return {}, ["Ask the submitter to add test data and expected outputs to this handoff."]
    if not binding or not binding.immutable:
        return {}, [*missing, "The installation needs a validation profile with a runtime, evaluator and test inputs."]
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
        for row in reversed(rows):
            imported = ImportedCandidate.model_validate(row.result)
            inputs = defaults.for_candidate(imported) if defaults else scoped
            if inputs is None:
                continue
            configured = evaluations
            if handoff:
                payload = handoff.payload
                attached = imported.source_receipt.get("evaluation", {})
                if attached.get("signature") != evaluation_signature(payload) or not all(
                    attached.get(key) and payload.get(key) for key in ("dataset", "baseline")
                ):
                    stale_evaluation = True
                    continue
                current_evaluation = True
                handoff_bytes = sum(payload[key]["file"]["size"] for key in ("dataset", "baseline"))
                if handoff_bytes > effective(session).max_input_gib * 1024**3:
                    missing = ["The handoff test data exceed the configured preparation limit."]
                    continue
                inputs = inputs.model_copy(update={
                    "handoff_input_bytes": handoff_bytes,
                    "evaluation_keys": {"dataset": attached["dataset"], "expected": attached["baseline"]},
                })
                configured = []
                for evaluation in evaluations:
                    words = passing_criterion(payload["request"].get("acceptance_criteria"))
                    if words is None:
                        missing = ["Use a measurable passing criterion in the handoff, for example accuracy >= 0.95."]
                        continue
                    criterion = next(
                        (c for c in evaluation.criteria if c.metric == words[0] and c.category == "correctness"), None
                    )
                    if criterion is None:
                        missing = ["The configured evaluator does not measure the handoff's requested metric."]
                        continue
                    threshold = Criterion.model_validate(
                        {**criterion.model_dump(by_alias=True), "operator": words[1], "threshold": words[2]}
                    )
                    configured.append(
                        evaluation.model_copy(
                            update={
                                "dataset": Reference(
                                    uri=f"handoffs/{task}/dataset", digest=payload["dataset"]["file"]["digest"]
                                ),
                                "expected": Reference(
                                    uri=f"handoffs/{task}/expected", digest=payload["baseline"]["file"]["digest"]
                                ),
                                "criteria": tuple(
                                    threshold if c.metric == criterion.metric else c for c in evaluation.criteria
                                ),
                            }
                        )
                    )
            for evaluation in configured:
                for image in [evaluation.image] if evaluation.image else images:
                    manifest = resolve(imported, inputs, evaluation.model_copy(update={"image": image}))
                    if manifest:
                        options[document_digest(manifest)] = Option(
                            evaluation.label, imported.candidate_digest, manifest, inputs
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


def choices(session: Session, claims: dict[str, Any], task: UUID) -> tuple[dict[str, Option], list[str]]:
    task_scope(claims, task)
    service.authorize(session, require_user_entity(session, claims), operations.VALIDATION_KIND, str(task), "read")
    try:
        namespace = validation_namespace()
    except ValueError:
        if effective(session).require_model_validation:
            return {}, [
                "Publishing is blocked. Configure a validation namespace or ask an admin to turn off "
                "“Validate model before publishing” in Settings → Model preparation."
            ]
        return {}, ["To run this optional test, ask an administrator to configure the test namespace."]
    try:
        with api_client() as api:
            binding = approved_binding(client.CoreV1Api(api), task, namespace)
    except ApiException:
        raise ServiceUnavailableError("Could not read the validation inputs. Refresh to retry.") from None
    return available(session, task, binding)


def passing_evidence(option: Option, attempt: OperationResponse) -> bool:
    if attempt.state != "succeeded" or attempt.result.get("manifestDigest") != document_digest(option.manifest):
        return False
    try:
        report = ValidationReport.model_validate(attempt.result.get("report"))
        check_report(option.manifest, report)
        return report.status == "passed" and document_digest(report) == attempt.result.get("reportDigest")
    except ValueError:
        return False


def overview(session: Session, claims: dict[str, Any], task: UUID, *, manual_test: bool = False) -> dict[str, Any]:
    if not manual_test and not effective(session).require_model_validation:
        task_scope(claims, task)
        service.authorize(session, require_user_entity(session, claims), operations.VALIDATION_KIND, str(task), "read")
        candidates, next_action = untested.choices(session, task)
        messages = {
            "select_model": "Choose the prepared model folder under Conversion in the task workspace.",
            "build_image": "This task needs a serving image in the registry. Choose Build serving image.",
        }
        missing = [messages[next_action]] if next_action else []
        return {
            "validationRequired": False, "nextAction": next_action,
            "untestedChoices": [item.summary(key) for key, item in candidates.items()],
            "choices": [], "attempts": attempts.history(session, claims, task, 25, 0), "missing": missing,
        }
    options, missing = choices(session, claims, task)
    history = attempts.history(session, claims, task, 25, 0, identify_manifest=True)
    # Recent history is paged. A selected candidate may have last run much earlier.
    recent_ids = {attempt.id for attempt in history}
    latest = {}
    for row in operations.latest_validation_results(session, task):
        key = "sha256:" + row.payload_hash
        if key in options and passing_evidence(options[key], dto(row)):
            latest[key] = row.id
            if row.id not in recent_ids:
                history.append(dto(row))
    next_action = "select_model" if SELECT_MODEL in missing else None
    if missing == [BUILD_IMAGE]:
        next_action = "build_image"
    return {
        "missing": missing,
        "nextAction": next_action,
        "choices": [
            {
                "identity": key,
                "label": option.label,
                "candidateDigest": option.candidate,
                "manifest": option.manifest.model_dump(mode="json", by_alias=True),
                "passingAttempt": latest.get(key),
            }
            for key, option in options.items()
        ],
        "attempts": history,
    }


def start(session: Session, claims: dict[str, Any], task: UUID, selection: Selection, key: str) -> OperationResponse:
    options, _ = choices(session, claims, task)
    option = options.get(selection.identity)
    if option is None:
        raise ConflictError("The selected validation inputs changed. Refresh and select the current candidate.")
    attempt = attempts.submit(session, claims, task, option.manifest, key)
    return attempts.with_manifest(attempt, selection.identity)
