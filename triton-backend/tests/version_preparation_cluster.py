"""Opt-in Kubernetes workspace fixture for the two-task version preparation test."""

import json
import subprocess
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4


@contextmanager
def workspace_pvc(files: Path, context: str, image: str):
    """The exported bytes come from a PVC which is deleted before Task 2 begins."""
    namespace = "version-preparation-" + uuid4().hex[:12]
    cluster = ["kubectl", "--context", context]
    subprocess.run([*cluster, "create", "namespace", namespace], check=True, capture_output=True)
    kubectl = [*cluster, "-n", namespace]
    try:
        volume = {
            "apiVersion": "v1",
            "kind": "PersistentVolumeClaim",
            "metadata": {"name": "conversion"},
            "spec": {"accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": "8Mi"}}},
        }
        pod = {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {"name": "workspace"},
            "spec": {
                "automountServiceAccountToken": False,
                "restartPolicy": "Never",
                "securityContext": {"fsGroup": 10001},
                "containers": [
                    {
                        "name": "workspace",
                        "image": image,
                        "imagePullPolicy": "IfNotPresent",
                        "command": ["sleep", "180"],
                        "volumeMounts": [{"name": "conversion", "mountPath": "/conversion"}],
                    }
                ],
                "volumes": [{"name": "conversion", "persistentVolumeClaim": {"claimName": "conversion"}}],
            },
        }
        for resource in (volume, pod):
            subprocess.run(
                [*kubectl, "create", "-f", "-"], input=json.dumps(resource).encode(), check=True, capture_output=True
            )
        subprocess.run(
            [*kubectl, "wait", "pod/workspace", "--for=condition=Ready", "--timeout=90s"],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [*kubectl, "cp", str(files / "iris"), "workspace:/conversion/iris"], check=True, capture_output=True
        )

        def read(path: Path) -> bytes:
            return subprocess.check_output(
                [*kubectl, "exec", "workspace", "--", "cat", "/conversion/" + path.relative_to(files).as_posix()]
            )

        yield read
        subprocess.run(
            [*kubectl, "delete", "pod/workspace", "--wait=true", "--grace-period=1"], check=True, capture_output=True
        )
        subprocess.run(
            [*kubectl, "delete", "pvc/conversion", "--wait=true", "--timeout=90s"], check=True, capture_output=True
        )
    finally:
        subprocess.run(
            [*cluster, "delete", "namespace", namespace, "--wait=true", "--timeout=120s"],
            check=True,
            capture_output=True,
        )
