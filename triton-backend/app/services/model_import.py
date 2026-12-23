"""Verify published objects before recording a catalog entry. No execution adapter."""

import hashlib
from contextlib import closing
from dataclasses import asdict
from time import monotonic
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from botocore.exceptions import BotoCoreError, ClientError
from sqlmodel import Session

from app.core.tls import create_default_context_with_extra_ca
from app.db.entities import CatalogReleaseEntity, ImportBindingEntity
from app.exceptions import AppError, BadGatewayError, BadRequestError, ConflictError, ForbiddenError
from app.repositories import model_import as repository_store
from app.repositories.release_sources import lock_registry
from app.schemas.model_import import ImportPreview, ImportSource, ProfileAction
from app.services.candidates.artifacts import CaptureLimits
from app.services.import_bindings import Claims, actor, authorize, profiles, resolve
from app.services.local_bindings import ResolvedCredential, require_registry_scope
from app.services.materialization.normalization import MaterializationError
from app.services.materialization.s3 import VersionedS3
from app.services.oci import pull_manifest
from app.services.publication.errors import PublicationError
from app.services.publication.models import check_object_metadata, verify_object
from app.services.release_reader.published import Published, browse, read_published
from app.services.release_reader.s3 import open_client
from app.services.storage.s3_client import s3_prefix_contains


def discover(session: Session, claims: Claims, source: ImportSource) -> list[str]:
    row = authorize(session, claims, source.target, source.metadata)
    if row.scope["storage_only"]:
        raise ForbiddenError("This connection is restricted to model storage")
    binding = resolve(row)
    if binding.provider not in {"git", "s3"}:
        raise BadRequestError("Choose Git or S3 metadata")
    revision = row.revision
    try:
        links = browse(binding)
    except (ValueError, ClientError, BotoCoreError, OSError):
        raise BadGatewayError("Cannot list published releases. Check metadata read and list permissions.") from None
    if authorize(session, claims, source.target, source.metadata).revision != revision:
        raise ConflictError("Connection changed. Browse again.")
    return links


def verify_files(binding: ResolvedCredential, publication: Published) -> None:
    spec = publication.release.spec
    uri = urlsplit(spec.repository.uri)
    prefix = uri.path.strip("/")
    if (binding.provider != "s3" or uri.scheme != "s3" or binding.scope["bucket"] != uri.netloc
            or not s3_prefix_contains(binding.scope["prefix"], prefix)):
        raise ForbiddenError("Choose an S3 connection scoped to the published bucket and prefix.")
    versions = {obj.path: obj.version_id for obj in publication.plan.objects}
    started = monotonic()
    deadline = started + 300
    with closing(open_client(binding)) as client:
        if spec.repository_access == "direct-s3":
            try:
                paths = VersionedS3(client, uri.netloc, prefix).paths(CaptureLimits(deadline_seconds=300), started)
            except MaterializationError as exc:
                raise PublicationError("Cannot verify the published S3 folder") from exc
            if paths != set(versions):
                raise PublicationError("Published S3 files differ from the inventory")
        for entry in publication.plan.source_inventory.files:
            location = {"Bucket": uri.netloc, "Key": "/".join(filter(None, (prefix, entry.path)))}
            version = versions[entry.path]
            if spec.repository_access == "direct-s3":
                if monotonic() >= deadline:
                    raise TimeoutError("Model verification timed out")
                head = client.head_object(**location, ChecksumMode="ENABLED")
                if version and head.get("VersionId") != version:
                    raise PublicationError("The published S3 version is no longer current")
                check_object_metadata(client, location, head, entry, version, deadline)
            else:
                verify_object(client, location, entry, version, deadline)


def verify_image(image: str, binding: ResolvedCredential | None) -> None:
    host, name = image.split("/", 1)
    repository, digest = name.split("@")
    auth = None
    if binding:
        require_registry_scope(binding, image)
        auth = (binding.username.get_secret_value(), binding.password.get_secret_value())
    elif host not in {"nvcr.io", "ghcr.io", "registry.k8s.io", "docker.io", "quay.io"}:
        raise ForbiddenError("Select registry pull access for this image host.")
    if host == "docker.io":
        host = "registry-1.docker.io"
    ca = binding.scope.get("ca_certificate") if binding else None
    verify = create_default_context_with_extra_ca(ca, "Registry") if ca else True
    with httpx.Client(timeout=10, follow_redirects=False, trust_env=False, verify=verify) as client:
        response = pull_manifest(client, host, repository, digest, auth)
        if "sha256:" + hashlib.sha256(response.content).hexdigest() != digest:
            raise ConflictError("Registry manifest differs from the published digest.")


def _matching_profiles(rows: list[ImportBindingEntity], publication: Published) -> tuple[list[str], list[str]]:
    """Prefer administrator-managed and narrowly scoped profiles within the selected target."""
    uri = urlsplit(publication.release.spec.repository.uri)
    host, path = publication.release.spec.image.split("/", 1)
    repository = path.partition("@")[0]
    storage, registry = [], []
    for row in sorted(rows, key=lambda r: ("owner" in r.scope, -len(r.scope["prefix"] or ""), r.name)):
        scope = row.scope
        prefix = scope["prefix"] or ""
        if (scope["provider"] == "s3" and scope["bucket"] == uri.netloc
                and s3_prefix_contains(prefix, uri.path.strip("/"))):
            storage.append(row.name)
        if (scope["provider"] == "registry" and urlsplit(scope["endpoint"]).netloc == host
                and (repository == prefix or repository.startswith(prefix + "/"))):
            registry.append(row.name)
    return storage, registry


def inspect_release(session: Session, claims: Claims, data: ImportPreview, *, persist: bool,
                    auto_profiles: bool = False) -> dict[str, Any]:
    names = {name for name in (data.metadata, data.storage, data.registry) if name}
    if persist and not data.expected_hash:
        raise BadRequestError("Import requires the selected metadata hash")
    rows = {name: authorize(session, claims, data.target, name) for name in names}
    revisions = {name: row.revision for name, row in rows.items()}
    if rows[data.metadata].scope["storage_only"]:
        raise ForbiddenError("This connection is restricted to model storage")
    source = resolve(rows[data.metadata])
    if source.provider not in {"git", "s3"}:
        raise BadRequestError("Choose Git or S3 metadata")
    try:
        publication = read_published(source, data.link, data.expected_hash)
    except (ValueError, KeyError, BotoCoreError, ClientError, OSError):
        raise BadRequestError("Invalid or incomplete published metadata. Check the release link.") from None

    release = publication.release
    storage_options, registry_options = _matching_profiles(
        profiles(session, claims, data.target), publication,
    ) if auto_profiles and not persist else ([], [])

    def credential(name: str) -> ResolvedCredential:
        if name not in rows:
            rows[name] = authorize(session, claims, data.target, name)
            revisions[name] = rows[name].revision
        return resolve(rows[name])

    errors: dict[str, str] = {}
    needs: list[str] = []
    storage = data.storage or (data.metadata if source.provider == "s3" else None)
    storage_candidates: list[str | None] = [*storage_options] if storage_options and not data.storage else [storage]
    for storage in storage_candidates:
        try:
            if not storage:
                raise BadRequestError("Choose a model storage read connection.")
            verify_files(credential(storage), publication)
            errors.pop("storage", None)
            break
        except PublicationError:
            errors["storage"] = "Model file size, version or hash differs from the published inventory."
            break
        except ClientError as exc:
            if exc.response["Error"]["Code"] in {"NoSuchKey", "NoSuchVersion", "404"}:
                errors["storage"] = "Incomplete upload or missing model version."
                break
            errors["storage"] = "Check S3 read access."
        except AppError as exc:
            errors["storage"] = exc.detail
        except (BotoCoreError, OSError, ValueError):
            errors["storage"] = "Could not read all model files. Check the endpoint, CA and permissions."
    else:
        needs.append("storage")

    registry = data.registry
    registry_candidates: list[str | None] = [data.registry] if data.registry else [*registry_options, None]
    for registry in registry_candidates:
        try:
            verify_image(release.spec.image, credential(registry) if registry else None)
            errors.pop("registry", None)
            break
        except ConflictError as exc:
            errors["registry"] = exc.detail
            break
        except AppError as exc:
            errors["registry"] = exc.detail
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError, AttributeError):
            errors["registry"] = "Cannot pull the published manifest. Check image availability and registry access."
    else:
        needs.append("registry")

    names = {name for name in (data.metadata, storage, registry) if name}
    revisions = {name: revisions[name] for name in names}
    identity = publication.identity
    link = data.link
    if identity.version_id:
        link = link.partition("?")[0] + "?versionId=" + quote(identity.version_id, safe="")
    snapshot = {
        "target": data.target, "link": link, "commit": publication.commit, "object": asdict(identity),
        "digest": publication.digest, "metadata": data.metadata, "storage": storage, "registry": registry,
        "revisions": revisions, "endpoint": source.scope["endpoint"],
        "storage_endpoint": rows[storage].scope["endpoint"] if storage and "storage" not in errors else None,
        "lineage": publication.lineage.model_dump(mode="json") if publication.lineage else None,
        "validation": publication.validation, "release": release.model_dump(mode="json", by_alias=True),
        "versions": {v.path: v.version_id for v in publication.plan.objects},
    }
    if persist:
        if errors:
            raise ConflictError(" ".join(errors.values()))
        lock_registry(session)
    for name in names:
        if authorize(session, claims, data.target, name).revision != revisions[name]:
            raise ConflictError("Connection changed. Test access again.")
    if not persist:
        return {"entry": snapshot, "errors": errors, "needs": needs}
    existing = repository_store.release(session, data.target, publication.digest)
    if existing:
        return {"entry": existing.snapshot, "reused": True}
    repository_store.save(session, CatalogReleaseEntity(
        target=data.target, digest=publication.digest, actor_id=actor(session, claims)[0], snapshot=snapshot,
    ))
    return {"entry": snapshot, "reused": False}


def test_connection(session: Session, claims: Claims, data: ProfileAction) -> str:
    row = authorize(session, claims, data.target, data.metadata)
    if row.revision != data.revision:
        raise ConflictError("Profile changed. Refresh and retry.")
    binding = resolve(row)
    if binding.provider == "git":
        discover(session, claims, data)
        return "Repository read succeeded."
    if binding.provider != "s3":
        raise BadRequestError("Test container image access during release import.")
    prefix = binding.scope["prefix"]
    try:
        with closing(open_client(binding)) as client:
            client.list_objects_v2(Bucket=binding.scope["bucket"], Prefix=prefix + "/" if prefix else "", MaxKeys=1)
    except (ValueError, ClientError, BotoCoreError, OSError):
        raise BadGatewayError("Cannot list this prefix. Check list permission, endpoint and certificate.") from None
    return "S3 listing succeeded. File reads are verified during import."
