"""Explicit handoffs: one atomic receipt, task, event and recipient notifications."""

from typing import Any, Callable
from uuid import UUID, uuid4

from sqlmodel import Session

from app.core import installation_policy
from app.core.identity import require_user_entity
from app.db.entities import HandoffEntity, HandoffNotificationEntity
from app.exceptions import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from app.repositories import handoffs as repository
from app.repositories import preparation as tasks
from app.repositories import teams
from app.schemas.handoffs import (
    MANUAL_REVIEW,
    EvaluationUpdate,
    HandoffReceipt,
    HandoffRequest,
    HandoffSubmissionPolicy,
    NotificationDTO,
    PreviousHandoff,
    RepositoryHistory,
    ResolvedInput,
    ResolvedRepository,
    S3Input,
    S3RepositoryInput,
    missing_evaluation_inputs,
    passing_criterion,
)
from app.schemas.lineage import InventoryV1, Origin, Snapshot
from app.schemas.preparation import TaskCreate
from app.services import handoff_repositories, handoff_sources, preparation, task_workspace_access
from app.services.lineage import digest, inventory_digest
from app.services.mlflow import training_summary
from app.services.preparation_settings import effective, recorded, requirements


def _handoff_access(session: Session, claims: dict[str, Any]) -> tuple[int, bool]:
    if claims.get("token_use"):
        raise ForbiddenError("An interactive user credential is required for handoffs")
    actor, admin, role = preparation._actor(session, claims)
    if role not in {"member", "admin"}:
        raise ForbiddenError("Member or admin role required")
    return actor, admin


def _actor(session: Session, claims: dict[str, Any]) -> int:
    return _handoff_access(session, claims)[0]


def _receipt(session: Session, claims: dict[str, Any], row: HandoffEntity) -> HandoffReceipt:
    task = preparation.get_task(session, claims, row.task_id)
    payload = {**row.payload, "requirements": recorded(session, effective(session), row.payload)}
    # Older folder receipts used the first task ID implicitly when publishing.
    source = payload["request"]["source"]
    if source.get("kind") == "s3_repository" and not source.get("model") and not payload["request"].get("lineage"):
        payload.setdefault("api_target_id", str(row.task_id))
    actor = _actor(session, claims)
    engineer = actor in teams.eligible_user_ids(session, task.assigned_team_id)
    active = task.state != "cancelled"
    denial = task_workspace_access.workspace_denial(
        task, assigned=engineer and task.assignee_user_id == actor, has_snapshot=False,
    )
    return HandoffReceipt(
        id=row.id, task=task, created_at=row.created_at,
        can_update_test_data=active and task.submitter_user_id == actor,
        can_claim=active and engineer and task.assignee_user_id is None,
        can_open_workspace=denial is None, **payload,
    )


def get(session: Session, claims: dict[str, Any], handoff_id: UUID) -> HandoffReceipt:
    _actor(session, claims)
    return _receipt(session, claims, repository.get(session, handoff_id))


def folder_history(session: Session, claims: dict[str, Any], source: S3RepositoryInput,
                   model: str, versions: list[str], installation: str) -> RepositoryHistory:
    actor, admin = _handoff_access(session, claims)
    memberships = [] if admin else list(tasks.eligible_members(session, actor_id=actor))
    config, bucket, key = handoff_sources.authorize(session, source)
    rows = repository.folder_history(
        session, installation, config["s3_endpoint"] or "", bucket, key, actor, memberships, admin=admin,
    )
    # Each API contributes its newest receipt. For legacy duplicates prefer
    # the closest compatible version, then the most recent submission.
    closest: PreviousHandoff | None = None
    seen = set()
    for row in rows:
        request = row.payload["request"]
        files = row.payload["source"]["files"]
        prior = handoff_repositories.single_model(item["file"]["path"] for item in files)
        if not prior or prior[0] != model:
            continue
        if request["origin"]["installation_id"] != installation:
            # Only follow an explicit bridge to an accessible MLflow predecessor.
            previous_id = UUID(request["previous_handoff_id"])
            try:
                previous = get(session, claims, previous_id)
            except (ForbiddenError, NotFoundError):
                continue
            if not (previous.request.lineage or previous.request.origin.record_id.startswith("models:/")):
                continue
        target = row.payload.get("api_target_id") or str(row.task_id)
        if target not in seen:
            seen.add(target)
            latest = prior[1][-1]
            if int(latest) <= int(versions[-1]) and (closest is None or int(latest) > int(closest.version)):
                closest = PreviousHandoff(id=row.id, title=request["title"], version=latest, created_at=row.created_at)
        # A reset or explicit link supersedes all earlier targets for this model.
        # Its target may have already contributed a newer version above.
        if request.get("new_model") or request.get("previous_handoff_id"):
            break
    return RepositoryHistory(model=model, versions=versions, previous=[closest] if closest else [])


def instance_predecessors(
    session: Session, claims: dict[str, Any], instance_id: int, model: str, version: int,
) -> list[PreviousHandoff]:
    installation_policy.require("development_jobs")
    actor, admin = _handoff_access(session, claims)
    memberships = [] if admin else list(tasks.eligible_members(session, actor_id=actor))
    return repository.instance_predecessors(
        session, instance_id, model, version, actor, memberships, admin=admin,
    )


def submission_policy(session: Session, claims: dict[str, Any],
                      versioning: bool | None = None) -> HandoffSubmissionPolicy:
    installation_policy.require("development_jobs")
    _actor(session, claims)
    limits = effective(session)
    return HandoffSubmissionPolicy(
        versioning_optional=limits.require_s3_versioning == "optional",
        validation_optional=limits.require_model_validation == "optional",
        **requirements(limits, versioning).model_dump(),
    )


def evaluation_signature(payload: dict[str, Any]) -> str:
    return digest([payload[key]["file"]["digest"] if payload.get(key) else None for key in ("dataset", "baseline")]
                  + [payload["request"].get("acceptance_criteria")])


def update_evaluation(
    session: Session, claims: dict[str, Any], handoff_id: UUID, data: EvaluationUpdate
) -> HandoffReceipt:
    installation_policy.require("development_jobs")
    actor = _actor(session, claims)
    row = repository.get(session, handoff_id)
    task = tasks.get(session, row.task_id)
    if task.submitter_user_id != actor:
        raise ForbiddenError("Only the submitter can update the handoff test data")
    policy = recorded(session, effective(session), row.payload)
    if policy.require_model_validation and not passing_criterion(data.acceptance_criteria):
        raise BadRequestError("Enter a passing criterion such as accuracy >= 0.95.")
    dataset = handoff_sources.resolve(session, data.dataset, require_versioning=policy.require_s3_versioning)
    if data.baseline is None and data.acceptance_criteria != MANUAL_REVIEW:
        raise BadRequestError("Supply the expected results or choose engineer review.")
    baseline = (handoff_sources.resolve(session, data.baseline, require_versioning=policy.require_s3_versioning)
                if data.baseline else None)
    task = tasks.get(session, row.task_id, lock=True)
    session.refresh(task)
    if task.revision != data.expected_revision or task.state == "cancelled":
        raise ConflictError("The task changed. Reload before updating test data.")
    for item in (dataset, baseline):
        if item is None:
            continue
        config, bucket, key = handoff_sources.authorize(session, item.source)
        if (config["s3_endpoint"], bucket, key) != (item.endpoint, item.bucket, item.key):
            raise ConflictError("Test data profile changed. Reload and retry.")
    total = sum(item["file"]["size"] for item in row.payload["source"].get("files", [row.payload["source"]]))
    if total + dataset.file.size + (baseline.file.size if baseline else 0) > effective(session).max_input_gib * 1024**3:
        raise BadRequestError("Combined inputs exceed the configured workspace input size limit")
    supplement: dict[str, Any] = {
        "request": data.model_dump(mode="json", exclude={"expected_revision"}),
        "dataset": dataset.model_dump(mode="json"),
        "baseline": baseline.model_dump(mode="json") if baseline else None,
    }
    supplement["request_digest"] = digest({**row.payload["request"], **supplement["request"]})
    repository.save_evaluation(session, handoff_id, supplement)
    task.missing_inputs = sorted(
        set(task.missing_inputs)
        - {"evaluation_dataset", "baseline", "acceptance_criteria", "expected_behavior"}
    )
    task.revision += 1
    tasks.add_event(
        session,
        task,
        actor,
        "test_data_updated",
        {
            "dataset": dataset.file.digest,
            "expected_results": baseline.file.digest if baseline else None,
            "criteria": data.acceptance_criteria,
        },
    )
    session.add(task)
    engineers = teams.eligible_user_ids(session, task.assigned_team_id)
    repository.notify(session, row.id, [user for user in engineers if user != actor])
    session.commit()
    return get(session, claims, handoff_id)


def _selection(source: S3Input | S3RepositoryInput, endpoint: str | None, bucket: str, key: str) -> dict[str, Any]:
    result: dict[str, Any] = {"kind": source.kind, "endpoint": endpoint, "bucket": bucket, "key": key}
    if isinstance(source, S3Input):
        result.update(version_id=source.version_id, expected_digest=source.expected_digest)
    elif source.model:
        result["model"] = {"name": source.model.name, "versions": sorted(source.model.versions)}
        others = repository.companions(source.model_dump())
        if len(others) == 1:
            result["additional_model"] = others[0]
        elif others:
            result["additional_models"] = others
    return result


def _selectors(session: Session, request: HandoffRequest) -> dict[str, Any]:
    """Compare intent using authorized locations, not mutable credential/profile labels."""
    payload = request.model_dump(mode="json")
    payload["origin"] = {"installation_id": request.origin.installation_id}
    for name in ("source", "dataset", "baseline"):
        source = getattr(request, name)
        if source is not None:
            config, bucket, key = handoff_sources.authorize(session, source)
            payload[name] = _selection(source, config["s3_endpoint"], bucket, key)
    return payload


def _reuse(
    session: Session, claims: dict[str, Any], row: HandoffEntity, selectors: dict[str, Any],
) -> HandoffReceipt:
    receipt = _receipt(session, claims, row)
    original = receipt.request.model_dump(mode="json")
    original["origin"] = {"installation_id": receipt.request.origin.installation_id}
    for name in ("source", "dataset", "baseline"):
        captured = getattr(receipt, name)
        if captured is not None:
            original[name] = _selection(captured.source, captured.endpoint, captured.bucket, captured.key)
    if receipt.request.lineage:
        # Authorized storage relocation must not create a new source identity.
        original["source"] = selectors["source"]
    if digest(original) != digest(selectors):
        raise ConflictError("Handoff source and revision already contain different content; submit a new revision")
    return receipt


def _previous(session: Session, claims: dict[str, Any], request: HandoffRequest) -> UUID | None:
    if request.previous_handoff_id is None:
        return None
    previous = get(session, claims, request.previous_handoff_id)
    if previous.request.origin.installation_id != request.origin.installation_id:
        raise ConflictError("A handoff revision must retain its origin installation")
    different_models = request.lineage and previous.request.lineage and request.origin != previous.request.origin
    if previous.request.revision == request.revision and not different_models:
        raise ConflictError("A revised handoff requires a new submission revision")
    return previous.api_target_id or previous.task.id


def submit(session: Session, claims: dict[str, Any], request: HandoffRequest, *,
           checkpoint: Callable[[int], None] | None = None,
           publish: Callable[[Session, UUID], None] | None = None) -> HandoffReceipt:
    installation_policy.require("development_jobs")
    try:
        _actor(session, claims)
        _previous(session, claims, request)
        content = digest(request.model_dump(mode="json"))
        selectors = _selectors(session, request)
        selected = selectors["source"]
        lineage_identity = digest({"provider": "mlflow", "origin": request.origin.model_dump(),
                                   "revision": request.revision}) if request.lineage else None
        if lineage_identity:
            existing_lineage = repository.find_identity(session, lineage_identity)
            if existing_lineage:
                return _reuse(session, claims, existing_lineage, selectors)
        version = request.source.version_id if isinstance(request.source, S3Input) else None
        model = request.source.model if isinstance(request.source, S3RepositoryInput) else None
        model_name = model.name if model is not None else None
        model_versions = tuple(sorted(model.versions)) if model is not None else ()
        existing = None if lineage_identity else repository.find_source(
            session, request.origin.installation_id, request.revision,
            selected["endpoint"], selected["bucket"], selected["key"], version, request.source.kind,
            model_name=model_name, model_versions=model_versions, additional=repository.companions(selected),
        )
        if existing is not None:
            return _reuse(session, claims, existing, selectors)
        # Capture checksums without holding a database write lock across provider reads.
        policy = requirements(effective(session), request.require_s3_versioning, request.require_model_validation)
        if (request.acceptance_criteria and policy.require_model_validation
                and not passing_criterion(request.acceptance_criteria)):
            raise BadRequestError("Enter a passing criterion such as accuracy >= 0.95.")
        options: dict[str, Any] = {"checkpoint": checkpoint} if checkpoint else {}
        options["require_versioning"] = policy.require_s3_versioning
        source = (
            handoff_repositories.resolve(session, request.source, **options)
            if isinstance(request.source, S3RepositoryInput)
            else handoff_sources.resolve(session, request.source, **options)
        )
        dataset = handoff_sources.resolve(session, request.dataset, **options) if request.dataset else None
        baseline = handoff_sources.resolve(session, request.baseline, **options) if request.baseline else None
        if checkpoint:
            checkpoint(0)
        artifacts = source.files if isinstance(source, ResolvedRepository) else [source]
        total_bytes = sum(item.file.size for item in [*artifacts, dataset, baseline] if item is not None)
        if total_bytes > effective(session).max_input_gib * 1024**3:
            raise BadRequestError("Combined inputs exceed the configured workspace input size limit")
        training = (training_summary.capture(session, request.lineage, require_user_entity(session, claims))
                    if request.lineage else None)
        teams.get(session, teams.INSTALLATION_TEAM_ID, lock=True)
        _actor(session, claims)
        inherited_target = _previous(session, claims, request)
        for item in (source, dataset, baseline):
            if item is not None:
                config, bucket, key = handoff_sources.authorize(session, item.source)
                if (config["s3_endpoint"], bucket, key) != (item.endpoint, item.bucket, item.key):
                    raise ConflictError("Source profile changed during submission; retry")
        if lineage_identity:
            existing_lineage = repository.find_identity(session, lineage_identity)
            if existing_lineage:
                receipt = _reuse(session, claims, existing_lineage, selectors)
                session.commit()
                return receipt
        if request.lineage and request.lineage.candidate:
            measured = inventory_digest(InventoryV1(files=tuple(item.file for item in artifacts)))
            if measured != request.lineage.candidate.output_inventory:
                raise BadRequestError("Captured repository does not match the declared candidate inventory")
        # Concurrent unpinned submissions must reuse the first committed capture,
        # even if the object changed between their HEAD requests.
        existing = None if lineage_identity else repository.find_source(
            session, request.origin.installation_id, request.revision,
            source.endpoint, source.bucket, source.key, version, request.source.kind,
            model_name=model_name, model_versions=model_versions, additional=repository.companions(selected),
        ) or repository.find_source(
            session, request.origin.installation_id, request.revision,
            source.endpoint, source.bucket, source.key,
            source.version_id if isinstance(source, ResolvedInput) else None, request.source.kind,
            model_name=model_name, model_versions=model_versions, additional=repository.companions(selected),
        )
        if existing is not None:
            receipt = _reuse(session, claims, existing, selectors)
            session.commit()
            return receipt
        identity = lineage_identity or digest({
            "installation_id": request.origin.installation_id, "revision": request.revision,
            "kind": request.source.kind, "endpoint": source.endpoint, "bucket": source.bucket, "key": source.key,
            "version_id": source.version_id if isinstance(source, ResolvedInput) else None,
            **{k: selected[k] for k in ("additional_model", "additional_models") if k in selected},
            **({"model": selected.get("model")} if isinstance(request.source, S3RepositoryInput) else {}),
        })
        missing = missing_evaluation_inputs(dataset, baseline, request.acceptance_criteria)
        snapshot_id = uuid4()
        task = preparation.create_task(
            session,
            claims,
            TaskCreate(title=request.title, source_snapshot_id=snapshot_id, missing_inputs=missing),
            commit=False,
        )
        snapshot = Snapshot(
            origin=request.lineage.origin if request.lineage else Origin(
                installation_id=request.origin.installation_id, record_id=str(snapshot_id)),
            kind="mlflow" if request.lineage else "manual",
            inventory=inventory_digest(InventoryV1(files=(source.file,) if isinstance(source, ResolvedInput)
                                                 else tuple(item.file for item in source.files))),
        )

        def value(item: ResolvedInput | ResolvedRepository | None) -> dict[str, Any] | None:
            return item.model_dump(mode="json") if item else None

        inferred_id = None
        if (isinstance(request.source, S3RepositoryInput) and request.source.model is None
                and not request.new_model and not request.lineage and not request.previous_handoff_id
                and isinstance(source, ResolvedRepository)):
            # Use the verified inventory under the submission lock, even when
            # the client skipped the preview or another version arrived since.
            inherited_target = task.id
            detected = handoff_repositories.single_model(item.file.path for item in source.files)
            if detected:
                history = folder_history(session, claims, request.source, *detected, request.origin.installation_id)
                if history.previous:
                    inferred_id = history.previous[0].id
        predecessor = request.lineage.previous_serving_model if request.lineage else None
        if predecessor and not request.previous_handoff_id:
            if (predecessor.installation_id == request.origin.installation_id
                    and predecessor.model_uri != request.origin.record_id):
                actor, admin, _ = preparation._actor(session, claims)
                memberships = [] if admin else list(tasks.eligible_members(session, actor_id=actor))
                inferred_id = repository.unique_mlflow_handoff(
                    session, predecessor.installation_id, predecessor.model_uri, actor, memberships, admin=admin,
                )
            if not inferred_id and request.breaking_api_change:
                raise ConflictError("Select the previous handoff explicitly for this API change")
        if inferred_id:
            previous = get(session, claims, inferred_id)
            inherited_target = previous.api_target_id or previous.task.id
        row = HandoffEntity(
            identity_digest=identity,
            request_digest=content,
            task_id=task.id,
            payload={
                **({"inferred_handoff_id": str(inferred_id)} if inferred_id else {}),
                **({"api_target_id": str(inherited_target)} if inherited_target else {}),
                "requirements": policy.model_dump(),
                "request_digest": content,
                "request": request.model_dump(mode="json"),
                **({"training": training.model_dump(mode="json")} if training else {}),
                "source_snapshot": snapshot.model_dump(mode="json"),
                "source": value(source),
                "dataset": value(dataset),
                "baseline": value(baseline),
            },
        )
        recipients = teams.eligible_user_ids(session, teams.INSTALLATION_TEAM_ID)
        repository.add(session, row, recipients)
        if publish:
            publish(session, row.id)
        session.commit()
        return _receipt(session, claims, row)
    except Exception:
        session.rollback()
        raise


def _notification(row: HandoffNotificationEntity, requested: set[UUID]) -> NotificationDTO:
    result = NotificationDTO(id=row.id, handoff_id=row.handoff_id, created_at=row.created_at, read_at=row.read_at)
    if row.handoff_id in requested:
        result.message = "Engineering requested test data for your handoff."
    return result


def notifications(session: Session, claims: dict[str, Any], limit: int, offset: int) -> list[NotificationDTO]:
    actor = _actor(session, claims)
    rows = repository.notifications(session, actor, limit, offset)
    requested = repository.requested_evaluations(session, actor, [row.handoff_id for row in rows])
    return [_notification(row, requested) for row in rows]


def read_notification(session: Session, claims: dict[str, Any], notification_id: UUID) -> NotificationDTO:
    actor = _actor(session, claims)
    row = repository.mark_read(session, actor, notification_id)
    return _notification(row, repository.requested_evaluations(session, actor, [row.handoff_id]))
