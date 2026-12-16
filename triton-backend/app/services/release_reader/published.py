"""Read the immutable release link emitted by publication.workspace.export."""

import re
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import Callable
from urllib.parse import parse_qs, quote, urlsplit

from pydantic import TypeAdapter

from app.core.canonical import digest, inventory_digest
from app.exceptions import BadRequestError, ForbiddenError
from app.schemas.gate_evidence import EvidenceArchive
from app.schemas.lineage import ReleaseLineageV1
from app.schemas.materialization import MaterializationPlan
from app.schemas.serving_metadata import GitLocation, NotTested, ServingRelease
from app.schemas.serving_metadata import Path as Key
from app.services.contract_io import parse_json_document
from app.services.local_bindings import ResolvedCredential
from app.services.publication.service import checked_lineage
from app.services.release_reader.git import GitSnapshot
from app.services.release_reader.s3 import open_client, read_object
from app.services.release_reader.types import MetadataIntegrityError, MetadataObject, ObjectIdentity
from app.services.serving_metadata import load_metadata
from app.services.validation import check_release_binding, check_report, document_digest

RELEASE = re.compile(r"release-[a-z0-9-]+[.][a-z0-9-]+[.]json")
KEY: TypeAdapter[Key] = TypeAdapter(Key)


@dataclass(frozen=True)
class Published:
    release: ServingRelease
    digest: str
    identity: ObjectIdentity
    commit: str | None
    plan: MaterializationPlan
    validation: str
    lineage: ReleaseLineageV1 | None = None
    archive: bytes | None = None


def _git(directory: str, binding: ResolvedCredential, ref: str, path: str) -> GitSnapshot:
    location = GitLocation(type="git", repository=binding.scope["repository"], ref=ref, path=path)
    return GitSnapshot(Path(directory), binding, location)


def _git_root(binding: ResolvedCredential) -> str:
    # Match the link format emitted by the publisher, including clone URLs ending in .git/.
    return str(binding.scope["repository"]).rstrip("/").removesuffix(".git")


def browse(binding: ResolvedCredential) -> list[str]:
    if binding.provider == "git":
        root = _git_root(binding)
        with TemporaryDirectory() as directory:
            git = _git(directory, binding, "HEAD", "release.json")
            return [f"{root}/blob/{git.commit}/{path}" for path in git.releases()
                    if not {".", ".."}.intersection(path.split("/"))]
    bucket = binding.scope["bucket"]
    prefix = binding.scope["prefix"]
    links = []
    with closing(open_client(binding)) as client:
        pages = client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix + "/" if prefix else "")
        for page in pages:
            for obj in page.get("Contents", []):
                key = obj["Key"]
                if RELEASE.fullmatch(key.split("/")[-1]):
                    try:
                        KEY.validate_python(key)
                    except ValueError:
                        continue
                    links.append(f"s3://{bucket}/{key}")
    return links


def _bundle(obj: MetadataObject, read: Callable[[str], MetadataObject], commit: str | None,
            expected: str | None) -> Published:
    if expected and expected != obj.identity.content_hash:
        raise MetadataIntegrityError("Release content changed since preview. Read the metadata again.")
    loaded = load_metadata(obj.data)
    release = loaded.document
    if not isinstance(release, ServingRelease):
        raise BadRequestError("Select a published ServingRelease")
    path = PurePosixPath(obj.identity.path)
    if path.name != f"release-{release.metadata.name}.{release.metadata.release}.json":
        raise MetadataIntegrityError("Published filename differs from model identity")
    identity = parse_json_document(read(str(path.with_name("identity-" + path.name))).data)
    if not isinstance(identity, dict) or identity.get("release_digest") != loaded.digest:
        raise MetadataIntegrityError("Publication identity differs from release")

    def artifact(name: object) -> bytes:
        if not isinstance(name, str) or not re.fullmatch(r"artifact-[a-f0-9]{64}\.json", name):
            raise MetadataIntegrityError("Missing publication artifact")
        item = read(str(path.with_name(name)))
        if item.identity.content_hash[7:] != name[9:-5]:
            raise MetadataIntegrityError("Publication artifact hash changed")
        return item.data

    lineage = release.embedded_lineage
    if lineage is None:
        lineage = checked_lineage(release, artifact(release.spec.lineage_manifest.uri))
    plan = MaterializationPlan.model_validate(parse_json_document(artifact(identity.get("published_plan"))))
    repository = release.spec.repository
    if (plan.materializer_image != repository.materializer_image
            or inventory_digest(plan.source_inventory) != repository.inventory_digest
            or inventory_digest(plan.prepared_inventory) != repository.prepared_inventory_digest):
        raise MetadataIntegrityError("Published inventory differs from release")
    security = release.spec.security
    if security and digest(parse_json_document(artifact(security.uri))) != security.digest:
        raise MetadataIntegrityError("Security evidence differs from release")
    archive = None
    status = "not_tested"
    if not isinstance(release.spec.validation, NotTested):
        archive = artifact(identity.get("validation_archive"))
        evidence = EvidenceArchive.model_validate(parse_json_document(archive))
        # Publication stores the envelope separately as well as in the archive.
        envelope = parse_json_document(artifact(release.spec.validation.uri))
        if digest(envelope) != release.spec.validation.digest:
            raise MetadataIntegrityError("Validation evidence differs from release")
        check_release_binding(release, evidence.manifest, evidence.envelope)
        check_report(evidence.manifest, evidence.report)
        if evidence.envelope.report.digest != document_digest(evidence.report) or evidence.report.status != "passed":
            raise MetadataIntegrityError("Invalid validation report")
        status = evidence.report.status
    return Published(release, loaded.digest, obj.identity, commit, plan, status, lineage, archive)


def read_published(binding: ResolvedCredential, link: str, expected: str | None) -> Published:
    if any(ord(c) < 33 or ord(c) > 126 for c in link):
        raise BadRequestError("Invalid release link")
    if binding.provider == "git":
        root = _git_root(binding)
        match = re.fullmatch(re.escape(root) + r"/(?:-/)?blob/([0-9a-f]{40}|[0-9a-f]{64})/(.+)", link)
        if not match:
            raise ForbiddenError("Use a published commit link for the selected Git repository")
        commit, path = match.groups()
        with TemporaryDirectory() as directory:
            git = _git(directory, binding, commit, KEY.validate_python(path))
            if git.commit != commit:
                raise MetadataIntegrityError("Selected Git commit changed")
            return _bundle(git.read(path), git.read, commit, expected)
    uri = urlsplit(link)
    if uri.scheme != "s3" or uri.netloc != binding.scope["bucket"] or uri.fragment:
        raise ForbiddenError("Use a published S3 link for the selected bucket")
    version = parse_qs(uri.query).get("versionId", [None])[0]
    if uri.query and (not version or uri.query != "versionId=" + quote(version, safe="")):
        raise BadRequestError("Only a published S3 versionId is accepted")
    key = KEY.validate_python(uri.path.removeprefix("/"))
    with closing(open_client(binding)) as client:
        obj = read_object(client, binding, key, version)
        return _bundle(obj, lambda path: read_object(client, binding, path), None, expected)
