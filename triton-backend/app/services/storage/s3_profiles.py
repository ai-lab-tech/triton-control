"""Global, admin-managed S3 deployment profiles."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from sqlmodel import Session

from app.core import installation_policy
from app.core.access_control import require_admin, require_member_or_admin
from app.core.crypto import decrypt_secret, encrypt_secret, hash_secret, is_secret_set
from app.core.identity import require_user_entity
from app.db.entities import S3ProfileEntity
from app.exceptions import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from app.repositories import mlflow, publish_destinations, s3_profiles, workflow_s3_credentials
from app.schemas import CreateS3ProfileRequest, S3ProfileDTO, UpdateS3ProfileRequest
from app.services.storage.s3_client import S3Config, build_s3_client, normalize_s3_path
from app.services.workflows.credentials import sync_profile_credentials


def list_profiles(session: Session, claims: dict[str, Any], include_publication: bool = False) -> list[S3ProfileDTO]:
    require_member_or_admin(claims)
    user = require_user_entity(session, claims)
    admin = user.role.lower() == "admin" and not (claims.get("token_use") or claims.get("build_task_id"))
    if include_publication and not admin:
        raise ForbiddenError("Only an interactive administrator can manage publication profiles")
    return profile_dtos(session, include_destination_names=admin, include_publication=include_publication)


def profile_dtos(
    session: Session, *, include_secret: bool = False, include_destination_names: bool = False,
    include_publication: bool = False,
) -> list[S3ProfileDTO]:
    """Mark the current MLflow artifact profile without changing its stored name."""
    installation = mlflow.get(session)
    profile_id = installation.s3_profile_id if installation else None
    usage = publish_destinations.destination_usage(session)
    workflows: dict[int, list[str]] = {}
    if include_destination_names:
        for credential in workflow_s3_credentials.list_all(session):
            if credential.s3_profile_id is not None:
                workflows.setdefault(credential.s3_profile_id, []).append(credential.name)
    return [
        _to_dto(profile, include_secret=include_secret, used_by_mlflow=profile.id == profile_id).model_copy(update={
            "workflow_credentials": workflows.get(profile.id or 0, []),
            "used_by_publish_destination": profile.id in usage,
            "publish_destinations": usage.get(profile.id or 0, []) if include_destination_names else [],
        })
        for profile in s3_profiles.list_all(session, include_publication=include_publication and not include_secret)
    ]


def resolve_profile_reference(session: Session, claims: dict[str, Any], name: str) -> dict[str, int | str]:
    """Resolve a visible profile name without exposing any storage credentials."""
    require_member_or_admin(claims)
    require_user_entity(session, claims)
    profiles = s3_profiles.list_by_name(session, _clean_required(name, "Profile name"))
    if not profiles:
        raise NotFoundError("S3 profile not found")
    if len(profiles) > 1:
        raise ConflictError("S3 profile name is ambiguous; ask an administrator to assign unique profile names")
    profile = profiles[0]
    if claims.get("token_use") == "mlflow_workflow" and claims.get("allowed_s3_profile_id") != profile.id:
        raise ForbiddenError("Workflow token cannot access this S3 profile")
    return {"id": profile.id or 0, "name": profile.name}


def _require_interactive_publisher(claims: dict[str, Any]) -> None:
    if claims.get("token_use") or claims.get("build_task_id"):
        raise ForbiddenError("Manage publication profiles in an interactive administrator session")


def create_profile(
    session: Session,
    claims: dict[str, Any],
    request: CreateS3ProfileRequest,
) -> S3ProfileDTO:
    installation_policy.require("trust_admin")
    require_admin(claims)
    if request.publication_only:
        _require_interactive_publisher(claims)
    owner = require_user_entity(session, claims)
    owner_id = owner.id or 0
    name = _clean_required(request.name, "Profile name")
    if s3_profiles.list_by_name(session, name, include_publication=True):
        raise ConflictError("S3 profile name already exists")
    secret = _clean_required(request.secret_key, "S3 secret key")
    profile = s3_profiles.create(
        session,
        publication_only=request.publication_only,
        owner_user_id=owner_id,
        name=name,
        endpoint=_normalize_endpoint(request.endpoint, publication=request.publication_only),
        bucket=_clean_required(request.bucket, "S3 bucket"),
        region=_clean_optional(request.region) or "us-east-1",
        access_key=_clean_required(request.access_key, "S3 access key"),
        secret_key_hash=hash_secret(secret),
        secret_key_enc=encrypt_secret(secret),
        prefix=_clean_prefix(request.prefix),
        force_path_style=bool(request.force_path_style),
        ca_certificate=(request.ca_certificate or "").strip(),
    )
    return _to_dto(profile)


def update_profile(
    session: Session,
    claims: dict[str, Any],
    profile_id: int,
    request: UpdateS3ProfileRequest,
) -> S3ProfileDTO:
    require_admin(claims)
    require_user_entity(session, claims)
    profile = _get_profile(session, profile_id)
    if profile.publication_only:
        _require_interactive_publisher(claims)
    installation = mlflow.get(session)
    if installation is not None and installation.s3_profile_id == profile_id:
        raise ConflictError("This S3 profile is used by MLflow; uninstall MLflow before changing or deleting it")
    if installation_policy.mode() == "production":
        session.refresh(profile, with_for_update=True)
        for field in ("name", "endpoint", "bucket", "region", "prefix", "force_path_style", "ca_certificate"):
            value = getattr(request, field)
            if value is not None and value != getattr(profile, field):
                raise ForbiddenError("Credential scope and trust changes require independent review")
    linked_credentials = ([] if profile.publication_only
                          else workflow_s3_credentials.list_for_profile(session, profile_id))
    if request.name is not None:
        name = _clean_required(request.name, "Profile name")
        existing = s3_profiles.list_by_name(session, name, include_publication=True)
        if any(row.id != profile.id for row in existing):
            raise ConflictError("S3 profile name already exists")
        profile.name = name
    if request.endpoint is not None:
        profile.endpoint = _normalize_endpoint(request.endpoint, publication=profile.publication_only)
    if request.bucket is not None:
        profile.bucket = _clean_required(request.bucket, "S3 bucket")
    if request.region is not None:
        profile.region = _clean_optional(request.region) or "us-east-1"
    if request.access_key is not None:
        profile.access_key = _clean_required(request.access_key, "S3 access key")
    if request.secret_key is not None and is_secret_set(request.secret_key):
        secret = _clean_required(request.secret_key, "S3 secret key")
        profile.secret_key_hash = hash_secret(secret)
        profile.secret_key_enc = encrypt_secret(secret)
    if request.prefix is not None:
        profile.prefix = _clean_prefix(request.prefix)
    if request.force_path_style is not None:
        profile.force_path_style = bool(request.force_path_style)
    if request.ca_certificate is not None:
        profile.ca_certificate = request.ca_certificate.strip()
    profile.updated_at = datetime.utcnow()
    # Persist pending status with the profile, so interrupted syncs remain visible.
    for linked in linked_credentials:
        linked.sync_error = "Profile updated; S3 configuration synchronization pending."
        session.add(linked)
    profile = s3_profiles.save(session, profile)
    if installation_policy.mode() == "development" and not profile.publication_only:
        sync_profile_credentials(session, profile_id)
    return _to_dto(profile)


def check_access(session: Session, claims: dict[str, Any], profile_id: int) -> dict[str, str]:
    """Probe only the saved prefix. Never return object names or provider errors."""
    installation_policy.require("trust_admin")
    require_admin(claims)
    _require_interactive_publisher(claims)
    user = require_user_entity(session, claims)
    if not user.is_active or user.role.lower() != "admin":
        raise ForbiddenError("Active administrator required")
    profile = _get_profile(session, profile_id)
    prefix = normalize_s3_path(profile.prefix)
    config = S3Config(
        s3_endpoint=profile.endpoint, s3_bucket=profile.bucket, s3_region=profile.region,
        s3_access_key=profile.access_key, s3_secret_key_enc=profile.secret_key_enc,
        s3_use_https=urlparse(profile.endpoint).scheme == "https",
        s3_verify_ssl=True, s3_ca_certificate=profile.ca_certificate,
        s3_address_style="path" if profile.force_path_style else "virtual",
    )
    try:
        client = build_s3_client(
            config, client_config=Config(connect_timeout=3, read_timeout=5, retries={"max_attempts": 0}),
        )
        try:
            client.list_objects_v2(Bucket=profile.bucket, Prefix=f"{prefix}/" if prefix else "", MaxKeys=1)
        finally:
            client.close()
    except (BotoCoreError, ClientError, ValueError):
        raise BadRequestError(
            "Cannot list this S3 prefix. Check the endpoint, credentials and ListBucket access."
        ) from None
    return {"status": "listed"}


def delete_profile(session: Session, claims: dict[str, Any], profile_id: int) -> dict[str, str]:
    require_admin(claims)
    require_user_entity(session, claims)
    profile = _get_profile(session, profile_id)
    if profile.publication_only:
        _require_interactive_publisher(claims)
    installation = mlflow.get(session)
    if installation is not None and installation.s3_profile_id == profile_id:
        raise ConflictError("This S3 profile is used by MLflow; uninstall MLflow before changing or deleting it")
    if publish_destinations.uses_profile(session, profile_id):
        raise ConflictError("Choose a different S3 profile for the publish destination before deleting this profile")
    if workflow_s3_credentials.list_for_profile(session, profile_id):
        raise ConflictError("Delete linked workflow S3 credentials before deleting this profile")
    s3_profiles.delete(session, profile)
    return {"status": "deleted"}


def _get_profile(session: Session, profile_id: int) -> S3ProfileEntity:
    profile = session.get(S3ProfileEntity, profile_id)
    if not profile:
        raise NotFoundError("S3 profile not found")
    return profile


def _to_dto(
    profile: S3ProfileEntity, *, include_secret: bool = False, used_by_mlflow: bool = False,
) -> S3ProfileDTO:
    expose_key = include_secret and not profile.publication_only and installation_policy.mode() == "development"
    return S3ProfileDTO(
        id=profile.id or 0,
        name=profile.name,
        publication_only=profile.publication_only,
        used_by_mlflow=used_by_mlflow,
        endpoint=profile.endpoint,
        bucket=profile.bucket,
        region=profile.region or "us-east-1",
        access_key=profile.access_key,
        secret_key=decrypt_secret(profile.secret_key_enc or "") if expose_key else "",
        prefix=profile.prefix or "",
        force_path_style=bool(profile.force_path_style),
        ca_certificate=profile.ca_certificate or "",
    )


def _normalize_endpoint(endpoint: str | None, *, publication: bool = False) -> str:
    value = _clean_required(endpoint, "S3 endpoint").rstrip("/")
    if not (value.startswith("http://") or value.startswith("https://")):
        value = f"https://{value}"
    parsed = urlparse(value)
    if publication and (parsed.scheme != "https" or parsed.path.strip("/") or parsed.username or parsed.password
                        or parsed.query or parsed.fragment):
        raise BadRequestError("Publication requires a credential-free HTTPS service endpoint")
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise BadRequestError("S3 endpoint must be an http(s) URL")
    return value


def _clean_required(value: str | None, label: str) -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        raise BadRequestError(f"{label} is required")
    return cleaned


def _clean_optional(value: str | None) -> str | None:
    cleaned = (value or "").strip()
    return cleaned or None


def _clean_prefix(value: str | None) -> str:
    return normalize_s3_path(value)
