"""OCI manifest reads with repository-scoped registry authentication."""

from urllib.parse import urlsplit
from urllib.request import parse_http_list, parse_keqv_list

import httpx

from app.exceptions import ForbiddenError

MANIFEST_TYPES = ", ".join((
    "application/vnd.docker.distribution.manifest.list.v2+json", "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json", "application/vnd.oci.image.manifest.v1+json",
))


def challenge_parameters(challenge: str) -> dict[str, str]:
    return parse_keqv_list(parse_http_list(challenge))


def bearer_token(payload: object) -> str:
    token = (payload.get("token") or payload.get("access_token")) if isinstance(payload, dict) else None
    return token if isinstance(token, str) else ""


def pull_manifest(client: httpx.Client, host: str, repository: str, reference: str,
                  auth: tuple[str, str] | None = None) -> httpx.Response:
    url = f"https://{host}/v2/{repository}/manifests/{reference}"
    headers = {"Accept": MANIFEST_TYPES}
    response = client.get(url, headers=headers, auth=auth)
    scheme, _, challenge = response.headers.get("www-authenticate", "").partition(" ")
    if response.status_code == 401 and scheme.lower() == "bearer":
        params = challenge_parameters(challenge)
        realm = urlsplit(params.get("realm", ""))
        allowed = {host}
        if host == "registry-1.docker.io":
            allowed.add("auth.docker.io")
        if realm.scheme != "https" or realm.username is not None or realm.netloc not in allowed:
            raise ForbiddenError("Registry token issuer is outside the configured host.")
        token = client.get(realm.geturl(), auth=auth, params={
            "service": params.get("service", host), "scope": f"repository:{repository}:pull",
        })
        token.raise_for_status()
        value = bearer_token(token.json())
        if not value:
            raise ValueError("Missing pull token")
        response = client.get(url, headers={**headers, "Authorization": "Bearer " + value})
    response.raise_for_status()
    return response
