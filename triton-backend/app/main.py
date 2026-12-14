"""FastAPI application factory and startup wiring.

This module is the real entry-point for the backend.  It:
  - Creates the ``FastAPI`` instance with title, description, and version.
  - Registers all API routers (auth, OIDC, instances, models, S3, users,
    dashboard) under their respective path prefixes.
  - Adds ``SessionMiddleware`` (Starlette cookie-based sessions) and
    ``CORSMiddleware`` (configurable via environment variables).
  - Calls ``init_db()`` at startup to create missing tables.
  - Starts the ``InstanceHealthRefresher`` background task on startup and
    stops it cleanly on shutdown.

Environment variables consumed here:
  ``SESSION_SECRET``       — signing key for session cookies.
  ``SESSION_HTTPS_ONLY``   — restrict session cookies to HTTPS.
  ``SESSION_MAX_AGE_SECONDS`` — optional cookie/session lifetime in seconds.
  ``SERVER_HTTPS_ENABLED`` — whether the server itself runs on HTTPS.
  ``CORS_ORIGINS``         — comma-separated list of allowed origins.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
from contextlib import suppress
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.sessions import SessionMiddleware

from app.api.access_groups_api import router as access_groups_router
from app.api.auth_api import protected_router as protected_auth_router
from app.api.auth_api import public_router as public_auth_router
from app.api.build_api import router as build_router
from app.api.build_context_api import router as build_context_router
from app.api.build_settings_api import router as build_settings_router
from app.api.capabilities_api import router as capabilities_router
from app.api.dashboard_api import router as dashboard_router
from app.api.deployment_api import router as deployment_router
from app.api.development_api import router as code_server_router
from app.api.error_log_api import router as error_log_router
from app.api.experiment_snapshots_api import router as experiment_snapshots_router
from app.api.handoffs_api import router as handoffs_router
from app.api.installation_policy import InstallationPolicyMiddleware
from app.api.instance_api import router as instance_router
from app.api.local_bindings_api import router as local_bindings_router
from app.api.mlflow_api import router as mlflow_router
from app.api.model_api import router as model_router
from app.api.model_import_api import router as model_import_router
from app.api.oidc_api import router as oidc_router
from app.api.operation_api import router as operation_router
from app.api.perf_analyzer_api import router as perf_analyzer_router
from app.api.pod_api import router as pod_router
from app.api.preparation_api import router as preparation_router
from app.api.preparation_settings_api import router as preparation_settings_router
from app.api.publish_destinations_api import router as publish_destinations_router
from app.api.registry_api import router as registry_router
from app.api.release_sources_api import router as release_sources_router
from app.api.s3_api import router as s3_router
from app.api.s3_profile_api import router as s3_profile_router
from app.api.task_workspaces_api import router as task_workspaces_router
from app.api.team_api import router as team_router
from app.api.user_api import router as user_router
from app.api.workflows_api import router as workflows_router
from app.core import installation_policy
from app.core.logging import configure_logging, get_log_level_name, is_verbose_logging
from app.core.security import get_claims, get_claims_allow_pending
from app.db.database import init_db, session_factory
from app.repositories.deployment_intents import KIND as DEPLOYMENT_OPERATION_KIND
from app.services import error_logs
from app.services.builds.access import authenticate as authenticate_build_workspace
from app.services.builds.contexts import KIND as BUILD_CONTEXT_KIND
from app.services.builds.contexts import adapter as build_context_adapter
from app.services.builds.contexts_cleanup import RetentionWorker
from app.services.builds.execution import KIND as BUILD_KIND
from app.services.builds.execution import adapter as build_adapter
from app.services.deployment.operations import adapter as deployment_adapter
from app.services.development.deployment_access import authenticate_token as authenticate_workspace_deployment
from app.services.handoff_capture import KIND as HANDOFF_CAPTURE_KIND
from app.services.handoff_capture import adapter as handoff_capture_adapter
from app.services.installation_policy import verify_cutover
from app.services.mlflow import migration as mlflow_migration
from app.services.operations import OperationWorker
from app.services.operations import service as operation_service
from app.services.operations import worker as operation_worker
from app.services.perf_analyzer.jobs import reconciler as perf_job_reconciler
from app.services.release_sources import sync_configuration as sync_release_sources
from app.services.triton.client import TritonService
from app.services.triton.health import instance_health_refresher

configure_logging()
build_context_retention = RetentionWorker(session_factory)


class DatabaseErrorLogHandler(logging.Handler):
    """Persist app logger errors without coupling logging setup to the DB layer."""

    def emit(self, record: logging.LogRecord) -> None:
        if record.levelno < logging.ERROR or not record.name.startswith("app."):
            return
        try:
            detail = self.format(record) if record.exc_info else None
            with session_factory() as session:
                error_logs.create_backend_log_event(
                    session,
                    logger_name=record.name,
                    level=record.levelname,
                    message=record.getMessage(),
                    detail=detail,
                )
        # Error persistence must not recurse or break application logging.
        except Exception:  # nosec B110
            pass


logging.getLogger().addHandler(DatabaseErrorLogHandler())

app = FastAPI(
    title="Triton Backend",
    description="Backend for Triton",
    version="1.0.0",
)

app.state.workspace_deployment_authenticator = authenticate_workspace_deployment
app.state.workspace_build_authenticator = authenticate_build_workspace


@app.exception_handler(RequestValidationError)
async def sanitized_request_validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
    """Return actionable validation details without echoing request values."""
    details = [{key: value for key, value in error.items() if key in {"type", "loc", "msg"}} for error in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": details})


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


def _parse_csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [v.strip() for v in value.split(",") if v.strip()]


def _parse_positive_int(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        parsed = int(value.strip())
    except ValueError:
        return None
    return parsed if parsed > 0 else None


if installation_policy.mode() == "production" and not os.getenv("SESSION_SECRET"):
    raise RuntimeError("Configure SESSION_SECRET in production mode")
session_secret = os.getenv("SESSION_SECRET") or secrets.token_urlsafe(32)
session_https_only = _parse_bool(os.getenv("SESSION_HTTPS_ONLY"), default=False)
server_https_enabled = _parse_bool(os.getenv("SERVER_HTTPS_ENABLED"), default=False)
session_max_age = _parse_positive_int(os.getenv("SESSION_MAX_AGE_SECONDS"))

app.add_middleware(
    SessionMiddleware,
    secret_key=session_secret,
    https_only=session_https_only,
    same_site=os.getenv("SESSION_SAMESITE", "lax"),
    session_cookie=os.getenv("SESSION_COOKIE", "session"),
    max_age=session_max_age or 14 * 24 * 60 * 60,
)


@app.middleware("http")
async def capture_unhandled_backend_errors(request: Request, call_next: Any) -> Any:
    try:
        return await call_next(request)
    except Exception as exc:
        if not request.url.path.startswith("/api/admin/error-logs"):
            # Preserve the request exception if writing the diagnostic fails.
            with suppress(Exception), session_factory() as session:
                error_logs.create_backend_exception_event(session, request, exc)
        raise


cors_origins = _parse_csv(
    os.getenv(
        "CORS_ORIGINS",
        "http://localhost:4200,http://127.0.0.1:4200,https://localhost:4200,https://127.0.0.1:4200",
    )
)

app.add_middleware(InstallationPolicyMiddleware, routes=app.router.routes)

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


capture_worker = OperationWorker(operation_service, kinds=[HANDOFF_CAPTURE_KIND])


@app.on_event("startup")
async def on_startup() -> None:
    """Initialize database tables on startup."""
    installation_policy.mode()  # Validate before DB access or worker startup.
    init_db()
    with session_factory() as session:
        verify_cutover(session)
        sync_release_sources(session)
    instance_health_refresher.start()
    if installation_policy.mode() == "production":
        return
    perf_job_reconciler.start()
    if DEPLOYMENT_OPERATION_KIND not in operation_service.adapters:
        operation_service.register(DEPLOYMENT_OPERATION_KIND, deployment_adapter)
    from app.services.snapshots.service import KIND as SNAPSHOT_KIND
    from app.services.snapshots.service import SnapshotAdapter
    if SNAPSHOT_KIND not in operation_service.adapters:
        operation_service.register(SNAPSHOT_KIND, SnapshotAdapter())

    from app.repositories.operations import VALIDATION_KIND
    from app.services.candidate_validation.execution import ValidationAdapter
    if VALIDATION_KIND not in operation_service.adapters:
        operation_service.register(VALIDATION_KIND, ValidationAdapter())

    if BUILD_CONTEXT_KIND not in operation_service.adapters:
        operation_service.register(BUILD_CONTEXT_KIND, build_context_adapter)
    if HANDOFF_CAPTURE_KIND not in operation_service.adapters:
        operation_service.register(HANDOFF_CAPTURE_KIND, handoff_capture_adapter)
    if BUILD_KIND not in operation_service.adapters:
        operation_service.register(BUILD_KIND, build_adapter)
    operation_worker.kinds = [kind for kind in operation_service.adapters if kind != HANDOFF_CAPTURE_KIND]
    operation_worker.start()
    capture_worker.start()
    build_context_retention.start()
    mlflow_migration.start()


@app.on_event("shutdown")
async def on_shutdown() -> None:
    """Stop background workers."""
    await instance_health_refresher.stop()
    await asyncio.to_thread(perf_job_reconciler.stop)
    await asyncio.to_thread(operation_worker.stop)
    await asyncio.to_thread(capture_worker.stop)
    await asyncio.to_thread(build_context_retention.stop)
    await mlflow_migration.stop()
    await TritonService.close_all_clients()


app.include_router(capabilities_router)
app.include_router(release_sources_router)
app.include_router(model_import_router)
app.include_router(publish_destinations_router)
app.include_router(oidc_router)
app.include_router(registry_router)
app.include_router(preparation_settings_router)
app.include_router(build_settings_router)
app.include_router(local_bindings_router)
app.include_router(public_auth_router)
app.include_router(protected_auth_router, dependencies=[Depends(get_claims)])
app.include_router(user_router, dependencies=[Depends(get_claims)])
app.include_router(operation_router, dependencies=[Depends(get_claims)])
app.include_router(build_context_router, dependencies=[Depends(get_claims)])
app.include_router(build_router, dependencies=[Depends(get_claims)])
app.include_router(access_groups_router)
app.include_router(team_router, dependencies=[Depends(get_claims)])
app.include_router(task_workspaces_router)
app.include_router(preparation_router, dependencies=[Depends(get_claims)])
app.include_router(handoffs_router, dependencies=[Depends(get_claims)])
app.include_router(dashboard_router, dependencies=[Depends(get_claims)])
app.include_router(error_log_router, dependencies=[Depends(get_claims)])
app.include_router(deployment_router, dependencies=[Depends(get_claims)])
app.include_router(pod_router, dependencies=[Depends(get_claims)])
app.include_router(code_server_router)
app.include_router(perf_analyzer_router, dependencies=[Depends(get_claims)])
app.include_router(mlflow_router)
app.include_router(instance_router, dependencies=[Depends(get_claims)])
app.include_router(experiment_snapshots_router, dependencies=[Depends(get_claims)])
app.include_router(model_router, dependencies=[Depends(get_claims)])
app.include_router(s3_router, dependencies=[Depends(get_claims)])
app.include_router(s3_profile_router, dependencies=[Depends(get_claims)])
app.include_router(workflows_router)


@app.get("/api/auth/me")
async def auth_me(
    request: Request,
    claims: dict[str, Any] = Depends(get_claims_allow_pending),
) -> dict[str, Any]:
    request.session["user"] = {
        "sub": claims.get("sub") or claims.get("email") or claims.get("user_id"),
        "email": claims.get("email"),
        "name": claims.get("name"),
        "role": claims.get("role"),
        "auth_provider": claims.get("auth_provider"),
        "access_allowed": bool(claims.get("access_allowed", True)),
        "user_id": claims.get("user_id"),
        "credential_version": claims.get("credential_version", 0),
    }
    return {
        "authenticated": True,
        "access_allowed": bool(claims.get("access_allowed", True)),
        "user": claims,
    }


@app.get("/")
async def root() -> dict[str, str]:
    """Root endpoint."""
    return {"message": "Hello from Triton Backend!"}


@app.get("/health")
async def health_check() -> dict[str, str]:
    """Health check endpoint."""
    return {"status": "healthy"}


def run() -> None:
    import uvicorn

    uvicorn_config: dict[str, Any] = {
        "app": "app.main:app",
        "port": 8000,
        "reload": True,
        "log_level": get_log_level_name().lower(),
        "access_log": is_verbose_logging(),
    }

    if server_https_enabled:
        uvicorn_config.update(
            ssl_keyfile=os.getenv("TLS_KEY_FILE", "./tls/key.pem"),
            ssl_certfile=os.getenv("TLS_CERT_FILE", "./tls/cert.pem"),
        )

    uvicorn.run(**uvicorn_config)


if __name__ == "__main__":
    run()
