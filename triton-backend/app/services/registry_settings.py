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
from app.repositories import build_config, registry_config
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


def _address(key: str) -> str:
    try:
        endpoint = urlsplit(key if "://" in key else f"//{key}")
        host, port = endpoint.hostname, endpoint.port
    except ValueError:
        return ""
    if not host or any(character.isspace() for character in host):
        return ""
    address = f"[{host}]" if ":" in host else host
    return f"{address}:{port}" if port is not None else address


def _registry_addresses(config: str) -> list[str]:
    return sorted({_address(key) for key in json.loads(config)["auths"]} - {""})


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


def _read_config(session: Session) -> dict[str, Any]:
    row = registry_config.get(session)
    if not row or not row.dockerconfigjson_enc:
        return {"auths": {}}
    config: dict[str, Any] = json.loads(decrypt_registry_secret(row.dockerconfigjson_enc))
    return config


def change_registry(
    request: RegistryUpdate, address: str | None, session: Session, claims: dict[str, Any],
) -> RegistryStatus:
    installation_policy.require("trust_admin")
    require_admin(claims)
    config = _read_config(session)
    entries = config["auths"]
    updates = json.loads(request.dockerconfigjson)["auths"] if request.dockerconfigjson else {}
    hosts = {_address(key) for key in updates}
    if "" in hosts or any(
        not (value.get("auth") or value.get("identitytoken") or (value.get("username") and value.get("password")))
        for value in updates.values()
    ):
        raise BadRequestError("Provide credentials for each registry address")
    existing = {key for key in entries if _address(key) == address}
    if address is None:
        if not updates or hosts.intersection(_address(key) for key in entries):
            raise BadRequestError("Add new addresses only. To change an existing registry, edit its credentials.")
    else:
        if not existing or (hosts and hosts != {address}):
            raise BadRequestError("Registry address does not match the saved entry")
        if updates and len(existing) > 1 and set(updates) != existing:
            raise BadRequestError("Import Docker config JSON with the same scoped entries for this registry")
        if updates and len(existing) == len(updates) == 1 and address in updates:
            # Retain Docker Hub's legacy key and any repository-specific scope.
            updates = {next(iter(existing)): updates[address]}
        if not updates:
            destination = build_config.get_destination(session)
            if destination and destination.reuse_pull_credentials and any(
                repo.partition("/")[0] == address or len(existing) == len(entries)
                for repo in destination.repositories
            ):
                raise BadRequestError("Change build authentication before removing these credentials")
        for key in existing:
            del entries[key]
    entries.update(updates)
    value = json.dumps(config, separators=(",", ":")) if entries else ""
    if len(value) > 500_000:
        raise BadRequestError("Combined registry configuration is too large")
    return update_settings(RegistryUpdate(dockerconfigjson=value), session, claims)


async def test_connection(address: str, session: Session, claims: dict[str, Any]) -> registry_access.Connection:
    installation_policy.require("trust_admin")
    require_admin(claims)
    entries = _read_config(session)["auths"]
    matches = [item for key, item in entries.items() if _address(key) == address]
    if not matches:
        raise BadRequestError("Registry not found")
    if len(matches) != 1:
        return "unknown"
    entry = matches[0]
    auth = entry.get("auth")
    if not auth and entry.get("username") and entry.get("password"):
        auth = base64.b64encode(f"{entry['username']}:{entry['password']}".encode()).decode()
    return await registry_access.check_connection(address, auth)
