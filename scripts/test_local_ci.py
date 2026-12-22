"""Integration tests with real Git refs and lightweight stand-ins for external tools."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class HookTests(unittest.TestCase):
    def git(self, *args, success=True):
        result = subprocess.run(
            ["git", *args],
            cwd=self.repo,
            check=False,
            capture_output=True,
            text=True,
            env={
                **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "CHROME_BIN": "fixture",
                "PATH": str(self.tools) + os.pathsep + os.environ["PATH"],
            },
        )
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result.stdout.strip()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.tools = self.repo / "bin"
        self.tools.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "hooks@example.org")
        self.git("config", "user.name", "Hook Tests")
        self.git("config", "commit.gpgsign", "false")
        shutil.copytree(ROOT / ".githooks", self.repo / ".githooks")
        (self.repo / "scripts").mkdir()
        shutil.copy(ROOT / "scripts/local_ci.py", self.repo / "scripts")
        scanner = self.tools / "gitleaks"
        scanner.write_text('#!/bin/sh\n! grep -rqs BLOCKED "$4"\n')
        scanner.chmod(0o755)
        (self.repo / "scripts/ci-check.sh").write_text(
            f'set -eu\necho "$1" >> "{self.repo}/checks"\ncase "$1" in\n'
            'format) [ "$#" -lt 2 ] || sed -i.bak "s/UGLY/CLEAN/g" "triton-frontend/$2" ;;\n'
            'frontend-tests) if grep -q FAIL "triton-frontend/example file.ts"; then exit 1; fi ;;\n'
            "esac\n"
        )
        frontend = self.repo / "triton-frontend"
        frontend.mkdir()
        (frontend / "package-lock.json").write_text("{}")
        self.file = frontend / "example file.ts"
        self.file.write_text("original\n")
        self.git("add", "scripts", "triton-frontend", ".githooks")
        self.git("commit", "-qm", "base")
        (frontend / "node_modules/.bin").mkdir(parents=True)
        (frontend / "node_modules/.bin/eslint").touch()
        self.git("config", "core.hooksPath", ".githooks")

    def test_format_and_preserve_unstaged_edits(self):
        self.file.write_text("UGLY\n")
        self.git("add", str(self.file))
        self.file.write_text("local edits\n")
        self.git("commit", "-qm", "partial", success=False)
        self.assertEqual(self.file.read_text(), "local edits\n")
        self.assertEqual(self.git("show", ":triton-frontend/example file.ts"), "UGLY")
        self.file.write_text("UGLY\n")
        self.git("commit", "-qm", "format")
        self.assertEqual(self.git("show", "HEAD:triton-frontend/example file.ts"), "CLEAN")
        self.assertEqual(self.file.read_text(), "CLEAN\n")

    def test_clean_partial_file_keeps_local_edits_out_of_commit(self):
        self.file.write_text("staged only\n")
        self.git("add", str(self.file))
        self.file.write_text("staged only\nBLOCKED\n")
        self.git("commit", "-qm", "partial")
        self.assertEqual(self.git("show", "HEAD:triton-frontend/example file.ts"), "staged only")
        self.assertEqual(self.file.read_text(), "staged only\nBLOCKED\n")

    def test_scanner_uses_index(self):
        self.file.write_text("BLOCKED\n")
        self.git("add", str(self.file))
        self.file.write_text("clean\n")
        self.git("commit", "-qm", "staged secret", success=False)
        self.assertEqual(self.git("log", "-1", "--format=%s"), "base")

    def test_push_cache_reuses_only_successful_unchanged_groups(self):
        self.git("init", "--bare", "-q", "remote.git")
        log = self.repo / "checks"

        def push(branch, success=True):
            log.write_text("")
            self.git("push", "./remote.git", f"HEAD:refs/heads/{branch}", success=success)
            return log.read_text().splitlines()

        first = push("first")
        self.assertIn("frontend-tests", first)
        self.assertIn("backend-tests", first)
        repeat = push("repeat")
        self.assertNotIn("frontend-tests", repeat)
        self.assertNotIn("backend-tests", repeat)
        self.assertIn("frontend-audit", repeat)
        self.assertIn("backend-security", repeat)

        self.file.write_text("FAIL")
        self.git("commit", "-am", "frontend fails")
        for _ in range(2):
            failed = push("failed", success=False)
            self.assertIn("frontend-tests", failed)
            self.assertNotIn("backend-tests", failed)

        self.file.write_text("fixed")
        spec = self.repo / "triton-frontend/openapi/triton-backend/openapi.json"
        spec.parent.mkdir(parents=True)
        spec.write_text("{}")
        self.git("add", str(spec))
        self.git("commit", "-am", "shared contract")
        changed = push("changed")
        self.assertIn("frontend-tests", changed)
        self.assertIn("backend-tests", changed)
        for marker in (self.repo / ".git/local-ci/cache").iterdir():
            os.utime(marker, (0, 0))
        expired = push("expired")
        self.assertIn("frontend-tests", expired)
        self.assertIn("backend-tests", expired)

    def test_push_checks_outgoing_tip_and_skips_deletions(self):
        self.git("init", "--bare", "-q", "remote.git")
        self.git("push", "./remote.git", "HEAD:refs/heads/topic")
        self.file.write_text("FAIL\n")
        self.git("commit", "-am", "failure")
        self.file.write_text("fixed\n")
        self.git("commit", "-am", "fix")
        self.git("push", "./remote.git", "HEAD~1:refs/heads/topic", success=False)
        self.assertEqual(self.git("--git-dir=remote.git", "log", "topic", "-1", "--format=%s"), "base")
        self.git("push", "./remote.git", "HEAD:refs/heads/topic")
        self.git("push", "./remote.git", ":refs/heads/topic")


if __name__ == "__main__":
    unittest.main()
