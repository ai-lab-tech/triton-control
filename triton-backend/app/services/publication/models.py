"""Transfer immutable model versions and verify target bytes before publishing metadata."""

import base64
import hashlib
import time
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import urlsplit

from botocore.exceptions import ClientError

from app.core.canonical import inventory_digest
from app.exceptions import ConflictError
from app.schemas.lineage import FileEntry, InventoryV1
from app.schemas.materialization import MaterializationPlan, ObjectVersion
from app.services.candidates.artifacts import CaptureLimits
from app.services.materialization.budgets import check_plan
from app.services.materialization.filesystem import inventory
from app.services.materialization.normalization import normalize
from app.services.materialization.s3 import VersionedS3
from app.services.publication.errors import PublicationError
from app.services.publication.storage import missing

SINGLE_PUT_LIMIT = 5 * 1024**3
MULTIPART_BYTES = 64 * 1024**2


def require_versioning(client: Any, bucket: str) -> None:
    if client.get_bucket_versioning(Bucket=bucket).get("Status") != "Enabled":
        raise PublicationError(f"Versioning required for {bucket}")


def _check_deadline(deadline: float) -> None:
    if time.monotonic() >= deadline:
        raise TimeoutError("Model publication timed out")


def _upload_parts(client: Any, location: dict[str, str], chunks: Iterator[bytes], size: int,
                  deadline: float) -> str | None:
    _check_deadline(deadline)
    if size <= MULTIPART_BYTES:
        data = b"".join(chunks)
        _check_deadline(deadline)
        checksum = base64.b64encode(hashlib.sha256(data).digest()).decode("ascii")
        result = client.put_object(**location, Body=data, IfNoneMatch="*", ChecksumSHA256=checksum)
    else:
        upload = client.create_multipart_upload(**location)["UploadId"]
        try:
            parts: list[dict[str, Any]] = []
            for chunk in chunks:
                _check_deadline(deadline)
                number = len(parts) + 1
                part = client.upload_part(**location, UploadId=upload, PartNumber=number, Body=chunk)
                parts.append({"ETag": part["ETag"], "PartNumber": number})
            _check_deadline(deadline)
            result = client.complete_multipart_upload(
                **location, UploadId=upload, MultipartUpload={"Parts": parts}, IfNoneMatch="*"
            )
        except BaseException:
            client.abort_multipart_upload(**location, UploadId=upload)
            raise
    version = result.get("VersionId")
    if version is not None and not isinstance(version, str):
        raise PublicationError("Invalid S3 version ID in upload response")
    return version


def _chunks(stream: Any, size: int) -> Iterator[bytes]:
    part_size = max(MULTIPART_BYTES, (size + 9999) // 10000)
    while chunk := stream.read(part_size):
        yield chunk


def _upload(client: Any, location: dict[str, str], path: Path, deadline: float) -> str | None:
    size = path.stat().st_size
    with path.open("rb") as stream:
        return _upload_parts(client, location, _chunks(stream, size), size, deadline)


def _verified_chunks(body: Any, entry: FileEntry) -> Iterator[bytes]:
    checksum = hashlib.sha256()
    size = 0
    for chunk in _chunks(body, entry.size):
        size += len(chunk)
        if size > entry.size:
            raise PublicationError("Source object exceeds tested size")
        checksum.update(chunk)
        yield chunk
    if size != entry.size or "sha256:" + checksum.hexdigest() != entry.digest:
        raise PublicationError("Source object differs from tested inventory")


def _transfer(reader: VersionedS3, source_version: str | None, client: Any, location: dict[str, str],
              entry: FileEntry, deadline: float) -> str | None:
    response = reader.client.get_object(
        Bucket=reader.bucket, Key=reader.prefix + entry.path,
        **({"VersionId": source_version} if source_version else {}),
    )
    with response["Body"] as body:
        if response["ContentLength"] != entry.size or (
            source_version and response.get("VersionId") != source_version
        ):
            raise PublicationError("Source object differs from tested version")
        return _upload_parts(client, location, _verified_chunks(body, entry), entry.size, deadline)


def model_prefix(prefix: str, plan: MaterializationPlan) -> str:
    return "/".join(filter(None, (prefix, "models", inventory_digest(plan.source_inventory)[7:])))


def check_object_metadata(client: Any, location: dict[str, str], head: dict[str, Any], entry: FileEntry,
                          version: str | None, deadline: float) -> None:
    _check_deadline(deadline)
    if head.get("ContentLength") != entry.size:
        raise ConflictError(f"Stored file size differs: {entry.path}")
    checksum = head.get("ChecksumSHA256")
    # Older stores may omit ChecksumType and return a composite digest with a part-count suffix.
    if checksum and head.get("ChecksumType") != "COMPOSITE" and "-" not in checksum:
        expected = base64.b64encode(bytes.fromhex(entry.digest[7:])).decode("ascii")
        if checksum != expected:
            raise ConflictError(f"Stored file checksum differs: {entry.path}")
        return
    try:
        verify_object(client, location, entry, version, deadline)
    except PublicationError as exc:
        raise ConflictError(f"Stored file differs from its inventory: {entry.path}") from exc


def _presign_upload(client: Any, location: dict[str, str], entry: FileEntry, cleanup: ExitStack) -> dict[str, Any]:
    item: dict[str, Any] = {"path": entry.path, "size": entry.size, "digest": entry.digest}
    if entry.size <= SINGLE_PUT_LIMIT:
        checksum = base64.b64encode(bytes.fromhex(entry.digest[7:])).decode("ascii")
        item["url"] = client.generate_presigned_url("put_object", Params={
            **location, "ContentLength": entry.size, "ChecksumSHA256": checksum, "IfNoneMatch": "*",
        }, ExpiresIn=3600)
        return item

    upload_id = client.create_multipart_upload(**location)["UploadId"]
    params = {**location, "UploadId": upload_id}
    cleanup.callback(client.abort_multipart_upload, **params)
    part_size = max(MULTIPART_BYTES, (entry.size + 9999) // 10000)
    item["multipart"] = {
        "part_size": part_size,
        "part_urls": [
            client.generate_presigned_url("upload_part", Params={
                **params, "PartNumber": number, "ContentLength": min(part_size, entry.size - start),
            }, ExpiresIn=3600)
            for number, start in enumerate(range(0, entry.size, part_size), start=1)
        ],
        "complete_url": client.generate_presigned_url(
            "complete_multipart_upload", Params={**params, "IfNoneMatch": "*"}, ExpiresIn=3600),
        "abort_url": client.generate_presigned_url("abort_multipart_upload", Params=params, ExpiresIn=3600),
    }
    return item


def destination_files(client: Any, bucket: str, folder: str, inventory: InventoryV1, deadline: float,
                      *, prepare: bool, require_versions: bool) -> tuple[list[dict[str, Any]], list[ObjectVersion]]:
    pending = []
    objects = []
    for entry in inventory.files:
        _check_deadline(deadline)
        location = {"Bucket": bucket, "Key": folder + "/" + entry.path}
        try:
            head = client.head_object(**location, ChecksumMode="ENABLED")
        except ClientError as error:
            if not missing(error):
                raise
            if not prepare:
                raise ConflictError(f"Missing production file: {entry.path}") from None
            pending.append((location, entry))
            continue
        version = head.get("VersionId")
        if version == "null":
            version = None
        if require_versions and not version:
            raise ConflictError(f"Production file is missing its version: {entry.path}")
        check_object_metadata(client, location, head, entry, version, deadline)
        objects.append(ObjectVersion(path=entry.path, version_id=version))
    with ExitStack() as cleanup:
        uploads = [_presign_upload(client, location, entry, cleanup) for location, entry in pending]
        cleanup.pop_all()
    return uploads, objects


def published_objects(client: Any, bucket: str, prefix: str, plan: MaterializationPlan,
                      limits: CaptureLimits, require_versions: bool) -> tuple[str, MaterializationPlan]:
    """Resolve already uploaded objects, verifying bytes when storage lacks a full checksum."""
    check_plan(plan, limits)
    if require_versions:
        require_versioning(client, bucket)
    folder = model_prefix(prefix, plan)
    started = time.monotonic()
    _, versions = destination_files(client, bucket, folder, plan.source_inventory,
                                    started + limits.deadline_seconds, prepare=False, require_versions=require_versions)
    if VersionedS3(client, bucket, folder).paths(limits, started) != {v.path for v in versions}:
        raise ConflictError("Publish destination contains unexpected model files.")
    return f"s3://{bucket}/{folder}/", plan.model_copy(update={"objects": tuple(versions)})


def verify_object(
    client: Any, location: dict[str, str], entry: FileEntry, version: str | None, deadline: float,
    *, read_current: bool = False,
) -> None:
    _check_deadline(deadline)
    copied = client.get_object(**location, **({"VersionId": version} if version and not read_current else {}))
    with copied["Body"] as body:
        if copied["ContentLength"] != entry.size or (version and copied.get("VersionId") != version):
            raise PublicationError("Copied object size or version differs")
        checksum = hashlib.sha256()
        while chunk := body.read(1024**2):
            _check_deadline(deadline)
            checksum.update(chunk)
        if "sha256:" + checksum.hexdigest() != entry.digest:
            raise PublicationError("Copied object differs from inventory")


def promote_models(
    client: Any, origin: str, bucket: str, prefix: str, plan: MaterializationPlan, limits: CaptureLimits,
    *, source_client: Any = None, require_versions: bool = True,
) -> tuple[str, MaterializationPlan]:
    started = time.monotonic()
    deadline = started + limits.deadline_seconds
    source = urlsplit(origin)
    if source.scheme != "s3":
        raise PublicationError("A versioned S3 model repository is required")
    check_plan(plan, limits)
    if require_versions:
        require_versioning(client, bucket)
    destination = model_prefix(prefix, plan)
    if (source_client is client and source.netloc == bucket and source.path.strip("/") == destination
            and plan.normalization.version == "identity/v1" and plan.source_inventory == plan.prepared_inventory):
        versions_by_path = {o.path: o.version_id for o in plan.objects}
        for entry in plan.source_inventory.files:
            version = versions_by_path[entry.path]
            if require_versions and not version:
                raise PublicationError("Published file has no immutable version")
            verify_object(client, {"Bucket": bucket, "Key": destination + "/" + entry.path}, entry, version,
                          deadline, read_current=True)
        if VersionedS3(client, bucket, destination).paths(limits, started) != set(versions_by_path):
            raise PublicationError("Target model prefix contains unexpected objects")
        return f"s3://{bucket}/{destination}/", plan
    versions = []
    reader = VersionedS3(
        source_client if source_client is not None else client, source.netloc, source.path.strip("/"),
        selected_objects=True,
    )
    source_versions = {obj.path: obj.version_id for obj in plan.objects}
    with ExitStack() as stack:
        root = None
        if plan.normalization.version != "identity/v1":
            staging = Path(stack.enter_context(TemporaryDirectory()))
            root = staging / "source"
            root.mkdir()
            reader.download(plan, root, limits)
            prepared = staging / "prepared"
            normalize(root, prepared, plan.source_inventory, plan.normalization)
            if inventory_digest(inventory(prepared, limits)) != inventory_digest(plan.prepared_inventory):
                raise PublicationError("Prepared bytes differ from tested inventory")
        elif inventory_digest(plan.source_inventory) != inventory_digest(plan.prepared_inventory):
            raise PublicationError("Prepared bytes differ from tested inventory")
        for entry in sorted(plan.source_inventory.files, key=lambda item: item.path):
            _check_deadline(deadline)
            location = dict(Bucket=bucket, Key=destination + "/" + entry.path)
            try:
                version = client.head_object(**location).get("VersionId")
            except ClientError as error:
                if not missing(error):
                    raise
                if root is not None:
                    version = _upload(client, location, root / entry.path, deadline)
                else:
                    source_version = source_versions[entry.path]
                    version = _transfer(reader, source_version, client, location, entry, deadline)
            if version in (None, "null"):
                if require_versions:
                    raise PublicationError("Published file has no immutable version")
                version = None
            reference = ObjectVersion(path=entry.path, version_id=version)
            verify_object(client, location, entry, version, deadline,
                          read_current=plan.normalization.version == "identity/v1")
            versions.append(reference)
        if VersionedS3(client, bucket, destination).paths(limits, started) != {v.path for v in versions}:
            raise PublicationError("Target model prefix contains unexpected objects")
        _check_deadline(deadline)
    return f"s3://{bucket}/{destination}/", plan.model_copy(update={"objects": tuple(versions)})
