"""Publish from an operator-owned bundle to a versioned bucket or a Git branch."""

import argparse
import os
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import boto3
import httpx
from botocore.config import Config
from pydantic import TypeAdapter

from app.schemas.lineage import Digest
from app.schemas.publish_destinations import PublicationPlan, PublishCredentials, WriterConnection
from app.schemas.serving_metadata import Path as MetadataPath
from app.services.materialization.budgets import configured_limits
from app.services.materialization.cli import read_document
from app.services.publication.connections import s3_credentials, trust_bundle
from app.services.publication.models import require_versioning
from app.services.publication.service import publish
from app.services.publication.storage import GitStore, S3Store, run_git


def load_task_plan(task_id: UUID) -> PublicationPlan:
    url = os.environ["TRITON_CONTROL_URL"].rstrip("/")
    if urlsplit(url).scheme != "https":
        raise ValueError("Set TRITON_CONTROL_URL to the HTTPS address of Control")
    response = httpx.get(
        f"{url}/api/publish-destinations/tasks/{task_id}/publication-plan",
        headers={"Authorization": f"Bearer {os.environ['TRITON_CONTROL_TOKEN']}"},
        timeout=15,
        follow_redirects=False,
    )
    response.raise_for_status()
    return PublicationPlan.model_validate_json(response.content)


def writer_client(writer: WriterConnection, profile: str | None, resources: ExitStack) -> Any:
    session = boto3.Session(profile_name=profile) if profile else boto3.Session()
    keys: dict[str, Any] = dict(s3_credentials(writer, PublishCredentials())) if writer.workload_identity else {}
    return session.client(
        "s3",
        endpoint_url=writer.endpoint,
        region_name=writer.region,
        verify=resources.enter_context(trust_bundle(writer.ca_pem)),
        config=Config(s3={"addressing_style": writer.addressing}),
        **keys,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--model-bucket")
    parser.add_argument("--model-prefix")
    parser.add_argument("--limits", required=True)
    parser.add_argument("--previous-target", help="Digest of the target being replaced (default: create only)")
    commands = parser.add_subparsers(dest="provider", required=True)
    git = commands.add_parser("git")
    git.add_argument("repository")
    git.add_argument("branch")
    s3 = commands.add_parser("s3")
    s3.add_argument("bucket")
    s3.add_argument("prefix")
    s3.add_argument("--metadata-profile")
    s3.add_argument("--metadata-endpoint")
    task = commands.add_parser("task")
    task.add_argument("task_id", type=UUID)
    task.add_argument("--model-profile")
    task.add_argument("--metadata-profile")
    args = parser.parse_args()
    limits = configured_limits(read_document(args.limits))
    if args.previous_target:
        TypeAdapter(Digest).validate_python(args.previous_target)
    with ExitStack() as resources:
        require_versions = True
        target_name = None
        git_trust: tuple[str, ...] = ()
        if args.provider == "task":
            if args.model_bucket is not None or args.model_prefix is not None:
                parser.error("Task publication uses the selected model bucket and prefix")
            plan = load_task_plan(args.task_id)
            destination = plan.destination
            require_versions = destination.require_s3_versioning
            target_name = destination.publication_target
            bucket, prefix = destination.models.bucket, destination.models.prefix
            client = writer_client(plan.model_writer, args.model_profile, resources)
            if destination.metadata:
                metadata_client = writer_client(plan.metadata_writer, args.metadata_profile, resources)
                metadata_bucket, metadata_prefix = destination.metadata.bucket, destination.metadata.prefix
                branch = None
            else:
                repository, branch = plan.metadata_writer.endpoint, destination.branch
                if not branch:
                    parser.error("The task destination has no verified publication branch")
                if plan.metadata_writer.ca_pem:
                    ca_path = Path(resources.enter_context(TemporaryDirectory())) / "git-ca.pem"
                    ca_path.write_text(plan.metadata_writer.ca_pem, encoding="utf-8")
                    git_trust = ("-c", f"http.sslCAInfo={ca_path}")
        else:
            if args.model_bucket is None or args.model_prefix is None:
                parser.error("--model-bucket and --model-prefix are required for manual publication")
            bucket = args.model_bucket
            prefix = TypeAdapter(MetadataPath).validate_python(args.model_prefix)
            client = boto3.client("s3")
            if args.provider == "s3":
                metadata_bucket = args.bucket
                metadata_prefix = TypeAdapter(MetadataPath).validate_python(args.prefix)
                metadata_client = client
                if args.metadata_profile or args.metadata_endpoint:
                    metadata_client = boto3.Session(profile_name=args.metadata_profile).client(
                        "s3", endpoint_url=args.metadata_endpoint,
                    )
                branch = None
            else:
                repository, branch = args.repository, args.branch

        if branch is None:
            if require_versions:
                require_versioning(metadata_client, metadata_bucket)
            store = S3Store(metadata_client, metadata_bucket, metadata_prefix, require_versions=require_versions)
            result = publish(
                args.bundle, store, client, bucket, prefix, limits, args.previous_target,
                target_name=target_name, require_versions=require_versions,
            )
        else:
            run_git("check-ref-format", "--branch", branch)
            temporary = resources.enter_context(TemporaryDirectory())
            root = Path(temporary)
            run_git(*git_trust, "clone", "--single-branch", "--branch", branch, "--", repository, temporary)
            result = publish(
                args.bundle, GitStore(root), client, bucket, prefix, limits, args.previous_target,
                target_name=target_name, require_versions=require_versions,
            )
            run_git(*git_trust, "push", "origin", f"HEAD:refs/heads/{branch}", cwd=root)
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
