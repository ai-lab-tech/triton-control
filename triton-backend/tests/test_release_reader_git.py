"""Private smart-HTTPS Git fixture serving two successive commits."""

import base64
import os
import signal
import ssl
import subprocess
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit

from pydantic import SecretStr

from app.exceptions import BadGatewayError, ForbiddenError
from app.schemas.serving_metadata import MetadataSource
from app.services.local_bindings import ResolvedCredential
from app.services.release_reader import read_bound_release
from app.services.release_reader.git import GitSnapshot
from app.services.release_reader.types import IncompletePublication, MetadataIntegrityError
from tests.test_release_reader import FIXTURES, RELEASE, TARGET


class PrivateGitTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        repo = root / "metadata.git"
        repo.mkdir()

        def git(*args):
            return subprocess.check_output(["git", *args], cwd=repo, stderr=subprocess.PIPE)

        git("init", "--initial-branch=main")
        git("config", "user.name", "Fixture")
        git("config", "user.email", "fixture@example.test")
        folder = repo / "targets"
        folder.mkdir()
        (folder / "production.yaml").write_bytes(TARGET)
        self.release = folder / "release-manual.json"
        self.release.write_bytes(RELEASE)
        git("add", "targets")
        git("commit", "-m", "Publish target and release")
        self.git = git
        self.original = git("rev-parse", "HEAD").decode().strip()
        cert, key = root / "ca.pem", root / "key.pem"
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=localhost",
                "-addext",
                "subjectAltName=IP:127.0.0.1",
                "-keyout",
                str(key),
                "-out",
                str(cert),
            ],
            capture_output=True,
            check=True,
        )
        authorization = "Basic " + base64.b64encode(b"fixture:reader-token").decode()

        class Handler(BaseHTTPRequestHandler):
            def serve_git(self):
                if self.headers.get("Authorization") != authorization:
                    self.send_error(403)
                    return
                path = urlsplit(self.path)
                env = {
                    **os.environ,
                    "GIT_PROJECT_ROOT": str(root),
                    "GIT_HTTP_EXPORT_ALL": "1",
                    "PATH_INFO": path.path,
                    "QUERY_STRING": path.query,
                    "REQUEST_METHOD": self.command,
                    "CONTENT_TYPE": self.headers.get("Content-Type", ""),
                    "REMOTE_USER": "fixture",
                }
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                output = subprocess.check_output(["git", "http-backend"], input=body, env=env)
                headers, payload = output.split(b"\r\n\r\n", 1)
                self.send_response(200)
                for header in headers.decode().splitlines():
                    name, value = header.split(": ", 1)
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = serve_git
            do_POST = serve_git

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.load_cert_chain(cert, key)
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        url = f"https://127.0.0.1:{server.server_port}/metadata.git"
        self.source = MetadataSource.model_validate_json(
            (FIXTURES / "source-git.json").read_text().replace("https://git.example.invalid/team/releases.git", url)
        )
        self.binding = ResolvedCredential("git", {"repository": url}, SecretStr("fixture"), SecretStr("reader-token"))
        env = patch.dict(os.environ, {"GIT_SSL_CAINFO": str(cert)})
        env.start()
        self.addCleanup(env.stop)

    def test_timeout_kills_git_process_group(self):
        with patch("subprocess.Popen") as popen, patch("os.killpg") as kill_group:
            process = popen.return_value.__enter__.return_value
            process.communicate.side_effect = subprocess.TimeoutExpired("git", 60)
            with self.assertRaises(BadGatewayError):
                read_bound_release(self.source, self.binding)
            self.assertTrue(popen.call_args.kwargs["start_new_session"])
            kill_group.assert_called_once_with(process.pid, signal.SIGKILL)
            popen.return_value.__exit__.assert_called_once()

    def test_move_after_target_read_preserves_release_from_original_commit(self):
        # Arrange
        previous_read = GitSnapshot.read

        def move_after_target(reader, path):
            obj = previous_read(reader, path)
            if path.endswith("production.yaml"):
                self.release.unlink()
                self.git("commit", "-am", "Move branch and remove release")
            return obj

        # Act
        with patch.object(GitSnapshot, "read", move_after_target):
            result = read_bound_release(self.source, self.binding)

        # Assert
        self.assertEqual(result.commit, self.original)
        self.assertEqual(result.release_digest, result.target.spec.release.digest)
        self.assertNotEqual(self.git("rev-parse", "HEAD").decode().strip(), self.original)
        with self.assertRaises(IncompletePublication):
            read_bound_release(self.source, self.binding)

    def test_missing_ref_is_an_incomplete_publication(self):
        # Arrange
        data = self.source.model_dump(mode="json", by_alias=True)
        data["spec"]["location"]["ref"] = "refs/heads/not-published"
        selected = MetadataSource.model_validate(data)

        # Act / Assert
        with self.assertRaises(IncompletePublication):
            read_bound_release(selected, self.binding)

    def test_symlink_cannot_substitute_for_the_release(self):
        # Arrange
        self.release.unlink()
        self.release.symlink_to("production.yaml")
        self.git("commit", "-am", "Publish a link instead of a release")

        # Act / Assert
        with self.assertRaises(MetadataIntegrityError):
            read_bound_release(self.source, self.binding)

    def test_private_repository_refuses_incorrect_read_credentials(self):
        # Arrange
        denied = ResolvedCredential("git", self.binding.scope, self.binding.username, SecretStr("rejected-secret"))

        # Act
        with self.assertRaises(ForbiddenError) as raised:
            read_bound_release(self.source, denied)

        # Assert
        self.assertNotIn("rejected-secret", str(raised.exception))
