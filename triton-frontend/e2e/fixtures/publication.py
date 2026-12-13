"""Private GitHub and GitLab test doubles and seed data for the disposable publication smoke environment."""

import os
import sys
from pathlib import Path
from uuid import UUID

import boto3
import httpx
import uvicorn
from botocore.config import Config
from fastapi import FastAPI, Request, HTTPException, Response

provider = FastAPI()


@provider.middleware("http")
async def authenticate(request, call_next):
    if (
        request.headers.get("authorization")
        != "Bearer " + os.environ["PUBLISH_TEST_GIT_TOKEN"]
    ):
        return Response(status_code=401)
    return await call_next(request)


refs = {"trunk": "a" * 40}
project = "/api/v4/projects/{project:path}"


# Use a single suffix dispatch because GitLab project IDs may contain encoded slashes.
@provider.api_route(project, methods=["GET", "POST", "DELETE"])
async def repository(project: str, request: Request):
    root = "group/repo"
    if project == root and request.method == "GET":
        return {"archived": False, "default_branch": "trunk"}
    branches = root + "/repository/branches"
    if request.method == "GET" and project == branches:
        return [{"name": name, "can_push": True} for name in refs]
    if request.method == "GET" and project == branches + "/trunk":
        return {"can_push": True, "commit": {"id": refs["trunk"]}}
    if request.method == "POST" and project == branches:
        body = await request.json()
        name = body["branch"]
        if (
            not name.startswith("triton-connection-test-")
            or body["ref"] != refs["trunk"]
            or name in refs
        ):
            raise HTTPException(400)
        refs[name] = body["ref"]
        return Response(status_code=201)
    if request.method == "DELETE" and project.startswith(
        branches + "/triton-connection-test-"
    ):
        if refs.pop(project.removeprefix(branches + "/"), None):
            return Response(status_code=204)
    raise HTTPException(404)


@provider.api_route("/api/v3/repos/group/repo{path:path}", methods=["GET", "POST", "DELETE"])
async def github_repository(path: str, request: Request):
    if request.method == "GET":
        if path == "":
            return {"archived": False, "default_branch": "trunk", "permissions": {"push": True}}
        if path == "/branches":
            return [{"name": "trunk", "protected": False}]
        if path == "/branches/trunk":
            return {"protected": False, "commit": {"sha": refs["trunk"]}}
        if path == "/rules/branches/trunk":
            return []
    if request.method == "POST" and path == "/git/refs":
        body = await request.json()
        ref = body["ref"]
        if not ref.startswith("refs/heads/triton-connection-test-") or body["sha"] != refs["trunk"] or ref in refs:
            raise HTTPException(400)
        refs[ref] = body["sha"]
        return Response(status_code=201)
    if request.method == "DELETE" and path.startswith("/git/refs/heads/triton-connection-test-"):
        if refs.pop(path.removeprefix("/git/"), None):
            return Response(status_code=204)
    raise HTTPException(404)


def seed():
    from sqlmodel import Session

    from app.db.database import engine
    from app.db.entities import PreparationTaskEntity, TeamEntity

    base = os.environ.get("SMOKE_BACKEND_URL", "http://127.0.0.1:8000")
    credentials = {"email": "admin@example.com", "password": "ChangeMe123!"}
    if (
        httpx.get(base + "/api/auth/bootstrap-status")
        .raise_for_status()
        .json()["needs_setup"]
    ):
        httpx.post(
            base + "/api/auth/bootstrap/register", json=credentials
        ).raise_for_status()
    admin = (
        httpx.post(base + "/api/auth/login", json=credentials)
        .raise_for_status()
        .json()["user"]["id"]
    )
    with Session(engine) as session:
        team = TeamEntity(name=os.environ["PUBLISH_TEST_TEAM"])
        session.add(team)
        session.flush()
        session.add(
            PreparationTaskEntity(
                id=UUID(os.environ["PUBLISH_TEST_TASK_ID"]),
                title="Publish smoke model",
                assigned_team_id=team.id,
                submitter_user_id=admin,
                assignee_user_id=admin,
                state="claimed",
            )
        )
        session.commit()
    s3 = boto3.client(
        "s3",
        endpoint_url=os.environ["PUBLISH_TEST_S3_ENDPOINT"],
        aws_access_key_id=os.environ["PUBLISH_TEST_S3_KEY"],
        aws_secret_access_key=os.environ["PUBLISH_TEST_S3_SECRET"],
        region_name="us-east-1",
        verify=str(Path(os.environ["PUBLISH_FIXTURE_CERTS"]) / "public.crt"),
        config=Config(s3={"addressing_style": "path"}),
    )
    s3.create_bucket(Bucket="models")
    s3.put_bucket_versioning(
        Bucket="models", VersioningConfiguration={"Status": "Enabled"}
    )


if __name__ == "__main__":
    if sys.argv[1] == "seed":
        seed()
    else:
        certs = Path(os.environ["PUBLISH_FIXTURE_CERTS"])
        uvicorn.run(
            provider,
            host="127.0.0.1",
            port=19891,
            ssl_certfile=str(certs / "public.crt"),
            ssl_keyfile=str(certs / "private.key"),
        )
