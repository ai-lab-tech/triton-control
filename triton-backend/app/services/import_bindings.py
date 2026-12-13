"""Target-scoped production credentials and explicit grants for catalog access."""

import json
from typing import Any
from urllib.parse import urlsplit

from pydantic import SecretStr
from sqlmodel import Session, col, select

from app.core import installation_policy
from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.identity import require_user_entity
from app.core.tls import create_default_context_with_extra_ca
from app.db.entities import CatalogReleaseEntity, ImportBindingEntity, LocalBindingPolicyEntity
from app.exceptions import BadRequestError, ConflictError, ForbiddenError
from app.repositories.release_sources import lock_registry
from app.schemas.local_bindings import BindingPolicy
from app.schemas.model_import import ImportBinding
from app.services.local_bindings import ResolvedCredential

Claims = dict[str, Any]


def actor(session: Session, claims: Claims) -> tuple[int, str]:
    if installation_policy.mode() != "production" or claims.get("token_use"):
        raise ForbiddenError("Production interactive access required")
    user = require_user_entity(session, claims)
    session.refresh(user)
    role = user.role.strip().lower()
    if not user.id or not user.is_active or role not in {"admin", "member", "viewer"}:
        raise ForbiddenError("Active user required")
    return user.id, role


def policy_for(session: Session) -> BindingPolicy:
    policy = session.get(LocalBindingPolicyEntity, 1, populate_existing=True)
    return BindingPolicy.model_validate(policy.payload) if policy else BindingPolicy()


def permitted(policy: BindingPolicy, row: ImportBindingEntity, uid: int, role: str) -> bool:
    if role == "admin":
        return True
    if uid not in row.scope["users"]:
        return False
    # A configured target allowlist further restricts the explicit import grant.
    grant = policy.targets.get(row.target)
    return grant is None or uid in grant.user_ids


def catalog(session: Session, claims: Claims) -> dict[str, Any]:
    uid, role = actor(session, claims)
    policy = policy_for(session)
    rows = [r for r in session.exec(select(ImportBindingEntity)) if permitted(policy, r, uid, role)]
    targets = {r.target for r in rows}
    bindings = []
    for row in rows:
        scope = dict(row.scope)
        if role != "admin":
            scope.pop("users")
            scope.pop("ca")
        bindings.append({**scope, "revision": row.revision})
    query = select(CatalogReleaseEntity).order_by(col(CatalogReleaseEntity.imported_at).desc())
    if role != "admin":
        query = query.where(col(CatalogReleaseEntity.target).in_(targets))
    entries = [r.snapshot for r in session.exec(query)]
    return {"role": role, "bindings": bindings if role != "viewer" else [], "entries": entries}


def save(session: Session, claims: Claims, data: ImportBinding) -> dict[str, int]:
    if actor(session, claims)[1] != "admin":
        raise ForbiddenError("Only administrators can change production connections")
    if data.ca:
        try:
            if "PRIVATE KEY" in data.ca:
                raise ValueError
            create_default_context_with_extra_ca(data.ca, "S3")
        except (ValueError, RuntimeError):
            raise BadRequestError("Supply only the S3 CA certificate chain in PEM format.") from None
    lock_registry(session)
    row = session.get(ImportBindingEntity, (data.target, data.name), populate_existing=True)
    if (row.revision if row else 0) != data.revision:
        raise ConflictError("Connection changed. Reload before editing.")
    scope = data.model_dump(exclude={"username", "password", "revision"})
    if row and not data.password and any(scope[k] != row.scope[k] for k in scope if k != "users"):
        raise BadRequestError("Supply new credentials when changing connection scope")
    if not row:
        row = ImportBindingEntity(target=data.target, name=data.name)
    if data.password and data.username:
        try:
            row.secret_enc = encrypt_secret(json.dumps([data.username.get_secret_value(),
                                                       data.password.get_secret_value()]))
        except ValueError:
            raise BadRequestError("Configure production secret encryption before saving") from None
    row.scope = scope
    row.revision = data.revision + 1
    session.add(row)
    session.commit()
    return {"revision": data.revision + 1}


def authorize(session: Session, claims: Claims, target: str, name: str) -> ImportBindingEntity:
    uid, role = actor(session, claims)
    row = session.get(ImportBindingEntity, (target, name), populate_existing=True)
    if role == "viewer" or not row or not permitted(policy_for(session), row, uid, role):
        raise ForbiddenError("No import grant for this target and connection")
    return row


def resolve(row: ImportBindingEntity) -> ResolvedCredential:
    scope = row.scope
    try:
        username, password = json.loads(decrypt_secret(row.secret_enc))
    except ValueError:
        raise BadRequestError("Cannot decrypt connection. Ask an administrator to rotate it.") from None
    return ResolvedCredential(scope["provider"], {
        "endpoint": scope["endpoint"], "repository": scope["endpoint"],
        "registry": urlsplit(scope["endpoint"]).netloc, "repository_prefix": scope["prefix"],
        "prefix": scope["prefix"] or "", "bucket": scope["bucket"], "region": scope["region"],
        "force_path_style": scope["path_style"], "ca_certificate": scope["ca"],
    }, SecretStr(username), SecretStr(password))
