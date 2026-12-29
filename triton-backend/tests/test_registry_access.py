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
                # Arrange
                requests: list[httpx.Request] = []
                respond = self.manifest_handler(manifest_status, requests)
                # Act
                access = self.run_probe("alpine:3.22", "8.8.8.8", respond)
                # Assert
                self.assertEqual(access, expected)
                self.assertEqual(len(requests), 3)
                initial, token, retry = requests
                for request in requests:
                    self.assertEqual(request.url.host, "8.8.8.8")
                    self.assertEqual(request.extensions["sni_hostname"], request.headers["Host"])
                self.assertEqual(token.url.params["scope"], "repository:library/alpine:pull")
                self.assertNotIn("Authorization", token.headers)
                self.assertNotIn("Authorization", initial.headers)
                self.assertEqual(retry.headers["Authorization"], "Bearer anonymous-token")
                for manifest in (initial, retry):
                    self.assertEqual(manifest.method, "HEAD")
                    self.assertEqual(manifest.url.path, "/v2/library/alpine/manifests/3.22")

    @staticmethod
    def manifest_handler(
        manifest_status: int, requests: list[httpx.Request],
    ) -> Callable[[httpx.Request], httpx.Response]:
        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if request.headers["Host"] == "auth.example.org":
                return httpx.Response(200, json={"token": "anonymous-token"})
            if "Authorization" in request.headers:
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

        return respond

    def test_internal_registry_is_not_contacted(self) -> None:
        # Arrange
        requests: list[httpx.Request] = []
        respond = self.manifest_handler(200, requests)
        # Act
        access = self.run_probe("127.0.0.1:5000/triton:dev", "127.0.0.1", respond)
        # Assert
        self.assertEqual(access, "unknown")
        self.assertEqual(requests, [])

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

    def test_connections_do_not_forward_credentials_to_foreign_token_endpoints(self):
        async def run(challenge):
            requests = []

            def handle(request):
                requests.append(request)
                if len(requests) == 1:
                    return httpx.Response(401, headers={"WWW-Authenticate": challenge})
                if request.url.path == "/token":
                    return httpx.Response(200, json={"token": "test-token"})
                return httpx.Response(200)

            client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
            with (
                patch.object(asyncio.get_running_loop(), "getaddrinfo", return_value=[
                    (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443)),
                ]),
                patch.object(registry_access.httpx, "AsyncClient", return_value=client),
            ):
                return await registry_access.check_connection("ghcr.io", "YTpi"), requests

        result, calls = asyncio.run(run('Bearer realm="https://other.example/token"'))
        self.assertEqual((result, len(calls)), ("unknown", 1))
        self.assertNotIn("Authorization", calls[0].headers)
        result, calls = asyncio.run(run('Bearer realm="https://ghcr.io/token"'))
        self.assertEqual(result, "connected")
        self.assertEqual(calls[1].headers["Authorization"], "Basic YTpi")
        self.assertEqual(calls[2].headers["Authorization"], "Bearer test-token")
