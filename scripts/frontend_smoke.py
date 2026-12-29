"""Run the PR Playwright suite on disposable loopback services in a CI snapshot."""

import os
import secrets
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import ExitStack
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "triton-frontend"
BACKEND = ROOT / "triton-backend"


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def wait_until(description, ready, processes):
    for _ in range(60):
        for name, process in processes.items():
            if process.poll() is not None:
                raise SystemExit(f"{name} exited during smoke setup (exit {process.returncode})")
        try:
            if ready():
                return
        except (OSError, urllib.error.URLError):
            pass
        time.sleep(1)
    raise SystemExit(f"Timed out starting {description} for frontend-smoke")


def healthy(url):
    with urllib.request.urlopen(url, timeout=2) as response:
        return response.status == 200


def main():
    # Never point the publication seed or browser at a running development stack.
    triton_port = int(os.environ.get("MOCK_TRITON_PORT", "9000"))
    fixed_ports = (4200, 8000, 19891, 19892)
    if not 1 <= triton_port <= 65535 or triton_port in fixed_ports:
        raise SystemExit("MOCK_TRITON_PORT must be a valid port distinct from other smoke services")
    for port in (*fixed_ports, triton_port):
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", port))
            except OSError as exc:
                raise SystemExit(f"frontend-smoke requires free loopback port {port}: {exc}") from exc

    env = {key: os.environ[key] for key in (
        "PATH", "HOME", "LANG", "CI", "PLAYWRIGHT_BROWSERS_PATH", "XDG_RUNTIME_DIR",
        "XDG_CACHE_HOME", "DOCKER_CONFIG", "DOCKER_CONTEXT", "DOCKER_HOST",
    ) if key in os.environ}
    password = secrets.token_hex(20)
    env.update(
        S3_SECRET_ENCRYPTION_KEY=secrets.token_hex(32),
        SERVER_HTTPS_ENABLED="false", SESSION_HTTPS_ONLY="false",
        OIDC_ENABLED="false", OIDC_CONFIG_SOURCE="db",
        SMOKE_BACKEND_URL="http://127.0.0.1:8000",
        SMOKE_FRONTEND_URL="http://127.0.0.1:4200",
        MOCK_TRITON_PORT=str(triton_port),
        SMOKE_TRITON_URL=f"http://127.0.0.1:{triton_port}",
    )
    processes = {}
    with ExitStack() as stack:
        container = subprocess.check_output([
            "docker", "run", "--rm", "-d", "-p", "127.0.0.1::5432",
            "-e", "POSTGRES_USER=triton", "-e", "POSTGRES_DB=triton_backend",
            "-e", "POSTGRES_PASSWORD", "postgres:16-alpine",
        ], env={**env, "POSTGRES_PASSWORD": password}, text=True).strip()
        stack.callback(subprocess.run, ["docker", "stop", container], env=env, check=True)
        address = subprocess.check_output(
            ["docker", "port", container, "5432/tcp"], env=env, text=True
        ).strip()
        env["DATABASE_URL"] = f"postgresql://triton:{password}@{address}/triton_backend"

        def start(name, cwd, *command):
            log = stack.enter_context((ROOT / (name + ".log")).open("w"))
            process = subprocess.Popen(command, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT)
            stack.callback(stop, process)
            processes[name] = process

        start("mock-triton", FRONTEND, "node", "e2e/mock-triton-server.mjs")
        start("frontend", FRONTEND, "node", "node_modules/@angular/cli/bin/ng.js",
              "serve", "--configuration", "http")
        wait_until("PostgreSQL", lambda: subprocess.run(
            ["docker", "exec", container, "pg_isready", "-h", "127.0.0.1", "-U", "triton"],
            env=env, stdout=subprocess.DEVNULL,
        ).returncode == 0, processes)
        start("backend", BACKEND, sys.executable, "-m", "uvicorn", "app.main:app",
              "--host", "127.0.0.1", "--port", "8000")
        wait_until("backend", lambda: healthy(env["SMOKE_BACKEND_URL"] + "/health"), processes)
        wait_until("frontend", lambda: healthy(env["SMOKE_FRONTEND_URL"]), processes)
        subprocess.run(["bash", "e2e/fixtures/start-publication.sh", "npm", "run", "test:smoke"],
                       cwd=FRONTEND, env=env, check=True)


if __name__ == "__main__":
    main()
