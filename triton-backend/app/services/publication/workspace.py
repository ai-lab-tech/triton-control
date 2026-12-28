"""Publish an authorized task using its stored destination and current validation evidence."""

import base64
import re
import time
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import quote, urlsplit
from uuid import UUID

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from sqlmodel import Session

from app.core.canonical import digest
from app.core.crypto import decrypt_secret
from app.core.identity import require_user_entity
from app.exceptions import ConflictError
from app.repositories import preparation
from app.schemas.materialization import MaterializationPlan
from app.schemas.publish_destinations import PublicationPlan, PublishCredentials, WorkspacePublish, WriterConnection
from app.schemas.serving_metadata import ServingRelease, ServingTarget
from app.services import publish_destinations as destinations
from app.services.candidates.artifacts import CaptureLimits
from app.services.candidates.profiles import matching_read_profiles, source_from_profile
from app.services.preparation_settings import effective
from app.services.publication.connections import s3_credentials, trust_bundle
from app.services.publication.errors import PublicationError, publication_errors
from app.services.publication.models import destination_files, model_prefix, require_versioning
from app.services.publication.service import publish, read_file
from app.services.publication.storage import GitStore, MetadataStore, S3Store, missing, run_git, target_document_name
from app.services.publication.workspace_bundle import freeze
from app.services.serving_metadata import load_metadata


def writer(session: Session, reference: UUID | int) -> tuple[WriterConnection, PublishCredentials]:
    row = destinations.resolve_storage(session, reference)
    return destinations.details(row), PublishCredentials.model_validate_json(decrypt_secret(row.credential_enc))


def s3_writer(stack: ExitStack, config: WriterConnection, keys: PublishCredentials) -> Any:
    client = boto3.client(
        "s3",
        endpoint_url=config.endpoint,
        region_name=config.region,
        verify=stack.enter_context(trust_bundle(config.ca_pem)),
        config=Config(signature_version="s3v4", s3={"addressing_style": config.addressing}),
        **s3_credentials(config, keys),
    )
    stack.callback(client.close)
    return client


def git_checkout(
    stack: ExitStack, config: WriterConnection, keys: PublishCredentials, branch: str
) -> tuple[Path, dict[str, str]]:
    username = "x-access-token" if config.kind == "github" else "oauth2"
    auth = base64.b64encode(f"{username}:{keys.secret.get_secret_value()}".encode()).decode("ascii")
    endpoint = config.endpoint.rstrip("/").removesuffix(".git") + ".git"
    env = {
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ALLOW_PROTOCOL": "https",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": f"http.{endpoint}.extraHeader",
        "GIT_CONFIG_VALUE_0": "Authorization: Basic " + auth,
    }
    ca = stack.enter_context(trust_bundle(config.ca_pem))
    if isinstance(ca, str):
        env["GIT_SSL_CAINFO"] = ca
    repo = Path(stack.enter_context(TemporaryDirectory()))
    run_git(
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "http.followRedirects=false",
        "clone",
        "--single-branch",
        "--branch",
        branch,
        "--",
        endpoint,
        str(repo),
        environment=env,
    )
    for name, value in (
        ("core.hooksPath", "/dev/null"),
        ("http.followRedirects", "false"),
        ("user.name", "Triton Control"),
        ("user.email", "publication@localhost"),
    ):
        run_git("config", "--local", name, value, cwd=repo)
    return repo, env


def export(
    stack: ExitStack,
    root: Path,
    session: Session,
    plan: PublicationPlan,
    filename: str,
    *, allow_untested: bool = False, limits: CaptureLimits | None = None, source_client: Any = None,
) -> str:
    destination = plan.destination
    model = s3_writer(stack, *writer(session, destination.model_connection))
    config, keys = writer(session, destination.metadata_connection)
    pointer = target_document_name(load_metadata(read_file(root / "target.json")).document.metadata.name)
    prior_target = None
    prior_release = None
    store: MetadataStore
    if destination.metadata:
        location = destination.metadata
        client = s3_writer(stack, config, keys)
        if destination.require_s3_versioning:
            require_versioning(client, location.bucket)
        store = S3Store(client, location.bucket, location.prefix, require_versions=destination.require_s3_versioning)
        try:
            response = client.get_object(Bucket=store.bucket, Key=store.prefix + pointer)
        except ClientError as error:
            if not missing(error):
                raise
        else:
            with response["Body"] as stream:
                prior_target = load_metadata(stream.read(4 * 1024**2 + 1))
    else:
        if not destination.branch:
            raise PublicationError("Missing publication branch")
        repo, env = git_checkout(stack, config, keys, destination.branch)
        store = GitStore(repo)
        path = repo / pointer
        if path.is_symlink():
            raise PublicationError("Invalid target path")
        if path.exists():
            prior_target = load_metadata(read_file(path))
    if prior_target is not None:
        if not isinstance(prior_target.document, ServingTarget):
            raise PublicationError("Invalid previous target")
        ref = prior_target.document.spec.release
        if not re.fullmatch(r"release-[a-z0-9-]+[.][a-z0-9-]+[.]json", ref.uri):
            raise PublicationError("Invalid previous release reference")
        if isinstance(store, S3Store):
            with store.client.get_object(Bucket=store.bucket, Key=store.prefix + ref.uri)["Body"] as body:
                prior = load_metadata(body.read(4 * 1024**2 + 1))
        else:
            previous_file = repo / ref.uri
            if previous_file.is_symlink():
                raise PublicationError("Invalid previous release path")
            prior = load_metadata(read_file(previous_file))
        if not isinstance(prior.document, ServingRelease) or prior.digest != ref.digest:
            raise PublicationError("Previous release digest mismatch")
        prior_release = prior.document
    publish(
        root,
        store,
        model,
        destination.models.bucket,
        destination.models.prefix,
        limits or CaptureLimits(),
        prior_target.digest if prior_target else None,
        prior_release=prior_release,
        embed_lineage=True,
        target_name=destination.publication_target,
        metadata_only=source_client is None,
        source_client=source_client,
        allow_untested=allow_untested,
        require_versions=destination.require_s3_versioning,
    )
    if destination.metadata:
        key = "/".join(filter(None, (destination.metadata.prefix, filename)))
        version = client.head_object(Bucket=destination.metadata.bucket, Key=key).get("VersionId")
        link = f"s3://{destination.metadata.bucket}/{key}"
        if not version or version == "null":
            if destination.require_s3_versioning:
                raise PublicationError("Published release has no immutable S3 version")
            return link
        return f"{link}?versionId={quote(version, safe='')}"
    run_git("push", "origin", f"HEAD:refs/heads/{destination.branch}", cwd=repo, environment=env)
    commit = run_git("rev-parse", "HEAD", cwd=repo).decode().strip()
    separator = "/-/blob/" if config.kind == "gitlab" else "/blob/"
    return config.endpoint.rstrip("/").removesuffix(".git") + separator + commit + "/" + filename


def _candidate_reader(stack: ExitStack, session: Session, claims: dict[str, Any], bundle: Path) -> Any:
    release = load_metadata(read_file(bundle / "release.json")).document
    if not isinstance(release, ServingRelease):
        raise PublicationError("Expected a candidate release")
    uri = urlsplit(release.spec.repository.uri)
    folder = uri.path.strip("/")
    profiles = [profile for profile in matching_read_profiles(session, claims, uri.netloc, folder)
                if not profile.publication_only]
    if not profiles or profiles[0].id is None:
        raise ConflictError("Configure a development S3 profile for the saved candidate repository.")
    profile = profiles[0]
    prefix = (profile.prefix or "").strip("/")
    if any((other.prefix or "").strip("/") == prefix and other.endpoint != profile.endpoint for other in profiles[1:]):
        raise ConflictError("The candidate repository matches multiple S3 endpoints.")
    source = source_from_profile(session, claims, profiles[0].id, folder.removeprefix(prefix).strip("/"))
    stack.callback(source.client.close)
    return source.client


@publication_errors()
def publish_task(session: Session, claims: dict[str, Any], task_id: UUID, request: WorkspacePublish) -> dict[str, Any]:
    plan = destinations.publication_plan(session, claims, task_id)
    revision = digest(plan.model_dump(mode="json"))
    if request.destination_revision != revision:
        raise ConflictError("The destination changed. Review it again.")
    omitted = set() if request.serving_resources else {"serving_resources"}
    omitted.add("transfer_from_candidate")
    request_id = digest(request.model_dump(mode="json", exclude=omitted))
    policy = effective(session, task_id)
    limits = CaptureLimits.from_policy(policy)
    if request.attempt is None and policy.require_model_validation:
        raise ConflictError("A passing model test is required before publication.")
    existing = preparation.publication_receipt(session, task_id, request_id)
    with ExitStack() as stack:
        root = Path(stack.enter_context(TemporaryDirectory()))
        filename = freeze(
            root, session, claims, task_id, request.identity, request.attempt, revision, plan.destination,
            request.serving_resources,
        )
        materialization = MaterializationPlan.model_validate_json(read_file(root / "plan.json"))
        folder = plan.destination.models
        model = s3_writer(stack, *writer(session, plan.destination.model_connection))
        if plan.destination.require_s3_versioning:
            require_versioning(model, folder.bucket)
        source_client = None
        if request.transfer_from_candidate and existing is None:
            source_client = _candidate_reader(stack, session, claims, root)
        else:
            uploads, _ = destination_files(
                model, folder.bucket, model_prefix(folder.prefix, materialization), materialization.source_inventory,
                time.monotonic() + limits.deadline_seconds, prepare=existing is None,
                require_versions=plan.destination.require_s3_versioning,
            )
            if uploads:
                return {"uploads": uploads, "ca_pem": plan.model_writer.ca_pem}
        if existing is not None:
            return existing
        link = export(stack, root, session, plan, filename, limits=limits, allow_untested=request.attempt is None,
                      source_client=source_client)
    return record_release(session, claims, task_id, request_id, link, filename, plan, request.attempt)


def record_release(session: Session, claims: dict[str, Any], task_id: UUID, request_id: str, link: str,
                   filename: str, plan: PublicationPlan, attempt: str | None) -> dict[str, Any]:
    task = preparation.get(session, task_id)
    result = {
        "request": request_id,
        "release_link": link,
        "validation": attempt or "not_tested",
        "destination": plan.destination.name,
        "version": filename,
    }
    task.revision += 1
    session.add(task)
    preparation.add_event(session, task, require_user_entity(session, claims).id or 0, "published", result)
    session.commit()
    return result
