"""Run CI on immutable Git trees. Only the staged task can apply formatting."""

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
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


CACHE_SECONDS = 24 * 60 * 60


def cache_file(group, tip, env):
    """Fingerprint the entire group, shared inputs and installed tools, not just the diff."""
    directory = Path(git("rev-parse", "--absolute-git-dir").decode().strip()) / "local-ci/cache"
    opposite, contract = (BE, BE + "/openapi.json") if group == FE else (FE, SPEC)
    digest = hashlib.sha256(Path(__file__).read_bytes())
    for entry in git("ls-tree", "-z", tip).split(b"\0"):
        if entry and entry.split(b"\t", 1)[1] != opposite.encode():
            digest.update(entry + b"\0")
    digest.update(git("ls-tree", "-z", tip, "--", contract))
    # Do not persist environment values. Ignore shell bookkeeping and Git transport details.
    for key, value in sorted(env.items()):
        if group == BE and key == "CHROME_BIN":
            continue
        if key not in {"_", "SHLVL", "OLDPWD", "PWD", "MAKEFLAGS", "MAKELEVEL", "MFLAGS"} and not key.startswith("GIT_"):
            digest.update(os.fsencode(f"{key}={value}\0"))
    if group == FE:
        modules = ROOT / FE / "node_modules"
        inputs = [modules, modules / ".package-lock.json", Path(env["CHROME_BIN"])]
        inputs.extend(sorted((ROOT / FE / "tools").glob("*.jar")))
        binaries = ["node", "npm", "java", "headless-shell"]
    else:
        inputs = list((ROOT / BE / ".venv/lib").glob("python*/site-packages"))
        binaries = ["python", "python3", "coverage", "mypy", "lint-imports"]
        digest.update(subprocess.check_output(
            ["python3", "-c", "import importlib.metadata as m; print(sorted((d.name,d.version) for d in m.distributions()))"],
            env=env, cwd=ROOT,
        ))
    for tool in binaries:
        path = shutil.which(tool, path=env["PATH"])
        if path:
            inputs.append(Path(path))
    for path in inputs:
        if path.exists():
            stat = path.stat()
            digest.update(os.fsencode(f"{path.resolve()}:{stat.st_size}:{stat.st_mtime_ns}\0"))
    return directory / f"{group}-{digest.hexdigest()}"


def cached_group(group, tip, env, enabled, run):
    if not enabled:
        run()
        return
    marker = cache_file(group, tip, env)
    try:
        age = time.time() - marker.stat().st_mtime
    except FileNotFoundError:
        age = CACHE_SECONDS
    if 0 <= age < CACHE_SECONDS:
        print(f"==> {group} (cached)", flush=True)
        return
    run()
    marker.parent.mkdir(parents=True, exist_ok=True)
    for old in marker.parent.glob(f"{group}-*"):
        try:
            if time.time() - old.stat().st_mtime >= CACHE_SECONDS:
                old.unlink()
        except FileNotFoundError:
            pass  # Another push cleaned this entry.
    marker.touch()


def check(base, tip, *, staged=False, full=False, cache=False):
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

        timings = {}
        started = time.monotonic()

        def run(*cmd):
            subprocess.run(cmd, cwd=dest, env=env, check=True, stdin=subprocess.DEVNULL)

        def task(name, *args):
            start = time.monotonic()
            try:
                execute(name, *args)
            finally:
                timings[name] = time.monotonic() - start
                print(f"==> {name} took {timings[name]:.1f}s", flush=True)

        def execute(name, *args):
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
        scan_start = time.monotonic()
        run("gitleaks", "dir", "--redact", "--no-banner", str(scan))
        timings["gitleaks"] = time.monotonic() - scan_start
        if frontend and not staged:
            task("frontend-audit")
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

        if staged:
            apply_formatting(dest, before, tip)
        else:
            def frontend_checks():
                for name in ("generate", "frontend-lint", "format", "frontend-types", "frontend-tests", "frontend-build"):
                    task(name)

            def backend_checks():
                for name in ("backend-types", "backend-imports", "backend-tests"):
                    task(name)

            if backend:
                task("backend-security")
            with ThreadPoolExecutor(max_workers=2) as pool:
                jobs = []
                for group, selected, checks in ((FE, frontend, frontend_checks), (BE, backend, backend_checks)):
                    if selected:
                        jobs.append(pool.submit(cached_group, group, tip, env, cache, checks))
                for job in jobs:
                    job.result()
            print(f"Local CI summary ({time.monotonic() - started:.1f}s elapsed)")
            for name, duration in sorted(timings.items(), key=lambda item: -item[1]):
                print(f"  {name:24} {duration:7.1f}s")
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
                check(previous, tip, full=not previous, cache=True)
    elif mode == "upstream":
        head = revision("HEAD")
        if not head:
            raise SystemExit("Commit changes before checking the push.")
        base = revision("@{upstream}")
        check(base, head, full=not base, cache=True)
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
