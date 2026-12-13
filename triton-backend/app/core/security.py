"""Authentication layer — FastAPI dependencies for request authentication and claim enrichment.

Public surface:
  - ``get_claims``              – FastAPI dependency, raises 401/403
  - ``get_claims_allow_pending``– same but allows accounts awaiting approval

Token extraction (bearer / session → raw claims) lives in ``core/token_extractor``.
Identity resolution (raw claims → persisted user + enriched claims) lives in ``core/identity``.
"""

from __future__ import annotations

import re
from typing import Any, Dict, cast

import anyio
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials

from app.core import identity as _identity
from app.core import installation_policy
from app.core.token_extractor import bearer, extract_claims
from app.db.database import session_factory
from app.exceptions import AppError, ForbiddenError, UnauthorizedError


async def _get_claims_with_access_policy(
    request: Request,
    creds: HTTPAuthorizationCredentials = Depends(bearer),
    allow_pending: bool = False,
) -> Dict[str, Any]:
    workload = request.headers.get("X-Triton-Build-Workspace")
    if workload is not None:
        # Only task-scoped build, validation and publication routes accept this credential.
        allowed_path = (r"/api/(?:builds(?:/options|/[a-f0-9]{32}(?:/logs|/cancel|/retry)?)?"
                        r"|preparation-tasks/[a-f0-9-]{36}/workspace-validation"
                        r"|publish-destinations/tasks/[a-f0-9-]{36}/(?:choices|images|selection|publish"
                        r"|folder-preflight|folder-uploads|publish-folder|preview/[a-f0-9-]{36})"
                        r"|build-contexts(?:/[a-f0-9]{32}(?:/archive)?)?)")
        if not re.fullmatch(allowed_path, request.url.path):
            raise HTTPException(status_code=403, detail="Workspace credential cannot access this API")
        def authenticate_build() -> Dict[str, Any]:
            try:
                with session_factory() as session:
                    return cast(Dict[str, Any], request.app.state.workspace_build_authenticator(
                        session, workload, creds.credentials if creds else "",
                    ))
            except AppError as exc:
                raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        return await anyio.to_thread.run_sync(authenticate_build)
    source_claims = await extract_claims(request, creds)
    if source_claims.get("token_use") in {"mlflow_workflow", "workspace_deployment", "workflow_deployment"}:
        if installation_policy.mode() == "production":
            raise HTTPException(status_code=403, detail="Development delegation is disabled in production")
        path, method = request.url.path, request.method
        mlflow_path = path == "/api/deployments/mlflow" or path.startswith("/api/deployments/mlflow/")
        permitted = (
            (path == "/api/deployments" and method == "POST")
            or (path == "/api/deployments/policy" and method == "GET")
            or (path == "/api/s3-profiles/resolve" and method == "GET")
            or (mlflow_path and method in {"GET", "DELETE"})
        )
        if not permitted:
            raise HTTPException(status_code=403, detail="Deployment token cannot access this API")
    # A saturated SQLAlchemy pool must not block the ASGI loop (including
    # health checks and completion of requests returning their connections).
    return await anyio.to_thread.run_sync(
        _resolve_access_claims, request, source_claims, allow_pending, creds
    )


def _resolve_access_claims(
    request: Request,
    source_claims: Dict[str, Any],
    allow_pending: bool,
    creds: HTTPAuthorizationCredentials,
) -> Dict[str, Any]:
    try:
        with session_factory() as session:
            user = _identity.resolve_user(session, source_claims, auto_create_oidc=True)
            if not user:
                raise UnauthorizedError("User mapping not found")
            if (
                (source_claims.get("auth_provider") or "").strip().lower() == "local"
                and int(source_claims.get("credential_version", 0)) != user.credential_version
            ):
                request.session.clear()
                raise UnauthorizedError("Local credentials have changed")
            claims = _identity.claims_from_user(user, source_claims)
            if not allow_pending and not claims["access_allowed"]:
                raise ForbiddenError("Account pending admin approval")
            # A local API call uses the Bearer token, but browser navigation to
            # code-server uses only the session cookie. Keep that cookie in sync
            # after a fresh local login or credential change.
            if (
                creds is not None
                and creds.scheme.lower() == "bearer"
                and claims["auth_provider"] == "local"
                and not source_claims.get("token_use")
            ):
                session_user = {
                    "sub": user.email,
                    "email": user.email,
                    "name": user.name,
                    "role": user.role,
                    "auth_provider": "local",
                    "access_allowed": claims["access_allowed"],
                    "credential_version": user.credential_version,
                }
                if request.session.get("user") != session_user:
                    request.session["user"] = session_user
            return claims
    except AppError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


async def get_claims(
    request: Request,
    creds: HTTPAuthorizationCredentials = Depends(bearer),
) -> Dict[str, Any]:
    return await _get_claims_with_access_policy(request, creds, allow_pending=False)


async def get_claims_allow_pending(
    request: Request,
    creds: HTTPAuthorizationCredentials = Depends(bearer),
) -> Dict[str, Any]:
    return await _get_claims_with_access_policy(request, creds, allow_pending=True)
