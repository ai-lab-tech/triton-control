"""Admin-only central image pull credentials; never return secret contents."""

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlmodel import Session

from app.api.errors import translate_app_errors
from app.core import installation_policy
from app.core.access_control import require_admin
from app.core.security import get_claims
from app.db.database import get_session
from app.schemas.registry import RegistryStatus, RegistryUpdate
from app.services import registry_access, registry_settings

router = APIRouter(prefix="/api/settings/registry", tags=["settings"])


@router.get("/image-access")
@translate_app_errors
async def get_image_access(
    image: str = Query(min_length=1, max_length=512),
    claims: dict[str, Any] = Depends(get_claims),
) -> registry_access.Access:
    require_admin(claims)
    installation_policy.require("trust_admin")
    return await registry_access.check_image_access(image)


@router.get("")
@translate_app_errors
def get_registry_settings(
    session: Session = Depends(get_session),
    claims: dict[str, Any] = Depends(get_claims),
) -> RegistryStatus:
    return registry_settings.get_settings(session, claims)


@router.put("")
@translate_app_errors
def put_registry_settings(
    request: RegistryUpdate,
    session: Session = Depends(get_session),
    claims: dict[str, Any] = Depends(get_claims),
) -> RegistryStatus:
    return registry_settings.update_settings(request, session, claims)
