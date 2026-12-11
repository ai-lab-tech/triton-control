"""Runner-side probes. No probe writes a release, model version, or live branch."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TypedDict
from urllib.parse import quote, urlsplit
from uuid import uuid4

import boto3
import httpx
from botocore.config import Config
from typing_extensions import NotRequired

from app.schemas.publish_destinations import PublishCredentials, StorageFolder, WriterConnection
from app.services.publication.models import require_versioning


class ProbeRejected(ValueError):
    """A fixed diagnostic suitable for presentation without provider response bodies."""


@contextmanager
def trust_bundle(pem: str) -> Iterator[bool | str]:
    if not pem:
        yield True
        return
    with NamedTemporaryFile(suffix=".pem") as bundle:
        bundle.write(pem.encode())
        bundle.flush()
        yield bundle.name


def identity_endpoint() -> str | None:
    if os.getenv("PUBLISH_ROLE_ARN") and os.getenv("PUBLISH_WEB_IDENTITY_TOKEN_FILE"):
        return os.getenv("PUBLISH_IDENTITY_S3_ENDPOINT") or None
    return None


class S3Keys(TypedDict):
    aws_access_key_id: str
    aws_secret_access_key: str
    aws_session_token: NotRequired[str]


def s3_credentials(connection: WriterConnection, keys: PublishCredentials) -> S3Keys:
    if not connection.workload_identity:
        return {
            "aws_access_key_id": keys.access_key.get_secret_value(),
            "aws_secret_access_key": keys.secret.get_secret_value(),
        }
    if connection.endpoint != identity_endpoint():
        raise ValueError("No publication workload identity configured for this endpoint")
    # Use the explicitly provisioned publication identity, never the default credential chain.
    from botocore import UNSIGNED

    sts = boto3.client("sts", region_name=connection.region, config=Config(signature_version=UNSIGNED))
    token = Path(os.environ["PUBLISH_WEB_IDENTITY_TOKEN_FILE"]).read_text().strip()
    temporary = sts.assume_role_with_web_identity(
        RoleArn=os.environ["PUBLISH_ROLE_ARN"],
        RoleSessionName="triton-publication",
        WebIdentityToken=token,
    )["Credentials"]
    return {
        "aws_access_key_id": temporary["AccessKeyId"],
        "aws_secret_access_key": temporary["SecretAccessKey"],
        "aws_session_token": temporary["SessionToken"],
    }


def check_s3(
    connection: WriterConnection, keys: PublishCredentials, folder: StorageFolder, prefix: str,
    *, verify_update: bool = False, require_versions: bool = True,
) -> None:
    with trust_bundle(connection.ca_pem) as verify:
        client = boto3.client(
            "s3",
            endpoint_url=connection.endpoint,
            region_name=connection.region,
            verify=verify,
            config=Config(
                s3={"addressing_style": connection.addressing},
                connect_timeout=5,
                read_timeout=15,
                retries={"total_max_attempts": 2},
            ),
            **s3_credentials(connection, keys),
        )
        try:
            if require_versions:
                require_versioning(client, folder.bucket)
        except ValueError:
            raise ProbeRejected(
                f"This destination requires bucket versioning. Enable it for '{folder.bucket}' in storage settings "
                "or turn off “Require bucket versioning” for this destination."
            ) from None
        key = "/".join(filter(None, (folder.prefix, prefix, ".connection-test-" + uuid4().hex)))
        location = {"Bucket": folder.bucket, "Key": key}
        body = uuid4().bytes
        client.list_objects_v2(Bucket=folder.bucket, Prefix=key, MaxKeys=1)
        result = client.put_object(**location, Body=body, IfNoneMatch="*")
        version = result.get("VersionId")
        if require_versions and (not version or version == "null"):
            raise ValueError("Probe did not receive an immutable version")
        versions = [version]
        try:
            if verify_update:
                latest = client.get_object(**location)
                with latest["Body"] as stream:
                    if stream.read(len(body) + 1) != body:
                        raise ValueError("Current object verification failed")
                body = uuid4().bytes
                updated = client.put_object(**location, Body=body, IfMatch=latest["ETag"]).get("VersionId")
                if require_versions and (not updated or updated in {"null", version}):
                    raise ValueError("Conditional update did not create an immutable version")
                if updated not in versions:
                    versions.append(updated)
                version = updated
            with client.get_object(**location, **({"VersionId": version} if version else {}))["Body"] as stream:
                if stream.read(len(body) + 1) != body:
                    raise ValueError("Version verification failed")
        finally:
            cleanup_failed = False
            for created in reversed(versions):
                try:
                    client.delete_object(**location, **({"VersionId": created} if created else {}))
                except Exception:
                    cleanup_failed = True
            if cleanup_failed:
                raise ProbeRejected("Grant version cleanup for disposable connection-test objects.") from None


@contextmanager
def git_api(connection: WriterConnection, keys: PublishCredentials) -> Iterator[tuple[httpx.Client, str]]:
    """Bind the token to its configured HTTPS host; redirects never receive credentials."""
    import ssl

    url = urlsplit(connection.endpoint)
    repo = url.path.strip("/").removesuffix(".git")
    origin = f"https://{url.netloc}"
    github = connection.kind == "github"
    api = (
        (
            "https://api.github.com"
            if url.hostname == "github.com" and url.netloc == "github.com"
            else origin + "/api/v3"
        )
        if github
        else origin + "/api/v4"
    )
    project = "/repos/" + repo if github else "/projects/" + quote(repo, safe="")
    context = ssl.create_default_context(cadata=connection.ca_pem or None)
    headers = {"Authorization": "Bearer " + keys.secret.get_secret_value()}
    with httpx.Client(base_url=api, headers=headers, verify=context, timeout=15, follow_redirects=False) as http:
        yield http, project


def branch_choices(connection: WriterConnection, keys: PublishCredentials) -> list[str]:
    with git_api(connection, keys) as (http, project):
        github = connection.kind == "github"
        info = http.get(project).raise_for_status().json()
        if info["archived"] or (github and not info.get("permissions", {}).get("push")):
            return []
        names = []
        path = project + ("/branches" if github else "/repository/branches")
        for page in range(1, 11):
            rows = http.get(path, params={"per_page": 100, "page": page}).raise_for_status().json()
            for row in rows:
                # Detailed rules for a manually entered protected GitHub branch are checked on save.
                writable = not row["protected"] if github else row["can_push"]
                if writable:
                    names.append(row["name"])
            if len(rows) < 100:
                break
        default = info["default_branch"]
        return sorted(names, key=lambda name: (name != default, name))


def github_message(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        return ""
    return str(data.get("message", "")).lower() if isinstance(data, dict) else ""


def github_branch_writable(http: httpx.Client, project: str, branch: str, protected: bool) -> bool:
    """Check rules affecting a normal fast-forward update of an existing ref."""
    encoded = quote(branch, safe="")
    path = f"{project}/rules/branches/{encoded}"
    page = 1
    while True:
        response = http.get(path, params={"per_page": 100, "page": page})
        if response.status_code in {403, 404}:
            # GitHub Free explicitly reports unavailable private-repository rulesets.
            reason = github_message(response)
            if response.status_code == 403 and not protected and "upgrade" in reason and "public" in reason:
                return True
            raise ProbeRejected("Could not verify branch rules. Check repository permissions or choose another branch.")
        rules = response.raise_for_status().json()
        if any(
            rule["type"] not in {"non_fast_forward", "creation", "deletion", "required_linear_history"}
            for rule in rules
        ):
            return False
        if "next" not in response.links:
            break
        page += 1
    if not protected:
        return True
    # Rulesets and classic protection can apply concurrently.
    classic = http.get(f"{project}/branches/{encoded}/protection")
    return classic.status_code == 404 and github_message(classic) == "branch not protected"


def check_git(connection: WriterConnection, keys: PublishCredentials, branch: str | None) -> str:
    """Verify branch permissions plus token write scope on a disposable ref."""
    github = connection.kind == "github"
    probe = "triton-connection-test-" + uuid4().hex
    with git_api(connection, keys) as (http, project):
        info = http.get(project).raise_for_status().json()
        selected = branch or info["default_branch"]
        encoded = quote(selected, safe="")
        if github:
            current = http.get(project + "/branches/" + encoded).raise_for_status().json()
            if not info.get("permissions", {}).get("push") or info["archived"]:
                raise ProbeRejected("The selected branch is archived, protected or denies direct writes.")
            if not github_branch_writable(http, project, selected, current["protected"]):
                raise ProbeRejected("The branch is protected or restricts direct writes. Choose a permitted branch.")
            refs = project + "/git/refs"
            http.post(refs, json={"ref": "refs/heads/" + probe, "sha": current["commit"]["sha"]}).raise_for_status()
            cleanup = refs + "/heads/" + probe
        else:
            branches = project + "/repository/branches"
            current = http.get(branches + "/" + encoded).raise_for_status().json()
            if not current["can_push"] or info["archived"]:
                raise ProbeRejected("The selected branch is archived, protected or denies direct writes.")
            http.post(branches, json={"branch": probe, "ref": current["commit"]["id"]}).raise_for_status()
            cleanup = branches + "/" + probe
        try:
            http.delete(cleanup).raise_for_status()
        except httpx.HTTPError:
            raise ProbeRejected(f"Could not remove {probe}. Grant branch deletion and remove this test ref.") from None
    return str(selected)
