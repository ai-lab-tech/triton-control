"""Verify published objects before recording a catalog entry. No execution adapter."""

import hashlib
import re
from contextlib import closing
from dataclasses import asdict
from time import monotonic
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from botocore.exceptions import BotoCoreError, ClientError  # type: ignore[import-untyped]
from sqlmodel import Session

from app.db.entities import CatalogReleaseEntity
from app.exceptions import AppError, BadGatewayError, BadRequestError, ConflictError, ForbiddenError
from app.repositories.release_sources import lock_registry
from app.schemas.model_import import ImportPreview, ImportSource
from app.services.import_bindings import Claims, actor, authorize, resolve
from app.services.local_bindings import ResolvedCredential, _registry_scope
from app.services.publication.errors import PublicationError
from app.services.publication.images import MANIFEST_TYPES
from app.services.publication.models import verify_object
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
    deadline = monotonic() + 300
    with closing(open_client(binding)) as client:
        for entry in publication.plan.source_inventory.files:
            location = {"Bucket": uri.netloc, "Key": "/".join(filter(None, (prefix, entry.path)))}
            verify_object(client, location, entry, versions[entry.path], deadline,
                          read_current=spec.repository_access == "direct-s3")


def verify_image(image: str, binding: ResolvedCredential | None) -> None:
    host, name = image.split("/", 1)
    repository, digest = name.split("@")
    auth = None
    if binding:
        _registry_scope(binding, image)
        auth = (binding.username.get_secret_value(), binding.password.get_secret_value())
    elif host not in {"nvcr.io", "ghcr.io", "registry.k8s.io", "docker.io", "quay.io"}:
        raise ForbiddenError("Select registry pull access for this image host.")
    if host == "docker.io":
        host = "registry-1.docker.io"
    url = f"https://{host}/v2/{repository}/manifests/{digest}"
    headers = {"Accept": MANIFEST_TYPES}
    with httpx.Client(timeout=10, follow_redirects=False) as client:
        response = client.get(url, headers=headers, auth=auth)
        challenge = response.headers.get("www-authenticate", "")
        if response.status_code == 401 and challenge.lower().startswith("bearer "):
            params = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
            realm = urlsplit(params.get("realm", ""))
            # Never forward a pull credential to a challenge-selected third party.
            if (realm.scheme != "https" or realm.username is not None
                    or realm.netloc not in {host, "auth.docker.io" if host == "registry-1.docker.io" else host}):
                raise ForbiddenError("Registry token issuer is outside the configured host.")
            token = client.get(realm.geturl(), auth=auth, params={
                "service": params.get("service", host), "scope": f"repository:{repository}:pull",
            })
            token.raise_for_status()
            payload = token.json()
            headers = {**headers, "Authorization": "Bearer " + (payload.get("token") or payload["access_token"])}
            response = client.get(url, headers=headers)
        response.raise_for_status()
        if "sha256:" + hashlib.sha256(response.content).hexdigest() != digest:
            raise ConflictError("Registry manifest differs from the published digest.")


def inspect_release(session: Session, claims: Claims, data: ImportPreview, *, persist: bool) -> dict[str, Any]:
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
    storage = data.storage or (data.metadata if source.provider == "s3" else None)
    errors: dict[str, str] = {}
    try:
        if not storage:
            raise BadRequestError("Choose a model storage read connection.")
        verify_files(resolve(rows[storage]), publication)
    except AppError as exc:
        errors["storage"] = exc.detail
    except PublicationError:
        errors["storage"] = "Model file size, version or hash differs from the published inventory."
    except ClientError as exc:
        missing = exc.response["Error"]["Code"] in {"NoSuchKey", "NoSuchVersion", "404"}
        errors["storage"] = "Incomplete upload or missing model version." if missing else "Check S3 read access."
    except (BotoCoreError, OSError, ValueError):
        errors["storage"] = "Could not read all model files. Check the endpoint, CA and permissions."
    try:
        verify_image(release.spec.image, resolve(rows[data.registry]) if data.registry else None)
    except AppError as exc:
        errors["registry"] = exc.detail
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        errors["registry"] = "Cannot pull the published manifest. Check image availability and registry access."

    identity = publication.identity
    link = data.link
    if identity.version_id:
        link = link.partition("?")[0] + "?versionId=" + quote(identity.version_id, safe="")
    snapshot = {
        "target": data.target, "link": link, "commit": publication.commit, "object": asdict(identity),
        "digest": publication.digest, "metadata": data.metadata, "storage": storage, "registry": data.registry,
        "revisions": revisions, "endpoint": source.scope["endpoint"],
        "storage_endpoint": rows[storage].scope["endpoint"] if storage and "storage" not in errors else None,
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
        return {"entry": snapshot, "errors": errors}
    existing = session.get(CatalogReleaseEntity, (data.target, publication.digest))
    if existing:
        return {"entry": existing.snapshot, "reused": True}
    session.add(CatalogReleaseEntity(target=data.target, digest=publication.digest,
                                     actor_id=actor(session, claims)[0], snapshot=snapshot))
    session.commit()
    return {"entry": snapshot, "reused": False}
