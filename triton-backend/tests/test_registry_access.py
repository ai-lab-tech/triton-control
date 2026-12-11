import asyncio
import socket

import httpx
import pytest

from app.services import registry_access


@pytest.mark.parametrize(
    ("manifest_status", "expected"),
    [(200, "anonymous"), (401, "credentials_required"), (404, "unknown"), (429, "unknown")],
)
def test_manifest_access_after_anonymous_token(monkeypatch, manifest_status, expected):
    def respond(request):
        assert request.url.host == "8.8.8.8"
        assert request.extensions["sni_hostname"] == request.headers["Host"]
        if request.headers["Host"] == "auth.example.org":
            assert request.url.params["scope"] == "repository:library/alpine:pull"
            assert "Authorization" not in request.headers
            return httpx.Response(200, json={"token": "anonymous-token"})
        assert request.method == "HEAD"
        assert request.url.path == "/v2/library/alpine/manifests/3.22"
        if "Authorization" in request.headers:
            assert request.headers["Authorization"] == "Bearer anonymous-token"
            return httpx.Response(manifest_status, headers={"Content-Type": registry_access._MANIFEST_TYPES[0]})
        return httpx.Response(
            401,
            headers={
                "WWW-Authenticate": 'Bearer realm="https://auth.example.org/token",scope="repository:library/alpine:pull"',
            },
        )

    async def resolve(*args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]

    async def check():
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
        return await registry_access.check_image_access("alpine:3.22")

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(registry_access.httpx, "AsyncClient", lambda **kwargs: client)
    assert asyncio.run(check()) == expected


def test_internal_registry_is_not_contacted(monkeypatch):
    def respond(request):
        pytest.fail("The registry probe must not connect to a private address")

    async def resolve(*args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 5000))]

    async def check():
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
        return await registry_access.check_image_access("127.0.0.1:5000/triton:dev")

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(registry_access.httpx, "AsyncClient", lambda **kwargs: client)
    assert asyncio.run(check()) == "unknown"
