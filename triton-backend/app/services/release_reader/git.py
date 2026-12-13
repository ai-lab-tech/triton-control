"""Read blobs from a private temporary Git object database, without a checkout."""

import base64
import os
import re
import shutil
import signal
import subprocess  # nosec B404
from contextlib import suppress
from pathlib import Path
from time import monotonic

from app.exceptions import BadGatewayError, ForbiddenError
from app.schemas.serving_metadata import GitLocation
from app.services.local_bindings import ResolvedCredential
from app.services.release_reader.types import IncompletePublication, MetadataIntegrityError, MetadataObject
from app.services.serving_metadata import MAX_BYTES

# Bound a shallow pack even when a server sends unrelated repository objects.
MAX_PACK_BYTES = 64 * 1024 * 1024


class GitSnapshot:
    def __init__(self, directory: Path, credential: ResolvedCredential, location: GitLocation) -> None:
        self.directory = directory
        git = shutil.which("git", path=os.defpath)
        if not git:
            raise BadGatewayError("Install Git in the backend image to read this source")
        self.git = git
        self.deadline = monotonic() + 60
        auth = credential.username.get_secret_value() + ":" + credential.password.get_secret_value()
        self.env = {
            "PATH": os.defpath,
            "LC_ALL": "C",
            "HOME": str(directory),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_ALLOW_PROTOCOL": "https",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "http.followRedirects",
            "GIT_CONFIG_VALUE_0": "false",
            "GIT_CONFIG_KEY_1": f"http.{location.repository}.extraHeader",
            "GIT_CONFIG_VALUE_1": "Authorization: Basic " + base64.b64encode(auth.encode()).decode("ascii"),
        }
        if ca_file := os.environ.get("GIT_SSL_CAINFO"):
            self.env["GIT_SSL_CAINFO"] = ca_file
        self._run("init", "--bare", "--template=")
        limiter = shutil.which("prlimit", path=os.defpath)
        if not limiter:
            raise BadGatewayError("Install util-linux in the backend image to read Git sources")
        self._run(
            "-c",
            "fetch.unpackLimit=1",
            "fetch",
            "--quiet",
            "--depth=1",
            "--no-tags",
            "--no-recurse-submodules",
            "--",
            location.repository,
            location.ref,
            prefix=(limiter, f"--fsize={MAX_PACK_BYTES}", "--"),
        )
        self.commit = self._run("rev-parse", "--verify", "FETCH_HEAD^{commit}").decode("ascii").strip()
        if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", self.commit):
            raise MetadataIntegrityError("Git returned an invalid commit identity")

    def _run(self, *args: str, prefix: tuple[str, ...] = ()) -> bytes:
        try:
            # Only trusted system executables are used; credentials stay out of argv.
            with subprocess.Popen(  # nosec B603
                [*prefix, self.git, *args],
                cwd=self.directory,
                env=self.env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            ) as process:
                try:
                    stdout, stderr = process.communicate(timeout=max(0.01, self.deadline - monotonic()))
                except subprocess.TimeoutExpired:
                    # Include Git's HTTPS and pack helpers in timeout cleanup.
                    with suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                    raise
        except (OSError, subprocess.TimeoutExpired):
            raise BadGatewayError("Git metadata source is unavailable") from None
        if process.returncode:
            error = stderr.lower()
            if b"couldn't find remote ref" in error or b"not our ref" in error:
                raise IncompletePublication("The selected Git revision is unavailable")
            if any(
                marker in error
                for marker in (b"authentication", b"401", b"403", b"repository not found", b"could not read username")
            ):
                raise ForbiddenError("Check read access to the configured Git repository")
            raise BadGatewayError("Could not read the configured Git source")
        return stdout

    def releases(self) -> list[str]:
        names = self._run("ls-tree", "-r", "--name-only", "-z", self.commit)
        return [name.decode("ascii") for name in names.split(b"\0")
                if re.fullmatch(rb"(?:[a-zA-Z0-9._-]+/)*release-[a-z0-9-]+[.][a-z0-9-]+[.]json", name)]

    def read(self, path: str) -> MetadataObject:
        entry = self._run("ls-tree", "-z", self.commit, "--", path)
        if not entry:
            raise IncompletePublication("A selected metadata file is missing from the Git commit")
        header, _, name = entry.rstrip(b"\0").partition(b"\t")
        mode, kind, oid = header.split()
        if name != path.encode() or mode not in {b"100644", b"100755"} or kind != b"blob":
            raise MetadataIntegrityError("Expected a regular metadata file in Git")
        object_id = oid.decode("ascii")
        if int(self._run("cat-file", "-s", object_id)) > MAX_BYTES:
            raise MetadataIntegrityError("Git metadata exceeds the document size limit")
        return MetadataObject.from_bytes(path, self._run("cat-file", "blob", object_id))
