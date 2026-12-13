"""Central registry credential configuration for managed workloads."""

import base64
import hashlib
import json
import os
from typing import Any, TypeVar
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken
from sqlmodel import Session, SQLModel

from app.core import installation_policy
from app.core.access_control import require_admin
from app.exceptions import BadRequestError
from app.repositories import registry_config
from app.schemas.registry import RegistryStatus, RegistryUpdate
from app.services import registry_access

RequestT = TypeVar("RequestT", bound=SQLModel)


def apply_registry_settings(request: RequestT, session: Session) -> RequestT:
    if getattr(request, "dockerconfigjson", None):
        raise BadRequestError("Registry credentials must be configured in admin Settings")
    row = registry_config.get(session)
    secret = decrypt_registry_secret(row.dockerconfigjson_enc) if row and row.dockerconfigjson_enc else None
    return request.model_copy(update={"dockerconfigjson": secret or None})


def _cipher() -> Fernet:
    key = os.getenv("REGISTRY_SECRET_ENCRYPTION_KEY") or os.getenv("SESSION_SECRET")
    if not key:
        raise BadRequestError(
            "Configure REGISTRY_SECRET_ENCRYPTION_KEY or a stable SESSION_SECRET before saving registry credentials"
        )
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()))


def encrypt_registry_secret(value: str) -> str:
    return _cipher().encrypt(value.encode()).decode() if value else ""


def decrypt_registry_secret(value: str) -> str:
    try:
        return _cipher().decrypt(value.encode()).decode()
    except InvalidToken:
        raise BadRequestError("Registry credentials cannot be decrypted; save them again in admin Settings") from None


def _registry_addresses(config: str) -> list[str]:
    addresses = set()
    for key in json.loads(config)["auths"]:
        try:
            endpoint = urlsplit(key if "://" in key else f"//{key}")
            host, port = endpoint.hostname, endpoint.port
        except ValueError:
            continue
        if host and not any(character.isspace() for character in host):
            address = f"[{host}]" if ":" in host else host
            addresses.add(f"{address}:{port}" if port is not None else address)
    return sorted(addresses)


async def check_image_access(image: str, claims: dict[str, Any]) -> registry_access.Access:
    require_admin(claims)
    installation_policy.require("trust_admin")
    return await registry_access.check_image_access(image)


def get_settings(session: Session, claims: dict[str, Any]) -> RegistryStatus:
    require_admin(claims)
    row = registry_config.get(session)
    if not row or not row.dockerconfigjson_enc:
        return RegistryStatus(configured=False, registry_addresses=[])
    try:
        config = decrypt_registry_secret(row.dockerconfigjson_enc)
        addresses = _registry_addresses(config)
    except (BadRequestError, ValueError, KeyError, TypeError):
        # Keep the saved status and allow replacement if existing metadata cannot be read.
        return RegistryStatus(configured=True, registry_addresses=None)
    return RegistryStatus(configured=True, registry_addresses=addresses)


def update_settings(request: RegistryUpdate, session: Session, claims: dict[str, Any]) -> RegistryStatus:
    installation_policy.require("trust_admin")
    require_admin(claims)
    registry_config.save(session, encrypt_registry_secret(request.dockerconfigjson))
    return RegistryStatus(
        configured=bool(request.dockerconfigjson),
        registry_addresses=_registry_addresses(request.dockerconfigjson) if request.dockerconfigjson else [],
    )
