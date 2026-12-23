"""Regression tests for the PR-only workspace smoke decision."""

import datetime as dt
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import workspace_smoke as smoke


class SmokeInputs(unittest.TestCase):
    def test_hash_covers_changes_and_deletions(self):
        def key(path, value=b"1", base="base"):
            return smoke.fingerprint(
                base, b"100644 blob " + value + b"\t" + path + b"\0"
            )

        for path in (
            b"docs/development.md",
            b"triton-frontend/src/app/pages/foo.spec.ts",
            b"triton-backend/tests/test_instances.py",
        ):
            self.assertEqual(key(path), smoke.fingerprint("base", b""))
        for path in (
            b"triton-frontend/package-lock.json",
            b"triton-frontend/e2e/code-server/plugins.spec.ts",
            b"triton-frontend/src/app/pages/instances/detail/instance-detail-page.component.html",
            b".github/workflows/code-server-smoke.yml",
            b"Dockerfile",
            b"new file",
        ):
            self.assertNotEqual(key(path), key(path, b"2"))
            self.assertNotEqual(key(path), smoke.fingerprint("base", b""))
            self.assertNotEqual(key(path), key(path, base="changed"))

    def setUp(self):
        self.pr = {"number": 113, "base": {"repo": {"id": 42}, "sha": "abc"}}
        self.run = {
            "event": "pull_request",
            "status": "completed",
            "conclusion": "success",
            "run_attempt": 1,
            "path": ".github/workflows/code-server-smoke.yml",
            "head_repository": {"id": 42},
            "id": 123,
            "head_sha": "def",
            "pull_requests": [{"number": 113, "base": {"sha": "abc"}, "head": {"sha": "def"}}],
            "html_url": "https://example.org/run",
        }
        self.artifact = {
            "name": "workspace-smoke-113-" + smoke.fingerprint("abc", b""),
            "expired": False,
            "workflow_run": {"id": 123},
            "created_at": dt.datetime.now(dt.UTC).isoformat(),
        }

    def lookup(self, tree=b"", result="success", **overrides):
        jobs = {"jobs": [{
            "name": "browser-smoke",
            "conclusion": "success",
            "steps": [{"name": "Test real workspace workflows", "conclusion": result}],
        }]}
        name = "workspace-smoke-113-" + smoke.fingerprint("abc", b"")
        with patch.object(
            smoke,
            "api",
            side_effect=[{"artifacts": [self.artifact]}, self.run | overrides, jobs],
        ), patch.object(smoke.subprocess, "check_output", side_effect=[b"merged", tree]):
            return smoke.previous_run(self.pr, name)

    def test_artifact_name_cannot_substitute_for_matching_merge_inputs(self):
        self.assertIsNone(self.lookup(tree=b"100644 blob 123\t.github/workflows/code-server-smoke.yml\0"))

    def test_skipped_browser_step_cannot_be_reused(self):
        self.assertIsNone(self.lookup(result="skipped"))

    def test_only_successful_original_run_on_same_pr(self):
        self.assertEqual(self.lookup(), self.run["html_url"])
        for override in (
            {"conclusion": "failure"},
            {"conclusion": "cancelled"},
            {"run_attempt": 2},
            {"pull_requests": [{"number": 114}]},
            {"path": "other.yml"},
            {"head_repository": {"id": 43}},
            {"event": "workflow_dispatch"},
        ):
            self.assertIsNone(self.lookup(**override))

    def test_miss_or_stale(self):
        for change in (
            {"name": "different"},
            {"expired": True},
            {"created_at": "2020-01-01T00:00:00Z"},
        ):
            with patch.dict(self.artifact, change):
                self.assertIsNone(self.lookup())

    def test_unavailable_history_runs_full_suite(self):
        with tempfile.TemporaryDirectory() as root:
            event, output, summary = [
                Path(root) / name for name in ("event", "output", "summary")
            ]
            event.write_text(smoke.json.dumps({"pull_request": self.pr}))
            with (
                patch.dict(
                    os.environ,
                    GITHUB_EVENT_PATH=str(event),
                    GITHUB_OUTPUT=str(output),
                    GITHUB_STEP_SUMMARY=str(summary),
                ),
                patch.object(smoke, "api", side_effect=OSError),
                patch("sys.stdout"),
            ):
                smoke.main()
            self.assertNotIn("reuse=true", output.read_text())


if __name__ == "__main__":
    unittest.main()
