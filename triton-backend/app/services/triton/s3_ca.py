"""Mount the image's root certificates and a private S3 CA as one system bundle."""

from typing import Any

SYSTEM_CA_BUNDLE = "/etc/ssl/certs/ca-certificates.crt"


def ca_bundle_mount() -> dict[str, Any]:
    return {
        "name": "s3-ca-bundle", "mountPath": SYSTEM_CA_BUNDLE, "subPath": "ca-certificates.crt", "readOnly": True,
    }


def add_s3_ca_bundle(pod: dict[str, Any], image: str, secret: str, key: str) -> None:
    pod["volumes"].extend([
        {"name": "s3-ca-bundle", "emptyDir": {}},
        {"name": "s3-ca-cert", "secret": {"secretName": secret, "items": [{"key": key, "path": "s3-ca.crt"}]}},
    ])
    pod["containers"][0]["volumeMounts"].append(ca_bundle_mount())
    pod.setdefault("initContainers", []).append({
        "name": "build-s3-ca-bundle",
        "image": image,
        "imagePullPolicy": "IfNotPresent",
        "securityContext": {
            "runAsNonRoot": True, "allowPrivilegeEscalation": False,
            "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]},
        },
        "command": ["/bin/bash", "-c"],
        "args": [
            "set -euo pipefail\n"
            f"cp {SYSTEM_CA_BUNDLE} /ca-bundle/ca-certificates.crt\n"
            "printf '\\n' >> /ca-bundle/ca-certificates.crt\n"
            "cat /s3-ca/s3-ca.crt >> /ca-bundle/ca-certificates.crt"
        ],
        "volumeMounts": [
            {"name": "s3-ca-bundle", "mountPath": "/ca-bundle"},
            {"name": "s3-ca-cert", "mountPath": "/s3-ca", "readOnly": True},
        ],
    })
