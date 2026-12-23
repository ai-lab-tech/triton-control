"""Find a recent successful browser smoke for the same PR and tested inputs."""

import datetime as dt
import hashlib
import json
import os
import subprocess
from pathlib import Path


def fingerprint(base, tree):
    # Hash the actual merge tree, including new or unknown files. Deployment
    # tests navigate to instance details, so that page is a real input.
    digest = hashlib.sha256(base.encode())
    for item in tree.split(b"\0"):
        if not item:
            continue
        path = item.split(b"\t", 1)[1]
        if (
            path.startswith((b"docs/", b"triton-backend/tests/"))
            or path in (b"README.md", b"CONTRIBUTING.md", b"CODE_OF_CONDUCT.md")
            or path.startswith(b"triton-frontend/src/")
            and path.endswith(b".spec.ts")
        ):
            continue
        digest.update(item + b"\0")
    return digest.hexdigest()


def api(path):
    return json.loads(
        subprocess.check_output(
            ["gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/{path}"],
            timeout=12,
        )
    )


def verified_inputs(pr, run, name):
    base = pr["base"]["sha"]
    head = run.get("head_sha")
    if not head or not any(
        item["number"] == pr["number"]
        and item.get("base", {}).get("sha") == base
        and item.get("head", {}).get("sha") == head
        for item in run["pull_requests"]
    ):
        return False

    # Reconstruct the prior merged inputs independently of the artifact producer.
    merged = subprocess.check_output(
        ["git", "merge-tree", "--write-tree", base, head], timeout=15
    ).decode().strip()
    tree = subprocess.check_output(["git", "ls-tree", "-rz", merged], timeout=15)
    if name != f"workspace-smoke-{pr['number']}-{fingerprint(base, tree)}":
        return False
    jobs = api(f"runs/{int(run['id'])}/attempts/1/jobs")["jobs"]
    return any(
        job["name"] == "browser-smoke"
        and job["conclusion"] == "success"
        and any(
            step["name"] == "Test real workspace workflows"
            and step["conclusion"] == "success"
            for step in job["steps"]
        )
        for job in jobs
    )


def previous_run(pr, name):
    cutoff = dt.datetime.now(dt.UTC) - dt.timedelta(hours=24)
    artifacts = api(f"artifacts?name={name}&per_page=5")["artifacts"]
    for artifact in artifacts:
        if artifact["expired"] or artifact["name"] != name:
            continue
        created = dt.datetime.fromisoformat(artifact["created_at"])
        if created < cutoff:
            continue
        run = api(f"runs/{int(artifact['workflow_run']['id'])}")
        if (
            run["event"] == "pull_request"
            and run["conclusion"] == "success"
            and run["status"] == "completed"
            and run["run_attempt"] == 1
            and run["path"] == ".github/workflows/code-server-smoke.yml"
            and run["head_repository"]["id"] == pr["base"]["repo"]["id"]
            and verified_inputs(pr, run, name)
        ):
            return run["html_url"]
    return None


def main():
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    pr = event["pull_request"]
    tree = subprocess.check_output(["git", "ls-tree", "-rz", "HEAD"])
    key = fingerprint(pr["base"]["sha"], tree)
    name = f"workspace-smoke-{pr['number']}-{key}"
    try:
        url = previous_run(pr, name)
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        print(
            "::warning::Cannot verify a previous run. Running the complete smoke suite."
        )
        url = None
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        print(f"artifact={name}", file=out)
        if url:
            print("reuse=true", file=out)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
        print(
            f"Reused [successful workspace smoke]({url}) for identical inputs."
            if url
            else "No matching successful workspace smoke. Running all tests.",
            file=summary,
        )


if __name__ == "__main__":
    main()
