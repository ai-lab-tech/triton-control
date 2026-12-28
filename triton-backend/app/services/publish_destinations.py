"""Authorize development destinations and compose the runner inputs from scoped grants."""

import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from pydantic import SecretStr, ValidationError
from sqlmodel import Session

from app.core import installation_policy
from app.core.canonical import digest
from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.identity import require_user_entity
from app.db.entities import PublishConnectionEntity, PublishDestinationEntity, S3ProfileEntity
from app.exceptions import BadRequestError, ForbiddenError, NotFoundError
from app.repositories import handoffs, preparation, teams
from app.repositories import publish_destinations as registry
from app.schemas.publish_destinations import (
    Choices,
    ConnectionDetails,
    Destination,
    DestinationCheck,
    DestinationInput,
    GitProfileUpdate,
    GitRepository,
    NewConnection,
    Preview,
    PublicationPlan,
    PublishCredentials,
    WriterConnection,
    WriterOptions,
)
from app.services.builds.access import task_scope
from app.services.materialization.startup import REPOSITORY_STARTUP_ARGS
from app.services.preparation import authorize_task_access, can_select_destination
from app.services.publication import connections
from app.services.publication.storage import target_document_name

Claims = dict[str, Any]


def actor(session: Session, claims: Claims, *, admin: bool = False) -> bool:
    installation_policy.require("development_jobs")
    if claims.get("token_use"):
        raise ForbiddenError("Use an interactive Control session")
    user = require_user_entity(session, claims)
    role = user.role.strip().lower()
    is_admin = role == "admin" and not claims.get("build_task_id")
    if not user.is_active or role not in {"member", "admin"} or (admin and not is_admin):
        raise ForbiddenError("Ask a Control administrator for publication access")
    return is_admin


def details(row: PublishConnectionEntity) -> ConnectionDetails:
    return ConnectionDetails.model_validate(
        {"id": row.id, "name": row.name, "kind": row.kind, "endpoint": row.endpoint, **row.options}
    )


def connections_for_admin(session: Session, claims: Claims) -> WriterOptions:
    actor(session, claims, admin=True)
    usage = registry.destination_usage(session)
    return WriterOptions(
        connections=[details(c).model_copy(update={"publish_destinations": usage.get(c.id, [])})
                     for c in registry.connections(session) if c.s3_profile_id is None],
        identity_endpoint=connections.identity_endpoint(),
    )


def seal(config: WriterConnection, keys: PublishCredentials) -> str:
    if config.workload_identity:
        if connections.identity_endpoint() != config.endpoint or keys.secret or keys.access_key:
            raise BadRequestError("Configure the publication workload identity for this S3 endpoint")
    elif not keys.secret or (config.kind == "s3" and not keys.access_key):
        raise BadRequestError("Supply the required writer credentials")
    return encrypt_secret(
        json.dumps({"access_key": keys.access_key.get_secret_value(), "secret": keys.secret.get_secret_value()})
    )


def add_connection(session: Session, claims: Claims, data: NewConnection) -> ConnectionDetails:
    actor(session, claims, admin=True)
    row = connection_row(data, data.credentials)
    session.add(row)
    session.commit()
    return details(row)


def connection_row(config: WriterConnection, keys: PublishCredentials) -> PublishConnectionEntity:
    return PublishConnectionEntity(
        name=config.name,
        kind=config.kind,
        endpoint=config.endpoint,
        options=config.model_dump(include={"region", "addressing", "ca_pem", "workload_identity"}),
        credential_enc=seal(config, keys),
    )


def rotate(session: Session, claims: Claims, key: UUID, keys: PublishCredentials) -> ConnectionDetails:
    actor(session, claims, admin=True)
    row = registry.connection(session, key)
    if row.s3_profile_id is not None:
        raise BadRequestError("Update the credentials in S3 profiles")
    row.credential_enc = seal(details(row), keys)
    session.add(row)
    session.flush()
    registry.invalidate_checks(session, key)
    session.commit()
    return details(row)


def update_git_profile(session: Session, claims: Claims, key: UUID, data: GitProfileUpdate) -> ConnectionDetails:
    actor(session, claims, admin=True)
    row = registry.connection(session, key)
    if row.kind == "s3":
        raise BadRequestError("Select a Git profile")
    row.name = data.name
    row.options = {**row.options, "ca_pem": data.ca_pem}
    session.add(row)
    session.flush()
    registry.invalidate_checks(session, key)
    session.commit()
    return details(row).model_copy(update={"publish_destinations": registry.destination_usage(session).get(key, [])})


def delete_profile(session: Session, claims: Claims, key: UUID) -> None:
    actor(session, claims, admin=True)
    row = registry.connection(session, key)
    if row.kind == "s3":
        raise BadRequestError("Select a Git profile")
    registry.delete_unused(session, row)


def delete_destination(session: Session, claims: Claims, key: UUID) -> None:
    actor(session, claims, admin=True)
    row = session.get(PublishDestinationEntity, key)
    if row is None:
        raise NotFoundError("Publish destination not found")
    registry.delete_unused(session, row)


def destination(
    row: PublishDestinationEntity, profiles: dict[UUID, int], *,
    task_id: UUID | None = None, inherited: str | None = None,
) -> Destination:
    location = dict(row.location)
    pointer = location.pop("pointer_name", location.get("target_name")) or inherited
    endpoint = location.pop("target_name", None) or inherited
    if task_id and endpoint and not pointer:
        pointer = "task-" + task_id.hex
    return Destination(
        id=row.id,
        team_id=row.team_id,
        name=row.name,
        model_connection=profiles.get(row.model_connection, row.model_connection),
        metadata_connection=profiles.get(row.metadata_connection, row.metadata_connection),
        target_name=endpoint,
        pointer_name=pointer if pointer != endpoint else None,
        **location,
    )


def choices(session: Session, claims: Claims, task_id: UUID | None, *, lock: bool = False) -> Choices:
    task_scope(claims, task_id)
    admin = actor(session, claims, admin=task_id is None)
    team = None
    selected = None
    if task_id is not None:
        user_id, _, eligible = authorize_task_access(session, claims, task_id, lock=lock)
        task = preparation.get(session, task_id)
        if (lock or claims.get("build_task_id")) and not can_select_destination(
            task.state, admin=admin, assigned=eligible and task.assignee_user_id == user_id
        ):
            raise ForbiddenError("Select a destination on a claimed task as its assignee or an administrator")
        if not (admin or eligible) or not teams.get(session, task.assigned_team_id).is_active:
            raise ForbiddenError("Ask the assigned team administrator for destination access")
        team = task.assigned_team_id
        selected = registry.selected(session, task_id)
    entities = registry.destinations(session, team)
    profiles = registry.profile_ids(session, entities)
    inherited = None
    if task_id is not None:
        receipts = handoffs.for_tasks(session, [task_id])
        target_id = receipts[0].payload.get("api_target_id") if receipts else None
        if target_id:
            inherited = "task-" + UUID(target_id).hex
    rows = [destination(row, profiles, task_id=task_id, inherited=inherited) for row in entities]
    return Choices(
        checks=[DestinationCheck(destination_id=row.id, **row.last_check)
                for row in entities if task_id is None and row.last_check],
        destinations=rows, selected=selected if any(d.id == selected for d in rows) else None, can_manage=admin
    )


def branches(session: Session, claims: Claims, key: UUID) -> list[str]:
    actor(session, claims, admin=True)
    row = registry.connection(session, key)
    if row.kind == "s3":
        raise BadRequestError("Select a Git connection")
    try:
        return connections.branch_choices(
            details(row), PublishCredentials.model_validate_json(decrypt_secret(row.credential_enc))
        )
    except Exception:
        raise BadRequestError(
            f"Cannot discover branches for {row.name}. Check the repository or rotate its token in Settings."
        ) from None


def resolve_storage(session: Session, key: UUID | int, *, lock: bool = False) -> PublishConnectionEntity:
    if isinstance(key, UUID):
        row = registry.connection(session, key, lock=lock)
        if row.s3_profile_id is None:
            return row
        key = row.s3_profile_id
    profile = session.get(S3ProfileEntity, key, with_for_update=lock)
    if profile is None:
        raise NotFoundError("S3 profile no longer exists")
    if not profile.publication_only:
        raise BadRequestError("Choose an S3 profile created for publication with dedicated writer credentials")
    try:
        config = WriterConnection(
            name=profile.name, kind="s3", endpoint=profile.endpoint,
            region=profile.region or "us-east-1", addressing="path" if profile.force_path_style else "auto",
            ca_pem=profile.ca_certificate or "",
        )
    except ValidationError:
        raise BadRequestError("Check the S3 profile's HTTPS endpoint, region and CA certificate.") from None
    keys = PublishCredentials(
        access_key=SecretStr(profile.access_key), secret=SecretStr(decrypt_secret(profile.secret_key_enc or "")),
    )
    row = connection_row(config, keys)
    row.s3_profile_id = key
    return row


def probe(session: Session, claims: Claims, data: DestinationInput, *, saving: bool = False) -> DestinationInput:
    actor(session, claims, admin=True)
    if not teams.get(session, data.team_id).is_active:
        raise BadRequestError("Select an active team")
    model = resolve_storage(session, data.model_connection, lock=saving)
    reference = data.metadata_connection
    if isinstance(reference, GitRepository):
        metadata = connection_row(reference, reference.credentials)
    elif reference == data.model_connection:
        metadata = model
    else:
        metadata = resolve_storage(session, reference, lock=saving)
    if model.kind != "s3" or (metadata.kind == "s3") != bool(data.metadata) or (data.metadata and data.branch):
        raise BadRequestError("Select S3 model storage and a matching metadata location")
    current = model
    try:
        keys = PublishCredentials.model_validate_json(decrypt_secret(model.credential_enc))
        connections.check_s3(details(model), keys, data.models, "models", require_versions=data.require_s3_versioning)
        current = metadata
        keys = PublishCredentials.model_validate_json(decrypt_secret(metadata.credential_enc))
        if data.metadata:
            connections.check_s3(
                details(metadata), keys, data.metadata, "", verify_update=True,
                require_versions=data.require_s3_versioning,
            )
        else:
            data = data.model_copy(update={"branch": connections.check_git(details(metadata), keys, data.branch)})
    except connections.ProbeRejected as error:
        raise BadRequestError(f"Connection {current.name}: {error} Then test the connection again.") from None
    except Exception:
        raise BadRequestError(
            f"Connection {current.name} failed. Edit its credentials, folder or branch, then retest."
        ) from None

    if saving:
        def persist(row: PublishConnectionEntity) -> UUID:
            if row.s3_profile_id is not None:
                existing = registry.profile_link(session, row.s3_profile_id)
                if existing:
                    return existing.id
                row.credential_enc = ""
            session.add(row)
            session.flush()
            return row.id

        model_id = persist(model)
        metadata_id = model_id if metadata is model else persist(metadata)
        return data.model_copy(update={"model_connection": model_id, "metadata_connection": metadata_id})
    return data


def check_saved(session: Session, claims: Claims, key: UUID) -> DestinationCheck:
    actor(session, claims, admin=True)
    row = registry.locked_destination(session, key)
    saved = destination(row, registry.profile_ids(session, [row]))
    data = DestinationInput.model_validate(saved.model_dump(exclude={"id", "pointer_name"}))
    try:
        probe(session, claims, data)
        detail = ""
    except (BadRequestError, NotFoundError) as error:
        detail = error.detail
    result = DestinationCheck(destination_id=key, checked_at=datetime.now(UTC), ok=not detail, detail=detail)
    row.last_check = result.model_dump(mode="json", exclude={"destination_id"})
    session.commit()
    return result


def save(session: Session, claims: Claims, data: DestinationInput, key: UUID | None = None) -> Destination:
    checked = probe(session, claims, data, saving=True)
    fields = checked.model_dump(include={"team_id", "name", "model_connection", "metadata_connection"})
    fields["location"] = checked.model_dump(
        mode="json", include={"models", "metadata", "branch", "target_name", "require_s3_versioning",
                              "materializer_image", "serving_resources", "model_storage_binding", "registry_binding"},
    )
    if checked.serving_resources:
        fields["location"]["serving_resources"] = checked.serving_resources.model_dump(by_alias=True)
    fields["last_check"] = {"ok": True, "checked_at": datetime.now(UTC).isoformat()}
    saved = registry.save_destination(session, key, fields)
    return destination(saved, registry.profile_ids(session, [saved]))


def select_destination(session: Session, claims: Claims, task_id: UUID, key: UUID) -> Preview:
    preview = preview_destination(session, claims, task_id, key)
    registry.select_destination(session, task_id, key)
    return preview


def preview_destination(session: Session, claims: Claims, task_id: UUID, key: UUID) -> Preview:
    allowed = choices(session, claims, task_id, lock=True)
    selected = next((item for item in allowed.destinations if item.id == key), None)
    if not selected:
        raise ForbiddenError("Ask the assigned team administrator for this destination")
    target = selected.target_name
    filename = target_document_name(selected.publication_target or "task-" + task_id.hex)
    metadata = selected.metadata
    if metadata:
        metadata_uri = "/".join(filter(None, ("s3://" + metadata.bucket, metadata.prefix, filename)))
    elif isinstance(selected.metadata_connection, UUID):
        metadata_uri = registry.connection(session, selected.metadata_connection).endpoint + " · " + filename
    else:
        raise BadRequestError("Select a saved Git profile for release metadata")
    revision = digest(_plan(session, selected).model_dump(mode="json"))
    return Preview(
        destination_revision=revision,
        target=target,
        model_location="/".join(filter(None, ("s3://" + selected.models.bucket, selected.models.prefix, "models"))),
        metadata_location=metadata_uri,
        ref="refs/heads/" + selected.branch if selected.branch else None,
        startup_args=list(REPOSITORY_STARTUP_ARGS),
    )


def publication_plan(session: Session, claims: Claims, task_id: UUID) -> PublicationPlan:
    allowed = choices(session, claims, task_id, lock=True)
    selected = next((item for item in allowed.destinations if item.id == allowed.selected), None)
    if selected is None:
        raise BadRequestError("Choose a publish destination on the task first")
    return _plan(session, selected)


def _plan(session: Session, selected: Destination) -> PublicationPlan:
    return PublicationPlan(
        destination=selected,
        model_writer=details(resolve_storage(session, selected.model_connection)),
        metadata_writer=details(resolve_storage(session, selected.metadata_connection)),
    )
