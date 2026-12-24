"""Check direct S3 repository identities inside each pod and prepare local paths for backends that require them."""

import base64
import hashlib
import io
import json
import os
import re
import shutil
import time
from contextlib import closing
from pathlib import Path
from typing import Any, BinaryIO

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


Object = tuple[dict[str, str], int, str]


def verify(client: Any, repo: dict[str, Any], deadline: float) -> dict[str, Object]:
    objects: dict[str, Object] = {}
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
            if path in objects or any(part in ("", ".", "..") for part in path.split("/")):
                raise ValueError("Invalid repository path")
            if repo["versioned"]:
                location["VersionId"] = value
            else:
                location["IfMatch"] = head["ETag"]
            objects[path] = location, head["ContentLength"], value
            rows.append((path, head["ContentLength"], value))
            if repo["versioned"] and repo["verify_bytes"]:
                rows.append((path, head["ContentLength"], checksum(client, location, head, deadline)))
    if time.monotonic() >= deadline or identity(rows) != repo["identity"]:
        raise ValueError("The S3 model folder changed or verification timed out")
    return objects


def client(**auth: Any) -> Any:
    return boto3.client("s3", endpoint_url=os.environ.get("S3_ENDPOINT"),
                        config=Config(connect_timeout=5, read_timeout=30, retries={"max_attempts": 2},
                                      s3={"addressing_style": "path"}),
                        verify=os.environ.get("AWS_CA_BUNDLE") or True, **auth)


def download(storage: Any, obj: Object, dest: BinaryIO, deadline: float) -> None:
    location, size, value = obj
    digest = hashlib.sha256()
    with closing(storage.get_object(**location)["Body"]) as stream:
        while chunk := stream.read(1024**2):
            size -= len(chunk)
            if time.monotonic() >= deadline or size < 0:
                raise ValueError("Download exceeded repository limits")
            digest.update(chunk)
            dest.write(chunk)
    if size or ("IfMatch" in location and "sha256:" + digest.hexdigest() != value):
        raise ValueError("Model file changed during download")


LOCAL = re.compile(r'backend\s*:\s*["\x27](?:tensorrt_?llm|trtllm|vllm)["\x27]')
PARAM = re.compile(r'(key\s*:\s*"(?:engine_dir|gpt_model_path|encoder_model_path|encoder_engine_dir|tokenizer_dir)"'
                   r'\s*value\s*:?\s*\{\s*string_value\s*:\s*")([^"]+)"')


def local_path(parent: Path, value: str, root: Path) -> str:
    if not value or value.startswith("/") or ":" in value:
        return value
    path = (parent / value).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("Path outside model repository")
    return str(path)


def prepare(storage: Any, repositories: list[dict[str, Any]], root: Path) -> None:
    # Only the verifier can write to this pod-local volume. Clear incomplete retries.
    for entry in root.iterdir():
        if entry.is_dir():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    deadline = time.monotonic() + 3600
    objects: dict[str, Object] = {}
    folders: set[str] = set()
    for repo in repositories:
        files = verify(storage, repo, deadline)
        names = {path.split("/")[0] for path in files if "/" in path}
        if folders & names:
            raise ValueError("Duplicate model folder")
        folders.update(names)
        objects.update({path: obj for path, obj in files.items() if "/" in path})

    # Inspect only configs. Keep ordinary models on Triton's direct S3 path.
    local = False
    configs: dict[str, str] = {}
    config_bytes = 0
    vllm: set[str] = set()
    for path, obj in objects.items():
        if path.count("/") != 1 or not path.endswith("/config.pbtxt"):
            continue
        config_bytes += obj[1]
        if config_bytes > 16 * 1024**2:
            raise ValueError("Model configuration too large")
        buf = io.BytesIO()
        download(storage, obj, buf, deadline)
        config = buf.getvalue().decode()
        match = LOCAL.search(config)
        if match and "vllm" in match[0]:
            vllm.add(path.split("/")[0])
        if match or PARAM.search(config):
            local = True
        configs[path] = config
    if not local:
        return
    for path, obj in objects.items():
        dest = root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        if path in configs:
            dest.write_text(PARAM.sub(lambda m: m[1] + local_path(dest.parent, m[2], root) + '"', configs[path]))
            continue
        with dest.open("xb") as out:
            download(storage, obj, out, deadline)
    # Resolve relative vLLM paths only once every tokenizer and weight file exists.
    for name in vllm:
        for dest in (root / name).glob("*/model.json"):
            if dest.stat().st_size > 4 * 1024**2:
                raise ValueError("vLLM configuration too large")
            data = json.loads(dest.read_bytes())
            for key in ("model", "tokenizer"):
                if isinstance(data, dict) and isinstance(data.get(key), str):
                    resolved = local_path(dest.parent, data[key], root)
                    if Path(resolved).is_relative_to(root) and Path(resolved).exists():
                        data[key] = resolved
            dest.write_text(json.dumps(data))
