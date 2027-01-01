"""Use case group access to production credentials and releases."""

import json
from typing import Any
from urllib.parse import urlsplit

from pydantic import SecretStr
from sqlmodel import Session

from app.core import installation_policy
from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.identity import require_user_entity
from app.core.tls import create_default_context_with_extra_ca
from app.db.entities import ImportBindingEntity
from app.exceptions import BadRequestError, ConflictError, ForbiddenError
from app.repositories import access_groups
from app.repositories import model_import as repository
from app.repositories.release_sources import lock_registry
from app.schemas.local_bindings import BindingPolicy
from app.schemas.model_import import ImportBinding, ProfileAction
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
    policy = repository.policy(session)
    return BindingPolicy.model_validate(policy.payload) if policy else BindingPolicy()


def granted_targets(session: Session, uid: int, target: str | None = None) -> set[str]:
    """Profile ownership and legacy user lists never establish group membership."""
    policy = policy_for(session)
    names = {case.name for case in access_groups.use_cases(session, uid) if target is None or case.name == target}
    return {name for name in names if name not in policy.targets or uid in policy.targets[name].user_ids}


def _permitted(row: ImportBindingEntity, role: str, targets: set[str]) -> bool:
    return role == "admin" or (
        role == "member" and row.target in targets
        and row.scope.get("share_target") is True
    )


def profiles(session: Session, claims: Claims, target: str | None = None) -> list[ImportBindingEntity]:
    uid, role = actor(session, claims)
    if role == "viewer":
        return []
    targets = granted_targets(session, uid, target) if role != "admin" else set()
    return [row for row in repository.bindings(session, target) if _permitted(row, role, targets)]


def catalog(session: Session, claims: Claims) -> dict[str, Any]:
    uid, role = actor(session, claims)
    bindings = []
    used = repository.references(session) if role != "viewer" else set()
    for row in profiles(session, claims):
        scope = dict(row.scope)
        editable = scope.pop("owner", None) == uid or role == "admin"
        scope.pop("users", None)
        if not editable:
            scope.pop("ca", None)
        bindings.append({**scope, "revision": row.revision, "editable": editable,
                         "in_use": (row.target, row.name) in used})
    targets = None if role == "admin" else granted_targets(session, uid)
    cases = [case.name for case in access_groups.use_cases(session, None if role == "admin" else uid)
             if targets is None or case.name in targets]
    releases = repository.releases(session, targets)
    names = repository.importer_names(session, {r.actor_id for r in releases}) if role == "admin" else {}
    entries = [{**r.snapshot, "imported_by_self": r.actor_id == uid, "imported_by": names.get(r.actor_id)}
               for r in releases]
    return {"use_cases": cases, "group_names": access_groups.group_names(session, cases),
            "role": role, "bindings": bindings if role != "viewer" else [], "entries": entries}


def save(session: Session, claims: Claims, data: ImportBinding) -> dict[str, int]:
    lock_registry(session)
    uid, role = actor(session, claims)
    if data.users:
        raise BadRequestError("Share profiles with a use case group in place of individual users.")
    if role != "admin" and (
        role != "member" or data.target not in granted_targets(session, uid, data.target)
    ):
        raise ForbiddenError("Only administrators can grant access or create a new target")
    row = repository.binding(session, data.target, data.name)
    if row and role != "admin" and row.scope.get("owner") != uid:
        raise ForbiddenError("Only the profile owner can edit this connection")
    if data.ca:
        try:
            if "PRIVATE KEY" in data.ca:
                raise ValueError
            create_default_context_with_extra_ca(data.ca, data.provider)
        except (ValueError, RuntimeError):
            raise BadRequestError("Supply only the CA certificate chain in PEM format.") from None
    if (row.revision if row else 0) != data.revision:
        raise ConflictError("Connection changed. Reload before editing.")
    scope = data.model_dump(exclude={"username", "password", "revision"})
    # Default new connections to group sharing. Never publish an existing restricted
    # credential implicitly when an older client omits the sharing flag.
    if "share_target" not in data.model_fields_set:
        scope["share_target"] = row is None or row.scope.get("share_target") is True
    if role == "member":
        scope.update(owner=uid, share_target=True)
    # An administrator taking over a member profile also takes over its grants.
    if role == "admin" and row and row.scope.get("owner") and not data.password:
        raise BadRequestError("Supply administrator credentials before taking over a member profile")
    if row and not data.password and any(scope[k] != row.scope.get(k) for k in scope
                                        if k not in {"users", "share_target"}):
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
    repository.save(session, row)
    return {"revision": data.revision + 1}


def authorize(session: Session, claims: Claims, target: str, name: str) -> ImportBindingEntity:
    uid, role = actor(session, claims)
    row = repository.binding(session, target, name)
    targets = granted_targets(session, uid, target) if role == "member" else set()
    if role == "viewer" or not row or not _permitted(row, role, targets):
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


def remove_unused(session: Session, claims: Claims, data: ProfileAction) -> None:
    lock_registry(session)
    uid, role = actor(session, claims)
    row = authorize(session, claims, data.target, data.metadata)
    if role != "admin" and row.scope.get("owner") != uid:
        raise ForbiddenError("Only the profile owner or an administrator can delete a profile.")
    if row.revision != data.revision or (row.target, row.name) in repository.references(session, data.target):
        raise ConflictError("Profile changed or is still used by a release or endpoint.")
    repository.remove(session, row)
