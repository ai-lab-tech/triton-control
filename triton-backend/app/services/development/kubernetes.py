"""Kubernetes operations for per-user Development workspaces."""

from __future__ import annotations

import base64
import html
import io
import json
import logging
import os
import secrets
import shlex
import sys
import zipfile
from pathlib import Path
from typing import Any, Literal

from app.exceptions import BadGatewayError
from app.schemas import CreateCodeServerRequest
from app.services import gpu_capacity
from app.services.development import deployment_access
from app.services.development.mlflow_setup import setup_command as mlflow_setup_command
from app.services.development.python_packages import (
    NUMPY_REPAIR_SCRIPT,
    NUMPY_REQUIREMENT_SCRIPT,
    USER_INSTALL_FLAGS,
    hf_builder_version,
)
from app.services.development.task_stage_runner import UNVERSIONED_INPUT_CHANGED, UNVERSIONED_INPUT_MESSAGE
from app.services.kubernetes_client import (
    api_client,
    gpu_runtime_class_name,
    in_cluster_namespace,
    is_running_in_cluster,
)
from app.services.mlflow import tracking
from app.services.workflows import workspace_access

logger = logging.getLogger(__name__)

_CODE_SERVER_RUNTIME = "/tmp/triton-control-code-server"  # nosec B108  # Workspace volume mount.
_DEFAULT_CODE_SERVER_VERSION = "4.125.0"


def _diag(event: str, **fields: Any) -> None:
    """Emit structured diagnostics even when logging handlers are not configured."""
    details = " ".join(f"{key}={_diag_value(value)}" for key, value in fields.items())
    line = f"[development] {event}" if not details else f"[development] {event} {details}"
    print(line, file=sys.stderr, flush=True)


def _diag_value(value: Any) -> str:
    text = str(value).replace("\n", "\\n")
    if len(text) > 400:
        return f"{text[:400]}...(truncated)"
    return text


def apply_code_server_resources(
    request: CreateCodeServerRequest,
    *,
    namespace: str,
    statefulset_name: str,
    service_name: str,
    secret_name: str,
    task_document: dict[str, Any] | None = None,
) -> list[str]:
    from kubernetes.client.rest import ApiException  # type: ignore[import-untyped]
    from kubernetes.config.config_exception import ConfigException  # type: ignore[import-untyped]
    from kubernetes.utils.create_from_yaml import FailToCreateError  # type: ignore[import-untyped]

    try:
        _diag(
            "create.begin",
            namespace=namespace,
            statefulset=statefulset_name,
            service=service_name,
            gpu_count=request.gpu_count,
            image=request.image,
        )
        api = api_client()
        _ensure_namespace(api, namespace)
        runtime_class_name = gpu_runtime_class_name(api, request.gpu_count)
        applied = []
        manifests = _manifests(
            request,
            namespace,
            statefulset_name,
            service_name,
            secret_name,
            runtime_class_name=runtime_class_name,
        )
        if task_document is not None:
            from app.services.development.task_staging import configure
            configure(manifests, task_document, namespace, statefulset_name, secret_name)
            # A retry must preserve tokens already present in a running init pod.
            from kubernetes import client  # type: ignore[import-untyped]
            # Claim templates are immutable. A retry on a pre-retention workspace
            # must keep its original identity metadata, including absent annotations.
            try:
                existing_set = client.AppsV1Api(api).read_namespaced_stateful_set(statefulset_name, namespace)
            except ApiException as exc:
                if exc.status != 404:
                    raise
            else:
                old = next(claim for claim in existing_set.spec.volume_claim_templates
                           if claim.metadata.name == "workspace")
                desired = next(m for m in manifests if m["kind"] == "StatefulSet")
                metadata = desired["spec"]["volumeClaimTemplates"][0]["metadata"]
                if old.metadata.annotations:
                    metadata["annotations"] = old.metadata.annotations
                else:
                    metadata.pop("annotations", None)
            try:
                existing = client.CoreV1Api(api).read_namespaced_secret(secret_name, namespace)
            except ApiException as exc:
                if exc.status != 404:
                    raise
            else:
                for manifest in manifests:
                    if manifest["kind"] == "Secret" and manifest["metadata"]["name"] == secret_name:
                        manifest.pop("stringData", None)
                        manifest["data"] = existing.data
        for manifest in manifests:
            from kubernetes import utils

            meta = manifest.get("metadata") or {}
            kind = manifest.get("kind", "Resource")
            name = meta.get("name", "unknown")
            _diag("create.apply.begin")
            try:
                utils.create_from_dict(api, data=manifest, namespace=namespace, verbose=False, apply=True)
            except (ApiException, FailToCreateError) as error:
                errors = error.api_exceptions if isinstance(error, FailToCreateError) else [error]
                if kind == "StatefulSet" and any(gpu_capacity.capacity_rejection(e) for e in errors):
                    # An apply may also update an existing workspace. Only a missing controller means no queue.
                    from kubernetes import client

                    try:
                        client.AppsV1Api(api).read_namespaced_stateful_set(name, namespace, _request_timeout=5)
                    except ApiException as lookup:
                        if lookup.status == 404:
                            raise gpu_capacity.CapacityRejected() from error
                        raise
                raise
            _diag("create.apply.success")
            applied.append(f"{kind}/{name}")
        _diag("create.success", resources_count=len(applied))
        return applied
    except gpu_capacity.CapacityRejected:
        raise
    except ConfigException as exc:
        _diag("create.failed.config")
        raise BadGatewayError("Kubernetes configuration could not be loaded") from exc
    except ApiException as exc:
        # Kubernetes errors may echo Secret manifests, including generated tokens.
        _diag("create.failed.api")
        raise BadGatewayError("Kubernetes API request failed while creating Development resources") from exc
    except FailToCreateError as exc:
        _diag("create.failed.apply")
        raise BadGatewayError("Failed to apply Kubernetes resources") from exc
    except Exception as exc:
        _diag("create.failed.unexpected")
        raise BadGatewayError("Failed to apply Development resources") from exc


def delete_code_server_resources(
    *,
    namespace: str,
    statefulset_name: str,
    service_name: str,
    secret_name: str,
) -> str:
    from kubernetes import client
    from kubernetes.client.rest import ApiException

    apps = client.AppsV1Api(api_client())
    core = client.CoreV1Api(api_client())
    net = client.NetworkingV1Api(api_client())
    deleted: list[str] = []

    def _delete(callable_fn: Any, kind: str, name: str) -> None:
        if not (name or "").strip():
            return
        try:
            callable_fn(name=name, namespace=namespace)
            deleted.append(f"{kind}/{name}")
        except ApiException as exc:
            if exc.status != 404:
                raise

    _delete(apps.delete_namespaced_stateful_set, "StatefulSet", statefulset_name)
    _delete(core.delete_namespaced_service, "Service", service_name)
    _delete(core.delete_namespaced_secret, "Secret", secret_name)
    _delete(core.delete_namespaced_secret, "Secret", _image_pull_secret_name(statefulset_name))
    _delete(core.delete_namespaced_config_map, "ConfigMap", _triton_deploy_extension_configmap_name(statefulset_name))
    from app.services.development.task_staging import configmap_name
    _delete(core.delete_namespaced_config_map, "ConfigMap", configmap_name(statefulset_name))
    _delete(net.delete_namespaced_ingress, "Ingress", f"{statefulset_name}-ingress")
    return ", ".join(deleted) if deleted else "No Development resources found to delete."


WORKSPACE_STARTUP_STATUSES = frozenset({
    "creating", "pulling_image", "starting_editor", "image_pull_failed", "image_pull_auth_failed",
})


def _latest_editor_event_reason(core: Any, namespace: str, pod_uid: str) -> str | None:
    from kubernetes.client.rest import ApiException

    try:
        events = core.list_namespaced_event(
            namespace=namespace,
            field_selector=f"involvedObject.uid={pod_uid}",
        ).items
    except ApiException:
        return None
    latest = None
    latest_order = (float("-inf"), False)
    for event in events:
        if event.involved_object.field_path != "spec.containers{code-server}":
            continue
        if event.reason not in {"Pulling", "Pulled", "Failed", "BackOff", "Created", "Started"}:
            continue
        timestamp = (
            getattr(getattr(event, "series", None), "last_observed_time", None)
            or event.last_timestamp or event.event_time or event.metadata.creation_timestamp
        )
        if timestamp is None:
            continue
        # Core events may share a one-second timestamp. Prefer completion on a tie.
        order = (timestamp.timestamp(), event.reason != "Pulling")
        if order > latest_order:
            latest, latest_order = event, order
    return latest.reason if latest is not None else None


WorkspaceStatus = Literal[
    "missing", "creating", "blocked", "ready", "pulling_image", "starting_editor",
    "image_pull_failed", "image_pull_auth_failed",
]


def read_status(namespace: str, statefulset_name: str) -> tuple[WorkspaceStatus, str]:
    from kubernetes import client
    from kubernetes.client.rest import ApiException

    selector = f"app=code-server,workspace={statefulset_name}"
    api = api_client()
    try:
        controller = client.AppsV1Api(api).read_namespaced_stateful_set(
            name=statefulset_name,
            namespace=namespace,
        )
    except ApiException as exc:
        if exc.status == 404:
            return "missing", f"StatefulSet '{statefulset_name}' was not found in namespace '{namespace}'."
        raise
    core = client.CoreV1Api(api)
    pods = core.list_namespaced_pod(
        namespace=namespace,
        label_selector=selector,
    ).items
    if not pods:
        uid = getattr(getattr(controller, "metadata", None), "uid", None)
        if uid and gpu_capacity.requested_gpus(api.sanitize_for_serialization(controller.spec.template.spec)):
            if gpu_capacity.quota_event(core, namespace, uid):
                return "creating", gpu_capacity.QUOTA_WAIT
        return "creating", "Waiting for pod scheduling."
    messages = []
    ready_seen = False
    registry_auth_failed = False
    image_pull_failed = False
    editor_started = False
    pending_image_pods = []
    for pod in pods:
        pod_name = getattr(getattr(pod, "metadata", None), "name", "") or "unknown"
        phase = getattr(getattr(pod, "status", None), "phase", "") or "Unknown"
        for init in getattr(getattr(pod, "status", None), "init_container_statuses", None) or []:
            if getattr(init, "name", "") == "stage-task-inputs":
                state = getattr(init, "state", None)
                terminated = getattr(state, "terminated", None)
                waiting = getattr(state, "waiting", None)
                if (terminated and getattr(terminated, "exit_code", 0) != 0) or (
                    waiting and getattr(waiting, "reason", "") in {
                        "CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull",
                    }
                ):
                    previous = getattr(getattr(init, "last_state", None), "terminated", None)
                    failure = terminated or previous
                    if getattr(failure, "exit_code", 0) == UNVERSIONED_INPUT_CHANGED:
                        message = getattr(failure, "message", None) or ""
                        if message.startswith(UNVERSIONED_INPUT_MESSAGE + " "):
                            return "blocked", message
                        return "blocked", (
                            "An unversioned task input changed or disappeared. Submit a new handoff revision."
                        )
                    return "blocked", "Task input staging failed; check source access and hashes, then retry."
        conditions = getattr(getattr(pod, "status", None), "conditions", None) or []
        ready = any(
            getattr(c, "type", "") == "Ready" and getattr(c, "status", "") == "True"
            for c in conditions
        )
        ready_seen = ready_seen or ready
        if phase == "Pending" and (waiting_gpu := gpu_capacity.waiting_message(api.sanitize_for_serialization(pod))):
            messages.append(waiting_gpu)
            continue
        editor = next(
            (container for container in getattr(pod.status, "container_statuses", None) or []
             if container.name == "code-server"),
            None,
        )
        editor_state = getattr(editor, "state", None)
        waiting = getattr(editor_state, "waiting", None)
        editor_started |= getattr(editor_state, "running", None) is not None
        if getattr(waiting, "reason", "") in {"ErrImagePull", "ImagePullBackOff"}:
            image_pull_failed = True
            message = (getattr(waiting, "message", None) or "").lower()
            registry_auth_failed |= any(
                marker in message
                for marker in ("unauthorized", "authentication required", "insufficient_scope")
            )
        elif phase == "Pending" and (editor is None or waiting is not None):
            pod_uid = getattr(getattr(pod, "metadata", None), "uid", None)
            if pod_uid:
                pending_image_pods.append(pod_uid)
        messages.append(f"{pod_name}: {phase} ({'Ready' if ready else 'Not Ready'})")
    details = "; ".join(messages)
    if ready_seen:
        return "ready", details
    if registry_auth_failed:
        return "image_pull_auth_failed", details
    if image_pull_failed:
        return "image_pull_failed", details
    if editor_started:
        return "starting_editor", details
    for uid in pending_image_pods:
        reason = _latest_editor_event_reason(core, namespace, uid)
        if reason == "Pulling":
            return "pulling_image", details
        if reason in {"Pulled", "Created", "Started"}:
            return "starting_editor", details
    return "creating", details


def workspace_url(
    namespace: str,
    service_name: str,
) -> str:
    return f"http://{service_name}.{namespace}.svc.cluster.local:8080"


def _ensure_namespace(api: Any, namespace: str) -> None:
    from kubernetes import client
    from kubernetes.client.rest import ApiException

    if is_running_in_cluster() and in_cluster_namespace() == (namespace or "").strip():
        return

    v1 = client.CoreV1Api(api)
    try:
        v1.create_namespace(client.V1Namespace(metadata=client.V1ObjectMeta(name=namespace)))
    except ApiException as exc:
        if exc.status != 409:
            raise


def _manifests(
    request: CreateCodeServerRequest,
    namespace: str,
    statefulset_name: str,
    service_name: str,
    secret_name: str,
    *,
    runtime_class_name: str | None = None,
) -> list[dict[str, Any]]:
    labels = {"app": "code-server", "workspace": statefulset_name}
    manifests = [
        _secret_manifest(namespace, secret_name, statefulset_name),
        _triton_deploy_extension_configmap(namespace, statefulset_name),
        _statefulset_manifest(
            request,
            namespace,
            statefulset_name,
            service_name,
            labels,
            secret_name=secret_name,
            runtime_class_name=runtime_class_name,
        ),
        _service_manifest(namespace, service_name, labels),
    ]
    if request.dockerconfigjson:
        manifests.insert(0, _image_pull_secret_manifest(request, namespace, statefulset_name))
    return manifests


def _secret_manifest(namespace: str, secret_name: str, statefulset_name: str) -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": secret_name, "namespace": namespace},
        "type": "Opaque",
        "stringData": {
            "AUTH_MODE": "triton-control-proxy", "S3_PROFILE_TOKEN": secrets.token_urlsafe(32),
            tracking.TRACKING_TOKEN_KEY: secrets.token_urlsafe(32),
            workspace_access.TOKEN_KEY: secrets.token_urlsafe(32),
            deployment_access.TOKEN_KEY: deployment_access.create_token(namespace, statefulset_name),
        },
    }


def enable_mlflow_tracking(namespace: str, statefulset_name: str, secret_name: str) -> None:
    """Upgrade an existing workspace in place, preserving its PVC and S3 token."""
    from kubernetes import client

    core = client.CoreV1Api(api_client())
    secret = core.read_namespaced_secret(secret_name, namespace)
    missing_tokens = {}
    if not (secret.data or {}).get(tracking.TRACKING_TOKEN_KEY):
        missing_tokens[tracking.TRACKING_TOKEN_KEY] = secrets.token_urlsafe(32)
    if not (secret.data or {}).get(deployment_access.TOKEN_KEY):
        missing_tokens[deployment_access.TOKEN_KEY] = deployment_access.create_token(namespace, statefulset_name)
    if missing_tokens:
        core.patch_namespaced_secret(secret_name, namespace, {
            "stringData": missing_tokens,
        })
    client.AppsV1Api(api_client()).patch_namespaced_stateful_set(statefulset_name, namespace, {
        "spec": {"template": {"spec": {"containers": [{
            "name": "code-server", "env": [
                {"name": "TRITON_CONTROL_URL", "value": tracking.control_url(), "valueFrom": None},
                {"name": deployment_access.TOKEN_KEY, "value": None, "valueFrom": {"secretKeyRef": {
                    "name": secret_name, "key": deployment_access.TOKEN_KEY,
                }}},
                {"name": "MLFLOW_TRACKING_URI", "value": tracking.tracking_uri(
                    "workspaces", namespace, statefulset_name,
                ), "valueFrom": None},
                {"name": "MLFLOW_TRACKING_TOKEN", "value": None, "valueFrom": {"secretKeyRef": {
                    "name": secret_name, "key": tracking.TRACKING_TOKEN_KEY,
                }}},
            ],
        }]}}},
    })



def enable_argo_access(namespace: str, statefulset_name: str, secret_name: str) -> None:
    """Add managed Argo access without rotating other credentials or touching PVCs."""
    from kubernetes import client

    core = client.CoreV1Api(api_client())
    secret = core.read_namespaced_secret(secret_name, namespace)
    if not (secret.data or {}).get(workspace_access.TOKEN_KEY):
        core.patch_namespaced_secret(secret_name, namespace, {
            "stringData": {workspace_access.TOKEN_KEY: secrets.token_urlsafe(32)},
        })
    environment = workspace_access.environment(namespace, statefulset_name, secret_name)
    # Strategic merge must clear the alternate field on any existing env entry.
    for item in environment:
        item["value" if "valueFrom" in item else "valueFrom"] = None
    client.AppsV1Api(api_client()).patch_namespaced_stateful_set(statefulset_name, namespace, {
        "spec": {"template": {"spec": {"containers": [{"name": "code-server", "env": environment}]}}},
    })


def _statefulset_manifest(
    request: CreateCodeServerRequest,
    namespace: str,
    statefulset_name: str,
    service_name: str,
    labels: dict[str, str],
    *,
    secret_name: str | None = None,
    runtime_class_name: str | None = None,
) -> dict[str, Any]:
    if request.image_has_code_server:
        binary_setup = (
            "CODE_SERVER_BIN=$(command -v code-server || true); "
            "if [ -z \"$CODE_SERVER_BIN\" ]; then "
            "echo 'Error: image_has_code_server=true but code-server is not available in PATH.' >&2; "
            "exit 1; "
            "fi; "
        )
    else:
        version = _code_server_version()
        version_arg = f"--version {shlex.quote(version)} " if version else ""
        binary_setup = (
            "CODE_SERVER_BIN=$CODE_SERVER_RUNTIME/bin/code-server; "
            "if [ ! -x \"$CODE_SERVER_BIN\" ]; then "
            "curl -fsSL https://code-server.dev/install.sh | "
            f"sh -s -- {version_arg}--method=standalone --prefix=\"$CODE_SERVER_RUNTIME\"; "
            "fi; "
        )

    hf_builder_setup = _hf_builder_setup_command() if request.install_hf_builder else ""
    mlflow_setup = mlflow_setup_command(request) if request.install_mlflow else ""
    python_settings = (
        '\"python.defaultInterpreterPath\":\"python3\",'
        if request.install_hf_builder or request.install_mlflow else ""
    )
    jupyter_setup = (
        'if ! "$CODE_SERVER_BIN" --extensions-dir "$CODE_SERVER_EXTENSIONS" '
        "--list-extensions | grep -qx 'ms-toolsai.jupyter'; then "
        '"$CODE_SERVER_BIN" --extensions-dir "$CODE_SERVER_EXTENSIONS" '
        "--install-extension ms-toolsai.jupyter || "
        "echo 'Warning: failed to install ms-toolsai.jupyter extension' >&2; "
        "fi; "
    ) if request.install_hf_builder or request.install_mlflow else ""
    startup_command = (
        f"CODE_SERVER_RUNTIME={_CODE_SERVER_RUNTIME}; "
        "CODE_SERVER_EXTENSIONS=$CODE_SERVER_RUNTIME/extensions; "
        "mkdir -p \"$HOME/.local/bin\"; "
        "export PATH=\"$HOME/.local/bin:$PATH\"; "
        "for shell_rc in \"$HOME/.profile\" \"$HOME/.bashrc\"; do "
        "touch \"$shell_rc\" 2>/dev/null || continue; "
        "if ! grep -qx 'export PATH=\"$HOME/.local/bin:$PATH\"' \"$shell_rc\" 2>/dev/null; then "
        "printf '%s\n' 'export PATH=\"$HOME/.local/bin:$PATH\"' >> \"$shell_rc\"; "
        "fi; "
        "done; "
        "mkdir -p \"$CODE_SERVER_RUNTIME/bin\" "
        "\"$CODE_SERVER_RUNTIME/user-data/User\" "
        "\"$CODE_SERVER_RUNTIME/extensions\"; "
        + binary_setup
        + mlflow_setup
        + hf_builder_setup
        +
        'CODE_SERVER_ENTRY=$(readlink -f "$CODE_SERVER_BIN"); '
        'CODE_SERVER_ROOT=$(dirname "$(dirname "$CODE_SERVER_ENTRY")"); '
        'CODE_SERVER_NODE="$CODE_SERVER_ROOT/lib/node"; '
        'if [ ! -x "$CODE_SERVER_NODE" ]; then CODE_SERVER_NODE=$(command -v node); fi; '
        '"$CODE_SERVER_NODE" /opt/triton-control/extensions/triton-deploy/code-server-s3-dnd.js '
        '"$CODE_SERVER_ROOT" || { echo "Error: S3 drag-and-drop setup failed." >&2; exit 1; }; '
        "PERSISTENT_SETTINGS=/workspace/.triton-control/code-server-settings.json; "
        "PERSISTENT_EXTENSIONS=/workspace/.triton-control/code-server-extensions; "
        "DEFAULT_SETTINGS='{\"workbench.startupEditor\":\"none\","
        "\"window.restoreWindows\":\"none\","
        "\"security.workspace.trust.enabled\":false,"
        "\"security.workspace.trust.startupPrompt\":\"never\","
        "\"s3x.forcePathStyle\":true,"
        f"{python_settings}"
        f"\"workbench.colorTheme\":\"{request.theme}\"}}'; "
        "if mkdir -p /workspace/.triton-control \"$PERSISTENT_EXTENSIONS\" 2>/dev/null && "
        "touch \"$PERSISTENT_SETTINGS\" 2>/dev/null; then "
        "if [ ! -s \"$PERSISTENT_SETTINGS\" ]; then "
        "printf '%s\n' \"$DEFAULT_SETTINGS\" > \"$PERSISTENT_SETTINGS\"; "
        "fi; "
        "ln -sf \"$PERSISTENT_SETTINGS\" \"$CODE_SERVER_RUNTIME/user-data/User/settings.json\"; "
        "CODE_SERVER_EXTENSIONS=$PERSISTENT_EXTENSIONS; "
        "else "
        "printf '%s\n' \"$DEFAULT_SETTINGS\" > \"$CODE_SERVER_RUNTIME/user-data/User/settings.json\"; "
        "fi; "
        "TRITON_DEPLOY_EXTENSION_B64=/opt/triton-control/extensions/triton-deploy/"
        "triton-control-deploy.vsix.b64; "
        "TRITON_DEPLOY_EXTENSION_VSIX=$CODE_SERVER_RUNTIME/triton-control-deploy.vsix; "
        "if [ -f \"$TRITON_DEPLOY_EXTENSION_B64\" ]; then "
        "base64 -d \"$TRITON_DEPLOY_EXTENSION_B64\" > \"$TRITON_DEPLOY_EXTENSION_VSIX\" 2>/dev/null || "
        "base64 --decode \"$TRITON_DEPLOY_EXTENSION_B64\" > \"$TRITON_DEPLOY_EXTENSION_VSIX\"; "
        "fi; "
        "if ! \"$CODE_SERVER_BIN\" "
        "--extensions-dir \"$CODE_SERVER_EXTENSIONS\" "
        "--list-extensions | grep -qx 'ms-python.python'; then "
        "\"$CODE_SERVER_BIN\" "
        "--extensions-dir \"$CODE_SERVER_EXTENSIONS\" "
        "--install-extension ms-python.python || "
        "echo 'Warning: failed to install ms-python.python extension' >&2; "
        "fi; "
        + jupyter_setup
        +
        "if [ -f \"$TRITON_DEPLOY_EXTENSION_VSIX\" ]; then "
        "\"$CODE_SERVER_BIN\" "
        "--extensions-dir \"$CODE_SERVER_EXTENSIONS\" "
        "--uninstall-extension triton-control.triton-control-deploy >/dev/null 2>&1 || true; "
        "\"$CODE_SERVER_BIN\" "
        "--extensions-dir \"$CODE_SERVER_EXTENSIONS\" "
        "--install-extension \"$TRITON_DEPLOY_EXTENSION_VSIX\" --force || "
        "{ echo 'Error: failed to install Triton deploy extension' >&2; exit 1; }; "
        "if ! \"$CODE_SERVER_BIN\" "
        "--extensions-dir \"$CODE_SERVER_EXTENSIONS\" "
        "--list-extensions | grep -qx 'triton-control.triton-control-deploy'; then "
        "echo 'Error: Triton deploy extension was not installed.' >&2; "
        "\"$CODE_SERVER_BIN\" --extensions-dir \"$CODE_SERVER_EXTENSIONS\" --list-extensions >&2; "
        "exit 1; "
        "fi; "
        "fi; "
        "rm -f \"$CODE_SERVER_EXTENSIONS/.obsolete\"; "
        "if [ -w /workspace ] && [ ! -e /workspace/README.md ]; then "
        "printf '%s\n' '# Workspace' '' "
        "'This persistent workspace is managed by Triton Control.' "
        "> /workspace/README.md; "
        "fi; "
        "if [ ! -e /workspace/.triton-control/workspace.code-workspace ]; then "
        "printf '%s\\n' '{\"folders\":[{\"path\":\"/workspace\",\"name\":\"workspace\"}]}' "
        "> /workspace/.triton-control/workspace.code-workspace; "
        "fi; "
        "exec \"$CODE_SERVER_BIN\" --bind-addr 0.0.0.0:8080 --auth none "
        "--reconnection-grace-time 30 "
        "--disable-workspace-trust "
        "--enable-proposed-api triton-control.triton-control-deploy "
        "--user-data-dir \"$CODE_SERVER_RUNTIME/user-data\" "
        "--extensions-dir \"$CODE_SERVER_EXTENSIONS\" "
        "/workspace/.triton-control/workspace.code-workspace"
    )

    pod_spec: dict[str, Any] = {
        "serviceName": service_name,
        "replicas": 1,
        "selector": {"matchLabels": labels},
        "template": {
            "metadata": {"labels": labels},
            "spec": {
                "automountServiceAccountToken": False,
                "securityContext": {
                    "runAsNonRoot": True,
                    "runAsUser": 10001,
                    "runAsGroup": 10001,
                    "fsGroup": 10001,
                    "seccompProfile": {"type": "RuntimeDefault"},
                },
                "containers": [
                    {
                        "name": "code-server",
                        "image": request.image,
                        "imagePullPolicy": "IfNotPresent",
                        "securityContext": {
                            "allowPrivilegeEscalation": False,
                            "readOnlyRootFilesystem": False,
                            "capabilities": {"drop": ["ALL"]},
                        },
                        "env": workspace_access.environment(
                            namespace, statefulset_name, secret_name or f"{statefulset_name}-secret",
                        ) + [
                            {
                                "name": "TRITON_CONTROL_URL",
                                "value": tracking.control_url(),
                            },
                            {
                                "name": deployment_access.TOKEN_KEY,
                                "valueFrom": {"secretKeyRef": {
                                    "name": secret_name or f"{statefulset_name}-secret",
                                    "key": deployment_access.TOKEN_KEY,
                                }},
                            },
                            {
                                "name": "MLFLOW_TRACKING_URI",
                                "value": tracking.tracking_uri("workspaces", namespace, statefulset_name),
                            },
                            {
                                "name": "MLFLOW_TRACKING_TOKEN",
                                "valueFrom": {"secretKeyRef": {
                                    "name": secret_name or f"{statefulset_name}-secret",
                                    "key": tracking.TRACKING_TOKEN_KEY,
                                }},
                            },
                            {
                                "name": "TRITON_CONTROL_PROFILE_URL",
                                "value": (
                                    tracking.control_url()
                                    + f"/api/development/workspace-s3-profiles/{namespace}/{statefulset_name}"
                                ),
                            },
                            {
                                "name": "TRITON_CONTROL_PROFILE_TOKEN",
                                "valueFrom": {"secretKeyRef": {
                                    "name": secret_name or f"{statefulset_name}-secret",
                                    "key": "S3_PROFILE_TOKEN",
                                }},
                            },
                            {"name": "HOME", "value": "/workspace"},
                            {"name": "XDG_CONFIG_HOME", "value": "/workspace/.config"},
                            {"name": "XDG_DATA_HOME", "value": "/workspace/.local/share"},
                            {"name": "XDG_CACHE_HOME", "value": "/workspace/.cache"},
                            {"name": "VSCODE_RECONNECTION_GRACE_TIME", "value": "30000"},
                            {"name": "NODE_TLS_REJECT_UNAUTHORIZED", "value": "1"},
                        ],
                        "ports": [{"name": "http", "containerPort": 8080}],
                        "startupProbe": {
                            "httpGet": {"path": "/", "port": "http"},
                            "periodSeconds": 5,
                            "failureThreshold": 120,
                        },
                        "readinessProbe": {
                            "httpGet": {"path": "/", "port": "http"},
                            "periodSeconds": 5,
                            "failureThreshold": 3,
                        },
                        "command": ["/bin/sh", "-c"],
                        "args": [
                            startup_command,
                        ],
                        "volumeMounts": [
                            {"name": "workspace", "mountPath": "/workspace"},
                            # Kubernetes emptyDir mount, not a host temp file.
                            {"name": "code-server-runtime", "mountPath": _CODE_SERVER_RUNTIME},
                            {
                                "name": "triton-deploy-extension",
                                "mountPath": "/opt/triton-control/extensions/triton-deploy",
                                "readOnly": True,
                            },
                        ],
                    },
                ],
                "volumes": [
                    {
                        "name": "triton-deploy-extension",
                        "configMap": {"name": _triton_deploy_extension_configmap_name(statefulset_name)},
                    },
                    {
                        "name": "code-server-runtime",
                        "emptyDir": {},
                    },
                ],
            },
        },
        "volumeClaimTemplates": [
            {
                "metadata": {"name": "workspace"},
                "spec": {
                    "accessModes": ["ReadWriteOnce"],
                    "resources": {"requests": {"storage": request.storage_size}},
                },
            },
        ],
    }
    image_pull_secret = _image_pull_secret_name(statefulset_name)
    if request.dockerconfigjson:
        pod_spec["template"]["spec"]["imagePullSecrets"] = [{"name": image_pull_secret}]
    if runtime_class_name:
        pod_spec["template"]["spec"]["runtimeClassName"] = runtime_class_name
    resources = _resources(request)
    if resources:
        pod_spec["template"]["spec"]["containers"][0]["resources"] = resources
    return {
        "apiVersion": "apps/v1",
        "kind": "StatefulSet",
        "metadata": {"name": statefulset_name, "namespace": namespace},
        "spec": pod_spec,
    }


def _hf_builder_setup_command() -> str:
    """Make the builder importable in normal workspace Python and notebook kernels."""
    configured_version = hf_builder_version()
    requirement = f"triton-hf-builder=={configured_version}"
    user_site = shlex.quote("import site; assert site.ENABLE_USER_SITE; print(site.getusersitepackages())")
    check_code = (
        "import triton_hf_builder, ipykernel, numpy, os; from importlib.metadata import version; "
        "from packaging.version import Version; "
        "from packaging.requirements import Requirement; "
        f"assert Version(version('triton-hf-builder')) == Version({configured_version!r}); "
        "assert numpy.__version__ in Requirement(os.environ['HF_BUILDER_NUMPY_REQUIREMENT']).specifier"
    )
    check = shlex.quote(check_code)
    return (
        f"HF_BUILDER_USER_SITE=$(python3 -c {user_site}) || "
        "{ echo 'Error: HF Triton Builder requires Python user-site packages to be enabled.' >&2; exit 1; }; "
        'export PYTHONPATH="$HF_BUILDER_USER_SITE${PYTHONPATH:+:$PYTHONPATH}"; '
        f"HF_BUILDER_NUMPY_REQUIREMENT=$(python3 -c {shlex.quote(NUMPY_REQUIREMENT_SCRIPT)}) || "
        "{ echo 'Error: could not read the image NumPy requirements.' >&2; exit 1; }; "
        "export HF_BUILDER_NUMPY_REQUIREMENT; "
        f"if ! python3 -c {check} >/dev/null 2>&1; then "
        f"if ! (python3 -c {shlex.quote(NUMPY_REPAIR_SCRIPT)} && "
        f"PIP_BREAK_SYSTEM_PACKAGES=1 python3 -m pip install {shlex.join(USER_INSTALL_FLAGS)} "
        f"--disable-pip-version-check {shlex.quote(requirement)} 'ipykernel>=6,<8' "
        '\"$HF_BUILDER_NUMPY_REQUIREMENT\" && '
        f"python3 -c {check}); then "
        "echo 'Error: HF Triton Builder setup failed. Use an image with Python 3.10+, pip and user-site packages, "
        "allow PyPI access, or disable Install HF Triton Builder when creating the workspace.' >&2; "
        "exit 1; "
        "fi; "
        "fi; "
        "if ! python3 -m ipykernel install --user --name triton-control "
        "--display-name 'Python (Triton Control)' --env PYTHONPATH \"$PYTHONPATH\"; then "
        "echo 'Error: failed to register the Triton Control notebook kernel.' >&2; exit 1; "
        "fi; "
        "export TRITON_CONTROL_HF_BUILDER_PYTHON=python3; "
        'export PATH="$HF_BUILDER_USER_SITE/bin:$PATH"; '
    )


def _code_server_version() -> str:
    return os.getenv("DEVELOPMENT_CODE_SERVER_VERSION", _DEFAULT_CODE_SERVER_VERSION).strip()


def _triton_deploy_extension_configmap(namespace: str, statefulset_name: str) -> dict[str, Any]:
    extension_dir = _triton_deploy_extension_dir()
    package_json = json.loads((extension_dir / "package.json").read_text(encoding="utf-8"))
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "data": {
            "code-server-s3-dnd.js": (extension_dir / "code-server-s3-dnd.js").read_text(encoding="utf-8"),
            "triton-control-deploy.vsix.b64": _triton_deploy_extension_vsix_b64(extension_dir, package_json),
        },
        "immutable": False,
        "metadata": {
            "name": _triton_deploy_extension_configmap_name(statefulset_name),
            "namespace": namespace,
            "labels": {
                "app": "code-server",
                "workspace": statefulset_name,
                "extension": package_json.get("name", "triton-control-deploy"),
            },
        },
    }


def _triton_deploy_extension_vsix_b64(extension_dir: Path, package_json: dict[str, Any]) -> str:
    files = {
        "extension/package.json": (extension_dir / "package.json").read_text(encoding="utf-8"),
        "extension/endpoint-config.js": (extension_dir / "endpoint-config.js").read_text(encoding="utf-8"),
        "extension/extension.js": (extension_dir / "extension.js").read_text(encoding="utf-8"),
        "extension/hf-builder.js": (extension_dir / "hf-builder.js").read_text(encoding="utf-8"),
        "extension/hf-builder-client.js": (extension_dir / "hf-builder-client.js").read_text(encoding="utf-8"),
        "extension/profile-api.js": (extension_dir / "profile-api.js").read_text(encoding="utf-8"),
        "extension/s3-browser.js": (extension_dir / "s3-browser.js").read_text(encoding="utf-8"),
        "extension/conversion-exports.js": (extension_dir / "conversion-exports.js").read_text(encoding="utf-8"),
        "extension/s3-client.js": (extension_dir / "s3-client.js").read_text(encoding="utf-8"),
        "extension/s3-filesystem.js": (extension_dir / "s3-filesystem.js").read_text(encoding="utf-8"),
        "extension/s3-transfers.js": (extension_dir / "s3-transfers.js").read_text(encoding="utf-8"),
        "extension/s3-files.js": (extension_dir / "s3-files.js").read_text(encoding="utf-8"),
        "extension/scaffold.js": (extension_dir / "scaffold.js").read_text(encoding="utf-8"),
        "extension/workspace-repositories.js": (
            extension_dir / "workspace-repositories.js"
        ).read_text(encoding="utf-8"),
        "extension/resources/triton-control.svg": (extension_dir / "resources" / "triton-control.svg").read_text(
            encoding="utf-8",
        ),
        "extension/README.md": (extension_dir / "README.md").read_text(encoding="utf-8"),
        "extension.vsixmanifest": _triton_deploy_vsix_manifest(package_json),
        "[Content_Types].xml": _vsix_content_types(),
    }
    for module in (
        "build-client.js", "build-snapshot.js", "serving-build.js", "publish-folder.js",
        "publish-workflow.js", "resource-prompt.js", "validation-poller.js",
    ):
        files["extension/" + module] = (extension_dir / module).read_text(encoding="utf-8")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _triton_deploy_vsix_manifest(package_json: dict[str, Any]) -> str:
    name = str(package_json.get("name", "triton-control-deploy"))
    version = str(package_json.get("version", "0.1.0"))
    publisher = str(package_json.get("publisher", "triton-control"))
    display_name = str(package_json.get("displayName", name))
    description = str(package_json.get("description", display_name))
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<PackageManifest Version="2.0.0" '
        'xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011" '
        'xmlns:d="http://schemas.microsoft.com/developer/vsx-schema-design/2011">\n'
        "  <Metadata>\n"
        f'    <Identity Language="en-US" Id="{html.escape(name)}" '
        f'Version="{html.escape(version)}" Publisher="{html.escape(publisher)}" />\n'
        f"    <DisplayName>{html.escape(display_name)}</DisplayName>\n"
        f'    <Description xml:space="preserve">{html.escape(description)}</Description>\n'
        "    <Categories>Other</Categories>\n"
        "  </Metadata>\n"
        "  <Installation>\n"
        '    <InstallationTarget Id="Microsoft.VisualStudio.Code" />\n'
        "  </Installation>\n"
        "  <Dependencies />\n"
        "  <Assets>\n"
        '    <Asset Type="Microsoft.VisualStudio.Code.Manifest" '
        'Path="extension/package.json" Addressable="true" />\n'
        "  </Assets>\n"
        "</PackageManifest>\n"
    )


def _vsix_content_types() -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        '  <Default Extension="json" ContentType="application/json" />\n'
        '  <Default Extension="js" ContentType="application/javascript" />\n'
        '  <Default Extension="md" ContentType="text/markdown" />\n'
        '  <Default Extension="svg" ContentType="image/svg+xml" />\n'
        '  <Default Extension="vsixmanifest" ContentType="text/xml" />\n'
        "</Types>\n"
    )


def _triton_deploy_extension_configmap_name(statefulset_name: str) -> str:
    suffix = "-triton-deploy-ext"
    return f"{statefulset_name[:63 - len(suffix)].rstrip('-')}{suffix}"


def _triton_deploy_extension_dir() -> Path:
    candidates = _triton_deploy_extension_dir_candidates()
    for candidate in candidates:
        if (candidate / "extension.js").is_file() and (candidate / "package.json").is_file():
            return candidate
    paths = ", ".join(str(candidate) for candidate in candidates)
    raise FileNotFoundError(f"Triton deploy Development extension files were not found in: {paths}")


def _triton_deploy_extension_dir_candidates() -> list[Path]:
    candidates: list[Path] = []
    configured = os.getenv("TRITON_DEPLOY_CODE_SERVER_EXTENSION_DIR", "").strip()
    if configured:
        # Double-quoted Windows paths in .env can turn "\t" into a tab.
        configured_path = Path(configured.replace("\t", "\\t"))
        candidates.append(configured_path)
        candidates.append(configured_path / "triton-deploy")
    candidates.append(Path(__file__).resolve().parents[4] / "code-server-extensions" / "triton-deploy")
    candidates.append(Path("/opt/code-server-extensions/triton-deploy"))
    return candidates


def _service_manifest(namespace: str, service_name: str, labels: dict[str, str]) -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": service_name, "namespace": namespace},
        "spec": {
            "selector": labels,
            "ports": [{"name": "http", "port": 8080, "targetPort": 8080}],
        },
    }


def _image_pull_secret_manifest(
    request: CreateCodeServerRequest,
    namespace: str,
    statefulset_name: str,
) -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": _image_pull_secret_name(statefulset_name), "namespace": namespace},
        "type": "kubernetes.io/dockerconfigjson",
        "stringData": {".dockerconfigjson": request.dockerconfigjson or ""},
    }


def _image_pull_secret_name(statefulset_name: str) -> str:
    suffix = "-pull-secret"
    return f"{statefulset_name[:63 - len(suffix)].rstrip('-')}{suffix}"


def _resources(request: CreateCodeServerRequest) -> dict[str, Any]:
    cpu_req = (request.cpu or "").strip()
    cpu_lim = (request.cpu_limit or "").strip() or cpu_req
    mem_req = (request.memory or "").strip()
    mem_lim = (request.memory_limit or "").strip() or mem_req
    gpu = request.gpu_count if (request.gpu_count is not None and request.gpu_count > 0) else 0
    resources: dict[str, Any] = {}
    if cpu_req or mem_req:
        resources["requests"] = {}
        if cpu_req:
            resources["requests"]["cpu"] = cpu_req
        if mem_req:
            resources["requests"]["memory"] = mem_req
    if cpu_lim or mem_lim or gpu:
        resources["limits"] = {}
        if cpu_lim:
            resources["limits"]["cpu"] = cpu_lim
        if mem_lim:
            resources["limits"]["memory"] = mem_lim
        if gpu:
            resources["limits"]["nvidia.com/gpu"] = str(gpu)
    return resources


def _api_error(exc: Exception) -> str:
    reason = (getattr(exc, "reason", "") or "").strip()
    body = (getattr(exc, "body", "") or "").strip()
    status = getattr(exc, "status", None)
    details = f"{reason} - {body}" if reason and body else reason or body or "Kubernetes API request failed"
    return f"Kubernetes API error {status}: {details}" if status else details
