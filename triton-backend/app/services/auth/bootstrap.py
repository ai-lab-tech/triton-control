"""Business logic for the initial system-setup (bootstrap) flow.

The bootstrap flow is the first interaction a fresh deployment goes through
before any user account exists.  It is only available when OIDC is disabled.

Provides:
  ``auth_options(session)``             — returns ``{oidc_enabled: bool}``
                                           so the frontend can choose the
                                           correct login UI.
  ``bootstrap_status(session)``         — indicates whether initial setup is
                                           still pending (no users + no OIDC).
  ``bootstrap_register(request, session)``— creates the very first admin
                                           account; raises ``BadRequestError``
                                           if OIDC is enabled or users already
                                           exist.
"""

from __future__ import annotations

from sqlmodel import Session

from app.core import installation_policy
from app.core.user_auth import hash_password
from app.exceptions import BadRequestError, ForbiddenError
from app.mappers import user_entity_to_dto
from app.repositories import users
from app.schemas import BootstrapRegisterRequest, BootstrapStatusResponse, UserDTO
from app.services.auth.email_settings import get_runtime_config
from app.services.auth.local_auth import LOCAL_ADMIN_SETUP_REQUIRED, production_requires_local_admin
from app.services.oidc.config import get_settings


def auth_options(session: Session) -> dict[str, object]:
    settings = get_settings(session)
    email = get_runtime_config(session)
    return {
        "oidc_enabled": bool(getattr(settings, "oidc_enabled", False)),
        "kubernetes_enabled": bool(getattr(settings, "kubernetes_enabled", False)),
        "forgot_password_available": email.delivery_mode == "smtp" and bool(email.smtp_host),
    }


def bootstrap_status(session: Session) -> BootstrapStatusResponse:
    is_oidc = get_settings(session).oidc_enabled
    needs_setup = installation_policy.mode() == "development" and (not is_oidc) and (users.count(session) == 0)
    return BootstrapStatusResponse(
        oidc_enabled=is_oidc,
        needs_setup=needs_setup,
        local_admin_setup_required=not is_oidc and production_requires_local_admin(session),
    )


def bootstrap_register(request: BootstrapRegisterRequest, session: Session) -> UserDTO:
    if installation_policy.mode() == "production":
        raise ForbiddenError(LOCAL_ADMIN_SETUP_REQUIRED)
    if get_settings(session).oidc_enabled:
        raise BadRequestError("OIDC is enabled")
    if users.count(session) > 0:
        raise BadRequestError("Initial setup is already complete")

    return create_first_admin(request, session)


def create_first_admin(request: BootstrapRegisterRequest, session: Session) -> UserDTO:
    email = request.email
    name = (request.name or "").strip() or (email.split("@", 1)[0] or "Admin")
    entity = users.create(
        session,
        email=email,
        name=name,
        role="Admin",
        auth_provider="local",
        password_hash=hash_password(request.password),
        assigned_instances=[],
        is_active=True,
    )
    return user_entity_to_dto(entity)
