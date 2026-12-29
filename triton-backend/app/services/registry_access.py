"""Check whether an image manifest is accessible without stored credentials."""

import asyncio
import ipaddress
import json
import re
import socket
from typing import Literal
from urllib.parse import urlsplit

import httpx

from app.services.oci import MANIFEST_TYPES, bearer_token, challenge_parameters

_MANIFEST_TYPES = MANIFEST_TYPES.split(", ")
Access = Literal["anonymous", "credentials_required", "unknown"]
_REPOSITORY = re.compile(r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*(?:/[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*)*")
_REFERENCE = re.compile(r"(?:[\w][\w.-]{0,127}|sha256:[a-f0-9]{64})", re.ASCII)
_IPV6_GLOBAL_UNICAST = ipaddress.IPv6Network("2000::/3")


def _manifest_url(image: str) -> str:
    first, slash, rest = image.partition("/")
    if slash and ("." in first or ":" in first or first == "localhost"):
        host, name = first.lower(), rest
    else:
        host, name = "docker.io", image
    if not re.fullmatch(r"[a-z0-9.-]+(?::[0-9]{1,5})?", host):
        raise ValueError("Invalid registry")
    if host in {"docker.io", "index.docker.io", "registry-1.docker.io"}:
        host = "registry-1.docker.io"
        if "/" not in name:
            name = f"library/{name}"
    name, separator, digest = name.partition("@")
    repository, _, tag = name.partition(":")
    reference = digest if separator else tag or "latest"
    if not _REPOSITORY.fullmatch(repository) or not _REFERENCE.fullmatch(reference):
        raise ValueError("Invalid image reference")
    return f"https://{host}/v2/{repository}/manifests/{reference}"


async def _public_request(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
) -> httpx.Request:
    endpoint = urlsplit(url)
    host = endpoint.hostname
    if endpoint.scheme != "https" or not host or endpoint.username is not None or endpoint.fragment:
        raise ValueError("Invalid HTTPS endpoint")
    # Pin the connection to the validated IP, preserving Host and TLS verification.
    addresses = await asyncio.get_running_loop().getaddrinfo(
        host,
        endpoint.port or 443,
        type=socket.SOCK_STREAM,
    )
    ips = [ipaddress.ip_address(address[4][0]) for address in addresses]
    if not ips or any(
        not ip.is_global
        or ip.is_multicast
        or (isinstance(ip, ipaddress.IPv6Address) and (ip not in _IPV6_GLOBAL_UNICAST or ip.sixtofour or ip.teredo))
        for ip in ips
    ):
        raise ValueError("Endpoint does not resolve exclusively to public unicast addresses")
    pinned = httpx.URL(url).copy_with(host=str(ips[0]))
    request = client.build_request(method, pinned, extensions={"sni_hostname": host}, headers=headers)
    request.headers["Host"] = endpoint.netloc
    request.headers.pop("Cookie", None)
    return request


async def _manifest(client: httpx.AsyncClient, url: str, token: str = "") -> httpx.Response:
    headers = {"Accept": MANIFEST_TYPES}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = await _public_request(client, "HEAD", url, headers=headers)
    return await client.send(request)


async def _token(client: httpx.AsyncClient, challenge: str, headers: dict[str, str] | None = None) -> tuple[str, bool]:
    parameters = challenge_parameters(challenge)
    realm = parameters.get("realm", "")
    params = {key: parameters[key] for key in ("service", "scope") if key in parameters}
    url = str(httpx.URL(realm).copy_merge_params(params))
    request = await _public_request(client, "GET", url, headers=headers)
    response = await client.send(request, stream=True)
    try:
        if response.status_code in (401, 403):
            return "", True
        if response.status_code != 200:
            return "", False
        body = bytearray()
        async for chunk in response.aiter_bytes(chunk_size=8192):
            body.extend(chunk)
            if len(body) > 65536:
                return "", False
        data = json.loads(body)
        return bearer_token(data), False
    finally:
        await response.aclose()


async def check_image_access(image: str) -> Access:
    try:
        url = _manifest_url(image.strip())
        async with (
            asyncio.timeout(5),
            httpx.AsyncClient(
                trust_env=False,
                limits=httpx.Limits(max_keepalive_connections=0),
            ) as client,
        ):
            response = await _manifest(client, url)
            if response.status_code == 401:
                challenge = response.headers.get("WWW-Authenticate", "")
                scheme, _, parameters = challenge.partition(" ")
                if scheme.lower() == "basic":
                    return "credentials_required"
                if scheme.lower() == "bearer":
                    token, denied = await _token(client, parameters)
                    if denied:
                        return "credentials_required"
                    if token:
                        response = await _manifest(client, url, token)
                        if response.status_code in (401, 403):
                            return "credentials_required"
            media_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
            if response.status_code == 200 and media_type in _MANIFEST_TYPES:
                return "anonymous"
    except (ValueError, KeyError, OSError, httpx.HTTPError, httpx.InvalidURL):
        pass
    return "unknown"


Connection = Literal["connected", "reachable", "denied", "unknown"]


async def check_connection(address: str, auth: str | None) -> Connection:
    """Probe the saved registry, without following redirects or claiming repository permissions."""
    if not re.fullmatch(r"[a-z0-9.-]+(?::[0-9]{1,5})?", address):
        return "unknown"
    host = "registry-1.docker.io" if address in {"docker.io", "index.docker.io"} else address
    url = f"https://{host}/v2/"
    try:
        async with asyncio.timeout(6), httpx.AsyncClient(
            trust_env=False, limits=httpx.Limits(max_keepalive_connections=0),
        ) as client:
            response = await client.send(await _public_request(client, "GET", url), stream=True)
            await response.aclose()
            if response.status_code == 200:
                return "reachable" if "docker-distribution-api-version" in response.headers else "unknown"
            if response.status_code != 401 or not isinstance(auth, str) or not re.fullmatch(r"[A-Za-z0-9+/]+=*", auth):
                return "unknown"
            scheme, _, challenge = response.headers.get("www-authenticate", "").partition(" ")
            headers = {"Authorization": f"Basic {auth}"}
            if scheme.lower() == "bearer":
                realm = urlsplit(challenge_parameters(challenge).get("realm", ""))
                allowed = {host}
                if host == "registry-1.docker.io":
                    allowed.add("auth.docker.io")
                if realm.scheme != "https" or realm.netloc not in allowed:
                    return "unknown"
                token, denied = await _token(client, challenge, headers)
                if denied:
                    return "denied"
                if not token or not token.isascii():
                    return "unknown"
                headers = {"Authorization": f"Bearer {token}"}
            elif scheme.lower() != "basic":
                return "unknown"
            result = await client.send(await _public_request(client, "GET", url, headers=headers), stream=True)
            await result.aclose()
            if result.status_code in (401, 403):
                return "denied"
            if result.status_code == 200:
                return "connected"
    except (ValueError, KeyError, OSError, httpx.HTTPError, httpx.InvalidURL):
        pass
    return "unknown"
