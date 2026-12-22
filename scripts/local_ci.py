"""Run CI on immutable Git trees. Only the staged task can apply formatting."""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FE = "triton-frontend"
BE = "triton-backend"
SPEC = FE + "/openapi/triton-backend/openapi.json"


def git(*args, **kwargs):
    return subprocess.check_output(["git", *args], cwd=ROOT, **kwargs)


def revision(ref):
    result = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", ref + "^{tree}"],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        check=False,
    )
    return result.stdout.decode().strip() or None


def paths(base, tip):
    if base:
        raw = git("diff", "--no-renames", "--name-only", "-z", base, tip)
    else:
        raw = git("ls-tree", "-r", "--name-only", "-z", tip)
    return [os.fsdecode(p) for p in raw.split(b"\0") if p]


def snapshot(tree, temp):
    dest = temp / "tree"
    dest.mkdir()
    env = dict(os.environ, GIT_INDEX_FILE=str(temp / "index"))
    git("read-tree", tree, env=env)
    git("checkout-index", "-a", "--prefix=" + str(dest) + "/", env=env)
    return dest


def apply_formatting(dest, before, tree):
    changed = [p for p, data in before.items() if (dest / p).read_bytes() != data]
    if not changed:
        return
    if git("write-tree").decode().strip() != tree:
        raise SystemExit("Index changed during checks. Retry the commit.")
    for p in changed:
        disk = ROOT / p
        if disk.is_symlink() or not disk.is_file() or disk.read_bytes() != before[p]:
            raise SystemExit(
                f"{p} needs formatting and has unstaged edits. Format and stage the intended hunks."
            )
    # Stage only formatter output, never a later editor save.
    for p in changed:
        data = (dest / p).read_bytes()
        mode = git("ls-files", "-s", "--", p).split()[0].decode()
        oid = git("hash-object", "-w", "--stdin", input=data).decode().strip()
        (ROOT / p).write_bytes(data)
        git("update-index", "--cacheinfo", mode, oid, p)
        print("Formatted and staged", p)


def check(base, tip, *, staged=False, full=False):
    names = paths(base, tip)
    if not names and not full:
        return
    common = full or any(
        p.startswith(
            (
                "scripts/",
                ".githooks/",
                ".github/workflows/",
                ".github/scripts/",
                "Dockerfile",
                "compose.",
                "podman-compose.",
            )
        )
        for p in names
    )
    frontend = common or any(p.startswith(FE + "/") or p == BE + "/openapi.json" for p in names)
    backend = common or any(
        p.startswith((BE + "/", "contracts/", "examples/workflows/")) or p == SPEC for p in names
    )
    chart = common or any(p.startswith("charts/") for p in names)
    print(f"Local CI {tip[:10]} ({len(names)} paths)", flush=True)
    with tempfile.TemporaryDirectory(prefix="triton-ci-") as dirname:
        temp = Path(dirname)
        dest = snapshot(tip, temp)
        files = [p for p in names if not (dest / p).is_symlink() and (dest / p).is_file()]
        env = os.environ.copy()
        for key in git("rev-parse", "--local-env-vars").decode().splitlines():
            env.pop(key, None)
        env.pop("PYTHONPATH", None)
        env.pop("OPENAPI_SPEC", None)
        for key in list(env):
            if key.endswith("DATABASE_URL") or key in {
                "DATABASE_URI",
                "KUBECONFIG",
                "KUBERNETES_KUBECONFIG_PATH",
            }:
                env.pop(key)
        env["S3_SECRET_ENCRYPTION_KEY"] = "disposable-ci-test-key"
        env["CI"] = "true"

        def run(*cmd):
            subprocess.run(cmd, cwd=dest, env=env, check=True, stdin=subprocess.DEVNULL)

        def task(name, *args):
            script = dest / "scripts/ci-check.sh"
            if script.is_file():
                run("bash", str(script), name, *args)
            else:
                # The hooks can be installed before the tooling itself is committed.
                run("bash", str(ROOT / "scripts/ci-check.sh"), "--snapshot", name, *args)

        scan = dest
        if staged:
            scan = temp / "staged"
            scan.mkdir()
            for p in files:
                (scan / p).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(dest / p, scan / p)
        run("gitleaks", "dir", "--redact", "--no-banner", str(scan))
        if common and (dest / "scripts/test_local_ci.py").is_file():
            task("hook-tests")
        if chart:
            task("helm")
        if backend:
            task("backend-lint")
            if (
                not staged
                or common
                or any(
                    p == SPEC
                    or p.startswith(
                        (
                            BE + "/app/",
                            BE + "/openapi.json",
                            BE + "/main.py",
                            BE + "/pyproject.toml",
                            BE + "/scripts/export_openapi.py",
                        )
                    )
                    for p in names
                )
            ):
                task("openapi")
        before = {}
        if not staged and (
            common or any(p.startswith("code-server-extensions/triton-deploy/") for p in names)
        ):
            task("extension-tests")
        if frontend:
            modules = ROOT / FE / "node_modules"
            if not (modules / ".bin/eslint").is_file():
                raise SystemExit("Missing frontend dependencies. Run make setup.")
            if (dest / FE / "package-lock.json").read_bytes() != (
                ROOT / FE / "package-lock.json"
            ).read_bytes():
                raise SystemExit(
                    "Dependency lock differs from checkout. Check out the revision and run make setup."
                )
            (dest / FE / "node_modules").symlink_to(modules)
            if staged:
                before = {
                    p: (dest / p).read_bytes()
                    for p in files
                    if p.startswith(FE + "/")
                    and p != SPEC
                    and p.endswith(
                        (".ts", ".html", ".scss", ".css", ".js", ".mjs", ".json", ".md", ".yaml", ".yml")
                    )
                }
                if before:
                    task("format", *["./" + p[len(FE) + 1 :] for p in before])
                sources = ["./" + p[len(FE) + 1 :] for p in before if p.endswith((".ts", ".html"))]
                if sources:
                    task("frontend-lint", *sources)
            else:
                if (ROOT / FE / "tools").is_dir():
                    shutil.copytree(ROOT / FE / "tools", dest / FE / "tools", dirs_exist_ok=True)
                if not env.get("CHROME_BIN"):
                    env["CHROME_BIN"] = (
                        shutil.which("google-chrome")
                        or shutil.which("chromium")
                        or subprocess.check_output(
                            ["node", "-p", "require('playwright').chromium.executablePath()"],
                            cwd=modules.parent,
                            text=True,
                        ).strip()
                    )
                for name in (
                    "generate",
                    "frontend-lint",
                    "format",
                    "frontend-types",
                    "frontend-tests",
                    "frontend-build",
                ):
                    task(name)
        if staged:
            apply_formatting(dest, before, tip)
        elif backend:
            for name in ("backend-types", "backend-imports", "backend-security", "backend-tests"):
                task(name)
        print("Local CI passed", flush=True)


def main(mode):
    tools = Path(git("rev-parse", "--absolute-git-dir").decode().strip()) / "local-ci/bin"
    os.environ["PATH"] = os.pathsep.join([str(tools), str(ROOT / BE / ".venv/bin"), os.environ["PATH"]])
    os.environ.setdefault("MYPY_CACHE_DIR", str(tools.parent / "mypy"))
    if mode == "push":
        for line in sys.stdin:
            _, tip, _, base = line.split()
            if tip.strip("0"):
                previous = revision(base) if base.strip("0") else None
                check(previous, tip, full=not previous)
    elif mode == "upstream":
        head = revision("HEAD")
        if not head:
            raise SystemExit("Commit changes before checking the push.")
        base = revision("@{upstream}")
        check(base, head, full=not base)
    elif mode in ("all", "staged"):
        tree = git("write-tree").decode().strip()
        check(revision("HEAD"), tree, staged=mode == "staged", full=mode == "all")
    else:
        raise SystemExit("Expected staged, upstream, push or all")


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except subprocess.CalledProcessError as error:
        task = error.cmd[0]
        if task == "bash":
            task = error.cmd[3] if error.cmd[2] == "--snapshot" else error.cmd[2]
        raise SystemExit(
            f"Local CI failed: {task} (exit {error.returncode}). Fix the failure and retry."
        ) from None
    except FileNotFoundError as error:
        raise SystemExit(f"Missing {error.filename}. Run make setup and retry.") from None
