"""Integration tests with real Git refs and lightweight stand-ins for external tools."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class HookTests(unittest.TestCase):
    def git(self, *args, success=True, **env):
        return self.command("git", *args, success=success, **env)

    def command(self, *args, success=True, **env):
        result = subprocess.run(
            args,
            cwd=self.repo,
            check=False,
            capture_output=True,
            text=True,
            env={
                **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "CHROME_BIN": "fixture",
                "LOCAL_CI_WORKERS": "2",
                "PATH": str(self.tools) + os.pathsep + os.environ["PATH"],
                **env,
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
            'frontend-smoke) if grep -q BROKEN "triton-frontend/example file.ts"; then exit 1; fi ;;\n'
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

    def test_make_preview_then_real_push_across_agent_calls(self):
        shutil.copy(ROOT / "Makefile", self.repo)
        self.git("init", "--bare", "-q", "remote.git")
        self.git("remote", "add", "origin", "./remote.git")
        self.git("push", "-u", "origin", "main")
        (self.repo / "scripts/shared").write_text("new input")
        self.git("add", "scripts/shared")
        self.git("commit", "-qm", "change shared input")
        log = self.repo / "checks"
        log.write_text("")
        self.command("make", "check-push", CODEX_TOOL_CALL_ID="preview")
        self.assertIn("frontend-tests", log.read_text())
        self.assertIn("backend-tests", log.read_text())
        log.write_text("")
        self.git("push", "origin", "main", CODEX_TOOL_CALL_ID="push", CODEX_SESSION_ID="new")
        self.assertNotIn("frontend-tests", log.read_text())
        self.assertNotIn("backend-tests", log.read_text())
        self.assertIn("frontend-audit", log.read_text())
        self.assertIn("backend-security", log.read_text())
        log.write_text("")
        self.git("push", "origin", "HEAD:refs/heads/serial", LOCAL_CI_WORKERS="1")
        self.assertIn("backend-tests", log.read_text())
        self.assertNotIn("frontend-tests", log.read_text())
        self.git("push", "origin", "HEAD:refs/heads/invalid", LOCAL_CI_WORKERS="0", success=False)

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
        for attempt in range(2):
            failed = push("failed", success=False)
            self.assertIn("frontend-tests", failed)
            self.assertIn("generate", failed)
            self.assertEqual("frontend-types" in failed, attempt == 0)
            self.assertNotIn("frontend-build", failed)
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

    def test_affected_tests_require_full_baseline_and_pure_additions(self):
        self.git("init", "--bare", "-q", "remote.git")
        log = self.repo / "checks"

        def push():
            log.write_text("")
            self.git("push", "./remote.git", "main")
            return log.read_text().splitlines()

        self.assertIn("backend-tests", push())
        tests = self.repo / "triton-backend/tests"
        tests.mkdir(parents=True)
        for name, expected in (("one", "backend-added-tests"), ("two", "backend-tests")):
            # Partial results cannot become a full baseline for the next push.
            (tests / f"test_{name}.py").touch()
            self.git("add", "triton-backend")
            self.git("commit", "-qm", name)
            selected = push()
            self.assertIn(expected, selected)
            self.assertNotIn("frontend-tests", selected)
            self.assertEqual("backend-tests" in selected, expected == "backend-tests")
        (tests / "test_two.py").write_text("# changed")
        self.git("commit", "-am", "edit existing module")
        self.assertIn("backend-tests", push())
        (self.repo / "scripts/test_local_ci.py").touch()
        self.git("add", "scripts/test_local_ci.py")
        self.git("commit", "-qm", "hook only")
        self.assertEqual(push(), ["hook-tests"])

    def test_smoke_checks_outgoing_runtime_changes_and_retries_with_client(self):
        self.git("init", "--bare", "-q", "remote.git")
        log = self.repo / "checks"

        def push(success=True):
            log.write_text("")
            self.git("push", "./remote.git", "main", success=success)
            return log.read_text().splitlines()

        self.assertIn("frontend-smoke", push())
        (self.repo / "README.md").write_text("docs")
        self.git("add", "README.md")
        self.git("commit", "-qm", "docs")
        self.assertNotIn("frontend-smoke", push())
        self.file.write_text("BROKEN")
        self.git("commit", "-am", "frontend regression")
        self.assertNotIn("frontend-smoke", log.read_text())
        for _ in range(2):
            failed = push(success=False)
            self.assertIn("frontend-smoke", failed)
            self.assertIn("generate", failed)
        self.file.write_text("fixed")
        self.git("commit", "-am", "fix")
        self.assertIn("frontend-smoke", push())
        app = self.repo / "triton-backend/app"
        app.mkdir(parents=True)
        (app / "service.py").touch()
        self.git("add", "triton-backend")
        self.git("commit", "-qm", "backend change without contract change")
        changed = push()
        self.assertIn("frontend-smoke", changed)
        self.assertIn("generate", changed)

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


class WorkerTests(unittest.TestCase):
    def test_isolated_modules_coverage_and_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tests = root / "tests"
            tests.mkdir()
            for index in range(6):
                (tests / f"test_{index}.py").write_text(
                    "import unittest\nfrom pathlib import Path\n"
                    "class Example(unittest.TestCase):\n"
                    "    @classmethod\n"
                    "    def tearDownClass(cls):\n"
                    f"        Path('done{index}').touch(exist_ok=False)\n"
                    "    def test_success(self): pass\n"
                    "    @unittest.skip('fixture')\n"
                    "    def test_skip(self): pass\n"
                )
            cmd = [sys.executable, str(ROOT / "scripts/backend_workers.py"), "2"]
            run = subprocess.run(cmd, cwd=root, capture_output=True, text=True, check=False)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn("Ran 12 tests, skipped 6", run.stdout)
            self.assertTrue((root / ".coverage").is_file())
            self.assertEqual(len(list(root.glob("done*"))), 6)
            for marker in root.glob("done*"):
                marker.unlink()
            (tests / "test_failure.py").write_text(
                "import unittest\nclass Broken(unittest.TestCase):\n"
                "    def test_failure(self): self.fail('expected failure')\n"
            )
            run = subprocess.run(cmd, cwd=root, capture_output=True, text=True, check=False)
            self.assertNotEqual(run.returncode, 0)
            self.assertIn("expected failure", run.stderr)
            self.assertFalse(list(root.glob(".coverage.*")))

    def test_snapshot_without_scripts_rejects_empty_discovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "triton-backend/tests").mkdir(parents=True)
            env = dict(os.environ, PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])
            run = subprocess.run(
                ["bash", str(ROOT / "scripts/ci-check.sh"), "--snapshot", "backend-tests", "2"],
                cwd=tmp, env=env, capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(run.returncode, 0)
            self.assertIn("No backend tests discovered", run.stderr)


if __name__ == "__main__":
    unittest.main()
