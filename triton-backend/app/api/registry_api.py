"""Admin-only central image pull credentials; never return secret contents."""

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlmodel import Session

from app.api.errors import translate_app_errors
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
    return await registry_settings.check_image_access(image, claims)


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


@router.patch("")
@translate_app_errors
def change_registry(
    request: RegistryUpdate,
    address: str | None = Query(default=None, min_length=1, max_length=512),
    session: Session = Depends(get_session),
    claims: dict[str, Any] = Depends(get_claims),
) -> RegistryStatus:
    """Add entries, or replace/remove only the specified registry."""
    return registry_settings.change_registry(request, address, session, claims)


@router.post("/test")
@translate_app_errors
async def test_registry_connection(
    address: str = Query(min_length=1, max_length=512),
    session: Session = Depends(get_session),
    claims: dict[str, Any] = Depends(get_claims),
) -> registry_access.Connection:
    return await registry_settings.test_connection(address, session, claims)
