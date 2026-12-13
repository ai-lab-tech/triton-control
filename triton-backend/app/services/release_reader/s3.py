"""Read bounded S3 objects through the source's read-only connection."""

from contextlib import closing
from typing import Any

from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.exceptions import BadGatewayError, ForbiddenError
from app.services.local_bindings import ResolvedCredential
from app.services.release_reader.types import IncompletePublication, MetadataIntegrityError, MetadataObject
from app.services.serving_metadata import MAX_BYTES
from app.services.storage.s3_client import S3Config, build_authorized_s3_client, s3_prefix_contains


def open_client(binding: ResolvedCredential) -> Any:
    scope = binding.scope
    config = S3Config(
        s3_endpoint=scope["endpoint"],
        s3_region=scope["region"],
        s3_address_style="path" if scope["force_path_style"] else "virtual",
        s3_ca_certificate=scope["ca_certificate"] or "",
        s3_access_key=binding.username.get_secret_value(),
    )
    return build_authorized_s3_client(
        config,
        binding.password.get_secret_value(),
        client_config=Config(
            connect_timeout=3,
            read_timeout=10,
            retries={"total_max_attempts": 2},
        ),
    )


def read_object(client: Any, binding: ResolvedCredential, key: str, version_id: str | None = None) -> MetadataObject:
    if not s3_prefix_contains(binding.scope["prefix"], key):
        raise ForbiddenError("Release metadata is outside the configured S3 prefix")
    args = {"Bucket": binding.scope["bucket"], "Key": key}
    if version_id is not None:
        args["VersionId"] = version_id
    try:
        # A single GET returns the bytes and their version together. No HEAD/GET race.
        response = client.get_object(**args)
        # StreamingBody.__enter__ exposes the raw socket and bypasses error translation.
        with closing(response["Body"]) as stream:
            size = response.get("ContentLength")
            if size is not None and not 0 <= size <= MAX_BYTES:
                raise MetadataIntegrityError("S3 metadata exceeds the document size limit")
            data = stream.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise MetadataIntegrityError("S3 metadata exceeds the document size limit")
        actual = response.get("VersionId")
        if (size is not None and len(data) != size) or (version_id is not None and actual != version_id):
            raise MetadataIntegrityError("The selected S3 object size or version does not match")
        return MetadataObject.from_bytes(key, data, actual if actual != "null" else None)
    except ClientError as error:
        code = str(error.response["Error"]["Code"])
        if code in {"NoSuchKey", "NoSuchVersion", "NotFound", "404"}:
            raise IncompletePublication("The selected S3 metadata object or version is missing") from None
        if code in {"403", "401", "AccessDenied", "InvalidAccessKeyId", "SignatureDoesNotMatch", "ExpiredToken"}:
            raise ForbiddenError("Check read access to the configured S3 source") from None
        raise BadGatewayError("Could not read the configured S3 source") from None
    except (BotoCoreError, OSError):
        raise BadGatewayError("Could not read the configured S3 source") from None
