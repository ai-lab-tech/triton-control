"""Production catalog and independently approved rollout."""

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response
from sqlmodel import Session

from app.api.errors import translate_app_errors
from app.core.security import get_claims
from app.db.database import get_session
from app.exceptions import ForbiddenError
from app.schemas.access_groups import ProductionAccessSummary
from app.schemas.community_serving import (
    ConfirmModels,
    CreateTarget,
    ManageTarget,
    ModelChange,
    ModelPreview,
    ServeRelease,
    TargetStatus,
)
from app.schemas.deployment_access import DeploymentAccessRequest, DeploymentAccessResponse
from app.schemas.model_import import (
    ImportBinding,
    ImportCheck,
    ImportPreview,
    ImportResult,
    ImportSelection,
    ImportSource,
    ModelCatalog,
    ProfileAction,
    RolloutApproval,
    RolloutResult,
    RolloutReview,
    SavedBinding,
)
from app.schemas.pods import PodLogs, ServingPods
from app.services import import_bindings, model_import, production_rollout
from app.services.serving import admission, instance_grants, model_sets, monitor

router = APIRouter(prefix="/api/models", tags=["model-import"])
Claims = Annotated[dict[str, Any], Depends(get_claims)]
Database = Annotated[Session, Depends(get_session)]


@router.get("", response_model_exclude_unset=True)
@translate_app_errors
def catalog(session: Database, claims: Claims) -> ModelCatalog:
    data = admission.serving_catalog(session, claims)
    enrolled = set(data["review_targets"])
    visible, accessible = governed_access(session, claims, admission.review_targets() or enrolled)
    live = production_rollout.live_releases(visible, capacity=True)
    data["live"] = {name: {"digest": state["digest"], "status": state["status"]} for name, state in live.items()
                    if name in enrolled}
    data["targets"] = with_governed(session, data["targets"], visible, live, accessible)
    return ModelCatalog.model_validate(data)


@router.post("/bindings/test", operation_id="testReadProfile")
@translate_app_errors
def test_profile(data: ProfileAction, session: Database, claims: Claims) -> dict[str, str]:
    return {"message": model_import.test_connection(session, claims, data)}


@router.post("/bindings/remove", operation_id="deleteUnusedProfile")
@translate_app_errors
def remove_profile(data: ProfileAction, session: Database, claims: Claims) -> None:
    import_bindings.remove_unused(session, claims, data)


@router.put("/bindings")
@translate_app_errors
def save_binding(data: ImportBinding, session: Database, claims: Claims) -> SavedBinding:
    return SavedBinding.model_validate(import_bindings.save(session, claims, data))


@router.post("/browse")
@translate_app_errors
def browse(data: ImportSource, session: Database, claims: Claims) -> list[str]:
    return model_import.discover(session, claims, data)


@router.post("/test")
@translate_app_errors
def test_import(data: ImportPreview, session: Database, claims: Claims, auto_profiles: bool = False) -> ImportCheck:
    return ImportCheck.model_validate(
        model_import.inspect_release(session, claims, data, persist=False, auto_profiles=auto_profiles)
    )


@router.post("/import")
@translate_app_errors
def import_release(data: ImportSelection, session: Database, claims: Claims) -> ImportResult:
    return ImportResult.model_validate(model_import.inspect_release(session, claims, data, persist=True))


@router.post("/review", operation_id="reviewRollout")
@translate_app_errors
def review_rollout(data: RolloutReview, session: Database, claims: Claims) -> RolloutResult:
    return RolloutResult.model_validate(production_rollout.rollout(session, claims, data))


@router.post("/approve", operation_id="approveRollout")
@translate_app_errors
def approve_rollout(data: RolloutApproval, session: Database, claims: Claims) -> RolloutResult:
    return RolloutResult.model_validate(production_rollout.rollout(session, claims, data))


@router.post("/targets", operation_id="createServingTarget")
@translate_app_errors
def create_target(data: CreateTarget, session: Database, claims: Claims) -> TargetStatus:
    return admission.create(session, claims, data)


@router.post("/targets/manage", operation_id="manageServingTarget")
@translate_app_errors
def manage_target(data: ManageTarget, session: Database, claims: Claims) -> TargetStatus | None:
    return admission.manage(session, claims, data)


@router.get("/targets/{name}/access", operation_id="getServingAccess")
@translate_app_errors
def get_serving_access(name: str, session: Database, claims: Claims) -> DeploymentAccessResponse:
    return admission.endpoint_access(session, claims, name)


@router.put("/targets/{name}/access", operation_id="updateServingAccess")
@translate_app_errors
def update_serving_access(
    name: str, data: DeploymentAccessRequest, session: Database, claims: Claims,
) -> DeploymentAccessResponse:
    return admission.endpoint_access(session, claims, name, data)


@router.post("/targets/preview", operation_id="previewTargetModels")
@translate_app_errors
def preview_models(data: ModelChange, session: Database, claims: Claims) -> ModelPreview:
    return model_sets.preview(session, claims, data)


@router.post("/targets/apply", operation_id="applyTargetModels", status_code=202)
@translate_app_errors
def apply_models(data: ConfirmModels, session: Database, claims: Claims) -> TargetStatus:
    return model_sets.apply(session, claims, data)


@router.post("/serve", operation_id="serveRelease", status_code=202)
@translate_app_errors
def serve_release(data: ServeRelease, session: Database, claims: Claims) -> TargetStatus:
    return admission.submit(session, claims, data)


@router.get("/access", operation_id="productionAccess")
@translate_app_errors
def access_summary(session: Database, claims: Claims) -> dict[int, ProductionAccessSummary]:
    return admission.access_summary(session, claims)


@router.get("/targets", operation_id="listServingTargets")
@translate_app_errors
def list_targets(session: Database, claims: Claims) -> list[TargetStatus]:
    targets = admission.visible(session, claims)
    enrolled = admission.review_targets()
    if not enrolled:
        return targets
    visible, accessible = governed_access(session, claims, enrolled)
    live = production_rollout.live_releases(visible, capacity=True)
    return with_governed(session, targets, visible, live, accessible)


def governed_access(session: Session, claims: Claims, enrolled: set[str]) -> tuple[set[str], set[str]]:
    if not enrolled:
        return set(), set()
    uid, role = import_bindings.actor(session, claims)
    if role == "admin":
        return enrolled, enrolled
    accessible = enrolled & import_bindings.granted_targets(session, uid)
    monitored = {name for name in enrolled - accessible if instance_grants.readable(
        session, uid, role, name, instance_grants.governed_id(name)
    )}
    return accessible | monitored, accessible


def with_governed(
    session: Session, targets: list[TargetStatus], enrolled: set[str], live: dict[str, dict[str, str]],
    accessible: set[str],
) -> list[TargetStatus]:
    targets = list(targets)
    for name in sorted(enrolled):
        state = live.get(name, {})
        digest = state.get("digest")
        try:
            config = production_rollout.endpoint(name)
        except ForbiddenError:
            continue
        targets = [target for target in targets if target.name != name]
        targets.append(TargetStatus(
            **admission.summary(session, name, digest),
            name=name, namespace=config.namespace, catalog=name, governed=True, can_view_releases=name in accessible,
            created_at=datetime.fromisoformat(state["created_at"]) if state.get("created_at") else None,
            phase=state.get("status", "unknown").title(), detail=f"Governed deployment · {config.deployment}",
            replicas=int(state.get("replicas", 0)), ready=int(state.get("ready", 0)), revision=0, applied=0,
            preparing=0, active=digest, requested=None,
            endpoint=production_rollout.serving_url(name, config.namespace) if digest else None,
            history=[], writable=False,
            source="", repository="", storage="", registry=None,
        ))
    return targets


@router.get("/targets/{name}/{revision}/pods", operation_id="servingPods")
@translate_app_errors
def serving_pods(name: str, revision: int, response: Response, session: Database, claims: Claims) -> ServingPods:
    response.headers["Cache-Control"] = "no-store"
    return monitor.snapshot(session, claims, name, revision)


@router.get("/targets/{name}/{revision}/pod-logs", operation_id="servingLogs")
@translate_app_errors
def serving_logs(
    name: str,
    revision: int,
    response: Response,
    session: Database,
    claims: Claims,
    pod_uid: str | None = Query(default=None, min_length=1, max_length=128),
    container: str | None = Query(default=None, min_length=1, max_length=253, pattern=r"^[a-zA-Z0-9_.-]+$"),
    previous: bool = False,
    since: datetime | None = None,
    lines: int = Query(default=200, ge=1, le=2000),
    byte_limit: int = Query(default=262144, ge=1024, le=1048576),
) -> PodLogs:
    response.headers["Cache-Control"] = "no-store"
    return monitor.logs(
        session, claims, name, revision, pod_uid=pod_uid, container=container,
        previous=previous, since=since, lines=lines, byte_limit=byte_limit,
    )
