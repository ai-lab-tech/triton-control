"""Kubernetes input isolation and a credential-free, verified task manifest."""

import json
import os
import shlex
from pathlib import Path
from typing import Any

from app.services.mlflow.tracking import control_url


def configmap_name(name: str) -> str:
    return name[:50].rstrip("-") + "-task-inputs"


def workspace_setup_command(home: Path = Path("/workspace"), verified: Path = Path("/inputs/verified")) -> str:
    """Prepare the persistent workspace before starting the editor."""
    conversion = home / "conversion"
    settings = home / ".triton-control"
    shortcut = shlex.quote(str(home / "inputs"))
    # Explorer always uses the verified mount, even when the user owns ~/inputs.
    folders = json.dumps({"folders": [
        {"path": str(conversion), "name": "Conversion (writable)"},
        {"path": str(verified), "name": "Verified inputs (read-only)"},
    ]})
    descriptor = shlex.quote(str(settings / "workspace.code-workspace"))
    return (
        f"mkdir -p {shlex.quote(str(conversion))} {shlex.quote(str(settings))}; "
        f"if [ ! -e {shortcut} ] && [ ! -L {shortcut} ]; then "
        f"ln -sT {shlex.quote(str(verified))} {shortcut}; fi; "
        f"printf '%s' {shlex.quote(folders)} > {descriptor}; "
    )


def configure(manifests: list[dict[str, Any]], document: dict[str, Any], namespace: str,
              name: str, secret_name: str) -> None:
    statefulset = next(item for item in manifests if item["kind"] == "StatefulSet")
    claim = next(template for template in statefulset["spec"]["volumeClaimTemplates"]
                 if template["metadata"]["name"] == "workspace")
    # Installation identities are not constrained to Kubernetes label values.
    # Missing identity components keep legacy claims ineligible for reclamation.
    annotations = claim["metadata"].setdefault("annotations", {})
    annotations["triton-control.io/workspace-name"] = name
    if document.get("task_id"):
        annotations["triton-control.io/task-id"] = str(document["task_id"])
    installation = (os.getenv("TRITON_INSTALLATION_ID") or os.getenv("TASK_WORKSPACE_INSTALLATION_ID") or "").strip()
    if installation:
        annotations["triton-control.io/installation-id"] = installation
    statefulset["spec"]["persistentVolumeClaimRetentionPolicy"] = {
        "whenDeleted": "Retain", "whenScaled": "Retain",
    }
    spec = statefulset["spec"]["template"]["spec"]
    container = spec["containers"][0]
    container["volumeMounts"].append({"name": "task-inputs", "mountPath": "/inputs", "readOnly": True})
    # Even an image running as root must not remount the immutable input volume.
    container["securityContext"] = {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}
    container["args"][0] = workspace_setup_command() + container["args"][0]
    spec["automountServiceAccountToken"] = False
    # Account for exact staged bytes plus filesystem overhead, rather than a fixed 4 GiB volume.
    storage_bytes = sum(item["size"] for item in document["files"]) + 1024**3
    spec["volumes"].extend([
        {"name": "task-inputs", "emptyDir": {"sizeLimit": str(storage_bytes)}},
        {"name": "task-stager", "configMap": {"name": configmap_name(name)}},
    ])
    spec["initContainers"] = [{
        "name": "stage-task-inputs",
        # The user-selected editor image must not supply the verifier/interpreter.
        "image": os.getenv("TASK_WORKSPACE_STAGING_IMAGE", "python:3.12-alpine"),
        "command": ["python3", "/stager/stage.py"],
        "env": [
            {"name": "TASK_INPUT_URL", "value": control_url() +
             f"/api/preparation/workspace-inputs/{namespace}/{name}"},
            {"name": "TASK_INPUT_TOKEN", "valueFrom": {"secretKeyRef": {
                "name": secret_name, "key": "S3_PROFILE_TOKEN",
            }}},
        ],
        "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}},
        "resources": {"requests": {"cpu": "100m", "memory": "64Mi", "ephemeral-storage": str(storage_bytes)},
                      "limits": {"cpu": "1", "memory": "256Mi"}},
        "volumeMounts": [
            {"name": "task-inputs", "mountPath": "/inputs"},
            {"name": "task-stager", "mountPath": "/stager", "readOnly": True},
        ],
    }]
    manifests.insert(0, {
        "apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": configmap_name(name), "namespace": namespace},
        "data": {"stage.py": Path(__file__).with_name("task_stage_runner.py").read_text(),
                 "task.json": json.dumps(document, sort_keys=True)},
    })
