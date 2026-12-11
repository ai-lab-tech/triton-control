import asyncio
import socket
import unittest
from collections.abc import Callable
from unittest.mock import patch

import httpx

from app.services import registry_access


class RegistryAccessTests(unittest.TestCase):
    def test_manifest_access_after_anonymous_token(self) -> None:
        for manifest_status, expected in [
            (200, "anonymous"),
            (401, "credentials_required"),
            (404, "unknown"),
            (429, "unknown"),
        ]:
            with self.subTest(manifest_status=manifest_status):
                self.assertEqual(self.check_manifest_access(manifest_status), expected)

    def check_manifest_access(self, manifest_status: int) -> registry_access.Access:
        def respond(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.host, "8.8.8.8")
            self.assertEqual(request.extensions["sni_hostname"], request.headers["Host"])
            if request.headers["Host"] == "auth.example.org":
                self.assertEqual(request.url.params["scope"], "repository:library/alpine:pull")
                self.assertNotIn("Authorization", request.headers)
                return httpx.Response(200, json={"token": "anonymous-token"})
            self.assertEqual(request.method, "HEAD")
            self.assertEqual(request.url.path, "/v2/library/alpine/manifests/3.22")
            if "Authorization" in request.headers:
                self.assertEqual(request.headers["Authorization"], "Bearer anonymous-token")
                return httpx.Response(
                    manifest_status,
                    headers={"Content-Type": registry_access._MANIFEST_TYPES[0]},
                )
            return httpx.Response(
                401,
                headers={
                    "WWW-Authenticate": 'Bearer realm="https://auth.example.org/token",scope="repository:library/alpine:pull"',
                },
            )

        return self.run_probe("alpine:3.22", "8.8.8.8", respond)

    def test_internal_registry_is_not_contacted(self) -> None:
        def respond(_request: httpx.Request) -> httpx.Response:
            self.fail("The registry probe must not connect to a private address")

        self.assertEqual(
            self.run_probe("127.0.0.1:5000/triton:dev", "127.0.0.1", respond),
            "unknown",
        )

    @staticmethod
    def run_probe(
        image: str, address: str, respond: Callable[[httpx.Request], httpx.Response],
    ) -> registry_access.Access:
        async def check() -> registry_access.Access:
            client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
            with (
                patch.object(
                    asyncio.get_running_loop(),
                    "getaddrinfo",
                    return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))],
                ),
                patch.object(registry_access.httpx, "AsyncClient", return_value=client),
            ):
                return await registry_access.check_image_access(image)

        return asyncio.run(check())
