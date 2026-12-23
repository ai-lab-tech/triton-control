"""Check direct S3 repository identities inside each pod without saving model files."""

import base64
import hashlib
import json
import os
import time
from contextlib import closing
from typing import Any

import boto3
from botocore.config import Config


def identity(rows: list[tuple[str, int, str]]) -> str:
    return hashlib.sha256(json.dumps(sorted(rows), separators=(",", ":")).encode()).hexdigest()


def checksum(client: Any, location: dict[str, str], head: dict[str, Any], deadline: float) -> str:
    sha = head.get("ChecksumSHA256")
    if sha and "-" not in sha and head.get("ChecksumType") != "COMPOSITE":
        return "sha256:" + base64.b64decode(sha, validate=True).hex()
    result = hashlib.sha256()
    with closing(client.get_object(**location, IfMatch=head["ETag"])["Body"]) as stream:
        while chunk := stream.read(1024**2):
            if time.monotonic() >= deadline:
                raise TimeoutError("S3 verification timed out")
            result.update(chunk)
    return "sha256:" + result.hexdigest()


def verify(client: Any, repo: dict[str, Any], deadline: float) -> None:
    prefix = repo["prefix"] + "/"
    rows = []
    count = 0
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=repo["bucket"], Prefix=prefix):
        for obj in page.get("Contents", []):
            path = obj["Key"][len(prefix):]
            if path in repo["files"] or path.split("/", 1)[0] in repo["directories"]:
                continue
            count += 1
            if count > repo["count"] or not obj["Key"].startswith(prefix):
                raise ValueError("Unexpected S3 object")
            if time.monotonic() >= deadline:
                raise TimeoutError("S3 verification timed out")
            location = {"Bucket": repo["bucket"], "Key": obj["Key"]}
            head = client.head_object(**location, ChecksumMode="ENABLED")
            # A version ID identifies bytes already checked at admission. For
            # unversioned publications compare the current full SHA-256 instead.
            value = head.get("VersionId") if repo["versioned"] else checksum(client, location, head, deadline)
            if not value:
                raise ValueError("Missing S3 version")
            rows.append((path, head["ContentLength"], value))
            if repo["versioned"] and repo["verify_bytes"]:
                rows.append((path, head["ContentLength"], checksum(client, location, head, deadline)))
    if time.monotonic() >= deadline or identity(rows) != repo["identity"]:
        raise ValueError("The S3 model folder changed or verification timed out")


if __name__ == "__main__":
    storage = boto3.client("s3", endpoint_url=os.environ.get("S3_ENDPOINT"),
                           config=Config(connect_timeout=5, read_timeout=30, retries={"max_attempts": 2},
                                         s3={"addressing_style": "path"}))
    end = time.monotonic() + 3600
    for repository in json.loads(os.environ["REPOSITORIES"]):
        verify(storage, repository, end)
