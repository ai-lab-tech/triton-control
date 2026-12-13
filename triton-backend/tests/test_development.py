"""Unit tests for per-user Development workspace behavior."""

import asyncio
import base64
import io
import json
import os
import subprocess
import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import ANY, patch

import httpx
from fastapi import Response
from kubernetes.client.rest import ApiException  # type: ignore[import-untyped]

from app.api import development_api as code_server_api
from app.db.entities import UserEntity
from app.exceptions import BadGatewayError, BadRequestError, ForbiddenError, NotFoundError
from app.schemas import CreateCodeServerRequest
from app.services.development import kubernetes as k8s
from app.services.development import proxy as code_proxy
from app.services.development import workspaces


class HfBuilderStartupTests(unittest.TestCase):
    def setUp(self) -> None:
        configuration = patch.dict(os.environ, {"DEVELOPMENT_HF_BUILDER_VERSION": ""})
        configuration.start()
        self.addCleanup(configuration.stop)

    def _environment(self) -> tuple[Path, dict[str, str]]:
        temporary = tempfile.TemporaryDirectory(prefix="hf builder startup ")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        binary_dir = root / "bin"
        binary_dir.mkdir()
        python = binary_dir / "python3"
        python.write_text(
            '#!/bin/sh\n'
            'printf "%s|%s\\n" "$0 $*" "$PYTHONPATH" >> "$HF_TEST_LOG"\n'
            'if [ "$1" = "-c" ]; then\n'
            '  case "$2" in\n'
            '    *numpy-repair-*) exit 0;;\n'
            '    *getusersitepackages*) printf "%s" "$HF_TEST_USER_SITE";;\n'
            '    *"requires(\x27tritonserver\x27)"*) printf "%s" "numpy<2";;\n'
            '    *) test -f "$0.ready";;\n'
            '  esac\n'
            'elif [ "$2" = "pip" ]; then\n'
            '  if [ "$HF_TEST_PIP_FAIL" = "1" ]; then exit 1; fi\n'
            '  touch "$0.ready"\n'
            'elif [ "$2" = "ipykernel" ]; then\n'
            '  if [ "$HF_TEST_KERNEL_FAIL" = "1" ]; then exit 1; fi\n'
            '  printf "%s" "$0" > "$HF_TEST_KERNEL"\n'
            'else exit 1; fi\n',
            encoding="utf-8",
        )
        python.chmod(0o755)
        return root, {
            **os.environ,
            "PATH": f"{binary_dir}:{os.environ['PATH']}",
            "CODE_SERVER_RUNTIME": str(root / "runtime"),
            "HF_TEST_LOG": str(root / "calls"),
            "HF_TEST_PIP_FAIL": "0",
            "HF_TEST_KERNEL_FAIL": "0",
            "HF_TEST_KERNEL": str(root / "kernel-python"),
            "HF_TEST_USER_SITE": str(root / "user-site"),
            "PYTHONPATH": "/opt/tritonserver/backends/dali/wheel/dali",
        }

    def _run_setup(self, environment: dict[str, str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["/bin/sh", "-c", k8s._hf_builder_setup_command()
             + 'printf "%s" "$TRITON_CONTROL_HF_BUILDER_PYTHON"'],
            env=environment, capture_output=True, text=True, timeout=10,
        )

    def test_Setup_InstallsForDefaultPythonAndRegistersSameNotebookInterpreter(self) -> None:
        # Arrange
        root, environment = self._environment()

        # Act
        first = self._run_setup(environment)
        second = self._run_setup(environment)

        # Assert
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(first.stdout, "python3")
        self.assertEqual(second.stdout, first.stdout)
        calls = (root / "calls").read_text()
        self.assertEqual(calls.count("-m pip install"), 1)
        self.assertIn("-m pip install --user", calls)
        self.assertIn("--upgrade --force-reinstall", calls)
        self.assertIn("numpy<2", calls)
        expected_path = environment["HF_TEST_USER_SITE"] + ":" + environment["PYTHONPATH"]
        self.assertIn("|" + expected_path, calls)
        self.assertIn("--env PYTHONPATH " + expected_path, calls)
        self.assertNotIn("--break-system-packages", calls)
        self.assertIn("triton-hf-builder", calls)
        tested_version = Path(k8s.__file__).with_name("hf-builder-version.txt").read_text().strip()
        self.assertIn(f"triton-hf-builder=={tested_version}", calls)
        self.assertIn("ipykernel>=6,<8", calls)
        self.assertIn("-m ipykernel install --user --name triton-control", calls)
        self.assertEqual((root / "kernel-python").read_text(), str(root / "bin/python3"))
        self.assertFalse((root / "runtime/hf-builder").exists())

    def test_Setup_PreinstalledPackage_SkipsDownloads(self) -> None:
        # Arrange
        root, environment = self._environment()
        (root / "bin/python3.ready").touch()

        # Act
        result = self._run_setup(environment)

        # Assert
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "python3")
        self.assertNotIn("-m pip", (root / "calls").read_text())
        self.assertTrue((root / "kernel-python").exists())

    def test_Setup_ConfiguredVersion_PinsInstallationAndVersionCheck(self) -> None:
        # Arrange
        root, environment = self._environment()

        # Act
        with patch.dict(os.environ, {"DEVELOPMENT_HF_BUILDER_VERSION": " 0.2.0rc1 "}):
            result = self._run_setup(environment)

        # Assert
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = (root / "calls").read_text()
        self.assertIn("triton-hf-builder==0.2.0rc1", calls)
        self.assertIn("Version(version('triton-hf-builder')) == Version('0.2.0rc1')", calls)

    def test_Setup_InvalidVersion_RejectsConfiguration(self) -> None:
        # Arrange
        configuration = {"DEVELOPMENT_HF_BUILDER_VERSION": "1.0; echo invalid"}

        # Act
        with patch.dict(os.environ, configuration):
            with self.assertRaises(ValueError) as raised:
                k8s._hf_builder_setup_command()

        # Assert
        self.assertIn("DEVELOPMENT_HF_BUILDER_VERSION", str(raised.exception))

    def test_Setup_EmptyTestedVersion_RejectsUnverifiedDefault(self) -> None:
        # Arrange
        configuration = {"DEVELOPMENT_HF_BUILDER_VERSION": ""}

        # Act
        with patch.dict(os.environ, configuration), patch.object(Path, "read_text", return_value=""):
            with self.assertRaises(ValueError) as raised:
                k8s._hf_builder_setup_command()

        # Assert
        self.assertIn("tested version", str(raised.exception))

    def test_Setup_PackageInstallFails_StopsStartupWithActionableError(self) -> None:
        # Arrange
        _, environment = self._environment()
        environment["HF_TEST_PIP_FAIL"] = "1"

        # Act
        result = self._run_setup(environment)

        # Assert
        self.assertEqual(result.returncode, 1)
        self.assertIn("HF Triton Builder setup failed", result.stderr)
        self.assertIn("disable Install HF Triton Builder", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_Setup_KernelRegistrationFails_StopsStartupWithActionableError(self) -> None:
        # Arrange
        root, environment = self._environment()
        (root / "bin/python3.ready").touch()
        environment["HF_TEST_KERNEL_FAIL"] = "1"

        # Act
        result = self._run_setup(environment)

        # Assert
        self.assertEqual(result.returncode, 1)
        self.assertIn("failed to register the Triton Control notebook kernel", result.stderr)
        self.assertEqual(result.stdout, "")


class CodeServerTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("app.services.development.workspaces.associations.for_workspace", return_value=None))
        self.member = UserEntity(id=7, email="u@example.com", name="Workspace member", role="member")

    def _request(self) -> CreateCodeServerRequest:
        return CreateCodeServerRequest(
            name="Dev Workspace",
            image="nvcr.io/nvidia/tritonserver:26.06-py3",
            storage_size="30Gi",
            cpu="2",
            memory="4Gi",
        )

    def _row(self, **overrides: object) -> SimpleNamespace:
        values = {
            "id": 2,
            "owner_user_id": 7,
            "name": "dev-workspace",
            "namespace": "triton-control",
            "statefulset_name": "code-7-dev-workspace",
            "service_name": "code-7-dev-workspace-svc",
            "secret_name": "code-7-dev-workspace-secret",
            "image": "nvcr.io/nvidia/tritonserver:26.06-py3",
            "url": "http://code-7-dev-workspace-svc.triton-control.svc.cluster.local:8080",
            "password_enc": "",
            "status": "creating",
            "status_message": "Pending",
            "applied_resources": ["StatefulSet/code-7-dev-workspace"],
        }
        values.update(overrides)
        return SimpleNamespace(**values)

    def test_CreateCodeServerRequest_NormalizesName(self) -> None:
        request = self._request()

        self.assertEqual(request.name, "dev-workspace")
        self.assertFalse(request.image_has_code_server)
        self.assertTrue(request.install_hf_builder)
        self.assertTrue(request.install_mlflow)

    def test_workspace_receives_configured_backend_url(self) -> None:
        with patch.dict(os.environ, {"DEVELOPMENT_PROFILE_API_URL": "http://custom-control.other:9000/"}):
            manifests = k8s._manifests(
                self._request(), "control", "code-7", "code-7-svc", "code-7-secret",
            )
        statefulset = next(item for item in manifests if item["kind"] == "StatefulSet")
        env = statefulset["spec"]["template"]["spec"]["containers"][0]["env"]
        self.assertIn({"name": "TRITON_CONTROL_URL", "value": "http://custom-control.other:9000"}, env)

    def test_CreateCodeServerRequest_InvalidValues_RaiseValidationError(self) -> None:
        with self.assertRaises(ValueError):
            CreateCodeServerRequest(name="!!!", image="triton")
        with self.assertRaises(ValueError):
            CreateCodeServerRequest(
                name="workspace",
                image=" ",
            )
        with self.assertRaises(ValueError):
            CreateCodeServerRequest(name="workspace", image="triton", theme="Unknown Theme")
    def test_Manifests_CreateStatefulSetWithPersistentWorkspaceAndProxyAuth(self) -> None:
        request = self._request()

        manifests = k8s._manifests(
            request,
            "triton-control",
            "code-7-dev-workspace",
            "code-7-dev-workspace-svc",
            "code-7-dev-workspace-secret",
        )

        secret = manifests[0]
        extension_configmap = manifests[1]
        statefulset = manifests[2]
        service = manifests[3]
        pod_spec = statefulset["spec"]["template"]["spec"]
        container = statefulset["spec"]["template"]["spec"]["containers"][0]

        self.assertEqual(secret["stringData"]["AUTH_MODE"], "triton-control-proxy")
        self.assertEqual(extension_configmap["kind"], "ConfigMap")
        self.assertIn("triton-control-deploy.vsix.b64", extension_configmap["data"])
        self.assertIn("code-server-s3-dnd.js", extension_configmap["data"])
        self.assertEqual(statefulset["kind"], "StatefulSet")
        self.assertFalse(pod_spec["automountServiceAccountToken"])
        self.assertEqual(
            pod_spec["securityContext"],
            {
                "runAsNonRoot": True,
                "runAsUser": 10001,
                "runAsGroup": 10001,
                "fsGroup": 10001,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
        )
        self.assertNotIn("initContainers", pod_spec)
        self.assertEqual(
            container["securityContext"],
            {
                "allowPrivilegeEscalation": False,
                "readOnlyRootFilesystem": False,
                "capabilities": {"drop": ["ALL"]},
            },
        )
        self.assertIn({"name": "HOME", "value": "/workspace"}, container["env"])
        self.assertIn({"name": "TRITON_CONTROL_URL", "value": k8s.tracking.control_url()}, container["env"])
        deployment_token = next(item for item in container["env"] if item["name"] == "TRITON_CONTROL_TOKEN")
        self.assertEqual(deployment_token["valueFrom"]["secretKeyRef"], {
            "name": "code-7-dev-workspace-secret", "key": "TRITON_CONTROL_TOKEN",
        })
        self.assertTrue(secret["stringData"]["TRITON_CONTROL_TOKEN"].startswith(
            "workspace-deployment:triton-control:code-7-dev-workspace:",
        ))
        self.assertIn({"name": "VSCODE_RECONNECTION_GRACE_TIME", "value": "30000"}, container["env"])
        self.assertIn({"name": "NODE_TLS_REJECT_UNAUTHORIZED", "value": "1"}, container["env"])
        self.assertEqual(container["image"], "nvcr.io/nvidia/tritonserver:26.06-py3")
        self.assertIn("--version 4.125.0", container["args"][0])
        self.assertIn("code-server-s3-dnd.js", container["args"][0])
        self.assertLess(container["args"][0].index("code-server-s3-dnd.js"), container["args"][0].index('exec "$CODE_SERVER_BIN"'))
        self.assertIn("--method=standalone --prefix=\"$CODE_SERVER_RUNTIME\"", container["args"][0])
        self.assertIn("exec \"$CODE_SERVER_BIN\" --bind-addr 0.0.0.0:8080", container["args"][0])
        self.assertIn("--reconnection-grace-time 30", container["args"][0])
        self.assertIn("--disable-workspace-trust", container["args"][0])
        self.assertIn("--enable-proposed-api triton-control.triton-control-deploy", container["args"][0])
        self.assertIn("--auth none", container["args"][0])
        self.assertIn("\"workbench.colorTheme\":\"Default Dark+\"", container["args"][0])
        self.assertIn("\"security.workspace.trust.enabled\":false", container["args"][0])
        self.assertIn("\"security.workspace.trust.startupPrompt\":\"never\"", container["args"][0])
        self.assertIn("\"s3x.forcePathStyle\":true", container["args"][0])
        self.assertIn("CODE_SERVER_RUNTIME=/tmp/triton-control-code-server", container["args"][0])
        self.assertIn("CODE_SERVER_EXTENSIONS=$CODE_SERVER_RUNTIME/extensions", container["args"][0])
        self.assertIn("PERSISTENT_SETTINGS=/workspace/.triton-control/code-server-settings.json", container["args"][0])
        self.assertIn("PERSISTENT_EXTENSIONS=/workspace/.triton-control/code-server-extensions", container["args"][0])
        self.assertIn(
            "ln -sf \"$PERSISTENT_SETTINGS\" \"$CODE_SERVER_RUNTIME/user-data/User/settings.json\"",
            container["args"][0],
        )
        self.assertIn("CODE_SERVER_EXTENSIONS=$PERSISTENT_EXTENSIONS", container["args"][0])
        self.assertIn("--install-extension ms-python.python", container["args"][0])
        self.assertIn("triton-control-deploy.vsix.b64", container["args"][0])
        self.assertIn("--uninstall-extension triton-control.triton-control-deploy", container["args"][0])
        self.assertIn("--install-extension \"$TRITON_DEPLOY_EXTENSION_VSIX\"", container["args"][0])
        self.assertIn("--force", container["args"][0])
        self.assertIn("triton-control.triton-control-deploy", container["args"][0])
        self.assertIn("Error: Triton deploy extension was not installed.", container["args"][0])
        self.assertIn("rm -f \"$CODE_SERVER_EXTENSIONS/.obsolete\"", container["args"][0])
        self.assertIn("--user-data-dir \"$CODE_SERVER_RUNTIME/user-data\"", container["args"][0])
        self.assertIn("--extensions-dir \"$CODE_SERVER_EXTENSIONS\"", container["args"][0])
        self.assertIn(
            {
                "name": "triton-deploy-extension",
                "mountPath": "/opt/triton-control/extensions/triton-deploy",
                "readOnly": True,
            },
            container["volumeMounts"],
        )
        self.assertIn(
            {"name": "code-server-runtime", "mountPath": "/tmp/triton-control-code-server"},
            container["volumeMounts"],
        )
        self.assertIn({"name": "code-server-runtime", "emptyDir": {}}, pod_spec["volumes"])
        self.assertEqual(container["startupProbe"]["httpGet"], {"path": "/", "port": "http"})
        self.assertEqual(container["readinessProbe"]["httpGet"], {"path": "/", "port": "http"})
        self.assertEqual(
            statefulset["spec"]["volumeClaimTemplates"][0]["spec"]["resources"]["requests"]["storage"],
            "30Gi",
        )
        self.assertEqual(service["spec"]["ports"][0]["port"], 8080)
        self.assertEqual(
            [manifest["kind"] for manifest in manifests],
            ["Secret", "ConfigMap", "StatefulSet", "Service"],
        )

    def test_Manifests_UsesSelectedCodeServerTheme(self) -> None:
        request = self._request().model_copy(update={"theme": "Monokai"})

        manifests = k8s._manifests(
            request,
            "triton-control",
            "code-7-dev-workspace",
            "code-7-dev-workspace-svc",
            "code-7-dev-workspace-secret",
        )

        container = manifests[2]["spec"]["template"]["spec"]["containers"][0]

        self.assertIn("\"workbench.colorTheme\":\"Monokai\"", container["args"][0])

    def test_Manifests_HfBuilderEnabled_InstallsBeforeStartingEditor(self) -> None:
        # Arrange
        request = self._request()

        # Act
        manifest = k8s._statefulset_manifest(request, "dev", "workspace", "service", {})
        command = manifest["spec"]["template"]["spec"]["containers"][0]["args"][0]

        # Assert
        self.assertIn("triton-hf-builder", command)
        self.assertIn("python3 -m pip install --user", command)
        self.assertIn("export TRITON_CONTROL_HF_BUILDER_PYTHON=python3", command)
        self.assertIn('"python.defaultInterpreterPath":"python3"', command)
        self.assertIn("--install-extension ms-toolsai.jupyter", command)
        self.assertIn("--display-name 'Python (Triton Control)'", command)
        self.assertNotIn("python3 -m venv", command)
        self.assertLess(command.index("triton-hf-builder"), command.index('exec "$CODE_SERVER_BIN"'))
        self.assertLess(command.index("mlflow-triton-control=="), command.index("HF_BUILDER_USER_SITE="))

    def test_Manifests_HfBuilderDisabled_KeepsEditorExtensionWithoutInstallingPythonPackage(self) -> None:
        # Arrange
        request = self._request().model_copy(update={"install_hf_builder": False, "install_mlflow": False})

        # Act
        manifest = k8s._statefulset_manifest(request, "dev", "workspace", "service", {})
        command = manifest["spec"]["template"]["spec"]["containers"][0]["args"][0]

        # Assert
        self.assertNotIn("triton-hf-builder", command)
        self.assertNotIn("TRITON_CONTROL_HF_BUILDER_PYTHON", command)
        self.assertNotIn("ms-toolsai.jupyter", command)
        self.assertNotIn("python.defaultInterpreterPath", command)
        self.assertIn('--install-extension "$TRITON_DEPLOY_EXTENSION_VSIX"', command)

    def test_Manifests_UsesConfiguredCodeServerVersion(self) -> None:
        with patch.dict(
            "os.environ",
            {"DEVELOPMENT_CODE_SERVER_VERSION": "4.126.0"},
        ):
            manifests = k8s._manifests(
                self._request(),
                "triton-control",
                "code-7-dev-workspace",
                "code-7-dev-workspace-svc",
                "code-7-dev-workspace-secret",
            )

        container = manifests[2]["spec"]["template"]["spec"]["containers"][0]

        self.assertIn("--version 4.126.0", container["args"][0])

    def test_Manifests_IgnoresLegacyGlobalCaConfiguration(self) -> None:
        with patch.dict("os.environ", {
            "DEVELOPMENT_CODE_SERVER_EXTRA_CA_CONFIG_MAP": "minio-root-ca",
            "DEVELOPMENT_CODE_SERVER_EXTRA_CA_KEY": "rootCA.pem",
        }):
            manifests = k8s._manifests(
                self._request(), "triton-control", "code-7-dev-workspace",
                "code-7-dev-workspace-svc", "code-7-dev-workspace-secret",
            )
        pod = manifests[2]["spec"]["template"]["spec"]
        container = pod["containers"][0]
        env = {item["name"]: item.get("value") for item in container["env"]}
        self.assertEqual(env["NODE_TLS_REJECT_UNAUTHORIZED"], "1")
        self.assertNotIn("NODE_EXTRA_CA_CERTS", env)
        self.assertNotIn("code-server-extra-ca", [v["name"] for v in pod["volumes"]])
        self.assertNotIn("code-server-extra-ca", [m["name"] for m in container["volumeMounts"]])

    def test_Manifests_ImageAlreadyHasCodeServer_SkipsInstallScript(self) -> None:
        request = self._request().model_copy(update={"image_has_code_server": True})

        manifests = k8s._manifests(
            request,
            "triton-control",
            "code-7-dev-workspace",
            "code-7-dev-workspace-svc",
            "code-7-dev-workspace-secret",
        )

        statefulset = next(manifest for manifest in manifests if manifest.get("kind") == "StatefulSet")
        container = statefulset["spec"]["template"]["spec"]["containers"][0]

        self.assertIn("command -v code-server", container["args"][0])
        self.assertNotIn("install.sh", container["args"][0])

    def test_Resources_WithGpu_UsesLimitsOnlyForGpu(self) -> None:
        request = self._request().model_copy(update={"gpu_count": 1})

        resources = k8s._resources(request)

        self.assertEqual(resources["limits"]["nvidia.com/gpu"], "1")
        self.assertIn("requests", resources)
        self.assertNotIn("nvidia.com/gpu", resources["requests"])

    def test_Resources_WithOnlyGpu_OmitsRequestsBlock(self) -> None:
        request = CreateCodeServerRequest(name="workspace", image="triton", gpu_count=1)

        resources = k8s._resources(request)

        self.assertNotIn("requests", resources)
        self.assertEqual(resources["limits"], {"nvidia.com/gpu": "1"})

    def test_Manifests_GpuRuntimeClassAvailable_AddsRuntimeClassName(self) -> None:
        request = self._request().model_copy(update={"gpu_count": 1})

        manifests = k8s._manifests(
            request,
            "triton-control",
            "code-7-dev-workspace",
            "code-7-dev-workspace-svc",
            "code-7-dev-workspace-secret",
            runtime_class_name="nvidia",
        )

        statefulset = next(manifest for manifest in manifests if manifest["kind"] == "StatefulSet")
        pod_spec = statefulset["spec"]["template"]["spec"]
        self.assertEqual(pod_spec["runtimeClassName"], "nvidia")
        self.assertEqual(pod_spec["containers"][0]["resources"]["limits"]["nvidia.com/gpu"], "1")

    def test_TritonDeployExtensionDir_ConfiguredParentDirectory_UsesChildExtension(self) -> None:
        configured = Path(__file__).resolve().parents[2] / "code-server-extensions"

        with patch.dict(
            "os.environ",
            {"TRITON_DEPLOY_CODE_SERVER_EXTENSION_DIR": str(configured)},
        ):
            self.assertEqual(
                k8s._triton_deploy_extension_dir(),
                configured / "triton-deploy",
            )

    def test_TritonDeployExtensionVsix_IncludesScaffoldModule(self) -> None:
        # Arrange
        extension_dir = k8s._triton_deploy_extension_dir()
        package_json = {"name": "triton-control-deploy", "version": "0.1.0", "publisher": "triton-control"}

        # Act
        encoded = k8s._triton_deploy_extension_vsix_b64(extension_dir, package_json)

        with zipfile.ZipFile(io.BytesIO(base64.b64decode(encoded))) as archive:
            names = set(archive.namelist())

        # Assert
        self.assertIn("extension/extension.js", names)
        self.assertIn("extension/hf-builder.js", names)
        self.assertIn("extension/hf-builder-client.js", names)
        self.assertIn("extension/profile-api.js", names)
        self.assertIn("extension/endpoint-config.js", names)
        self.assertIn("extension/s3-browser.js", names)
        self.assertIn("extension/conversion-exports.js", names)
        self.assertIn("extension/s3-client.js", names)
        self.assertIn("extension/s3-files.js", names)
        self.assertIn("extension/s3-transfers.js", names)
        self.assertIn("extension/s3-filesystem.js", names)
        self.assertIn("extension/scaffold.js", names)
        self.assertIn("extension/workspace-repositories.js", names)
        self.assertIn("extension/resources/triton-control.svg", names)

    def test_TritonDeployExtensionPackage_ContributesActivityBarView(self) -> None:
        # Arrange
        extension_dir = k8s._triton_deploy_extension_dir()
        package_json = json.loads((extension_dir / "package.json").read_text(encoding="utf-8"))

        # Act
        contributes = package_json["contributes"]

        # Assert
        self.assertEqual(package_json["version"], "0.4.24")
        self.assertEqual(contributes["viewsContainers"]["activitybar"][0]["id"], "tritonControl")
        self.assertEqual(contributes["views"]["tritonControl"][0]["id"], "tritonControl.workspaceActions")
        self.assertIn("onFileSystem:triton-s3", package_json["activationEvents"])
        self.assertEqual(package_json["enabledApiProposals"], ["fsChunks"])
        self.assertIn("onView:tritonControl.workspaceActions", package_json["activationEvents"])
        self.assertIn("onCommand:tritonControl.openRepositorySetup", package_json["activationEvents"])
        self.assertIn("onCommand:tritonControl.refreshRepositories", package_json["activationEvents"])
        self.assertIn("onStartupFinished", package_json["activationEvents"])

    def test_Manifests_DockerConfigProvided_AddsImagePullSecret(self) -> None:
        request = self._request().model_copy(
            update={"dockerconfigjson": '{"auths":{"registry.example":{"auth":"token"}}}'},
        )

        manifests = k8s._manifests(
            request,
            "triton-control",
            "code-7-dev-workspace",
            "code-7-dev-workspace-svc",
            "code-7-dev-workspace-secret",
        )

        self.assertEqual(manifests[0]["kind"], "Secret")
        self.assertEqual(manifests[0]["type"], "kubernetes.io/dockerconfigjson")
        statefulset = manifests[3]
        self.assertEqual(
            statefulset["spec"]["template"]["spec"]["imagePullSecrets"],
            [{"name": "code-7-dev-workspace-pull-secret"}],
        )

    def test_CreateCodeServer_KubernetesDisabled_RaisesBadRequest(self) -> None:
        with patch("app.services.development.workspaces.kubernetes_enabled", return_value=False):
            with self.assertRaises(BadRequestError):
                workspaces.create_code_server(self._request(), SimpleNamespace(get=lambda *args: None), {"email": "u@example.com"})

    def test_CreateCodeServer_NewWorkspace_CreatesOwnedRecord(self) -> None:
        created: dict[str, object] = {}
        user = SimpleNamespace(id=7)

        def create_row(_session: object, **kwargs: object) -> SimpleNamespace:
            created.update(kwargs)
            return self._row(id=9, **kwargs)

        with patch("app.services.development.workspaces.kubernetes_enabled", return_value=True), patch(
            "app.services.development.workspaces.require_user_entity",
            return_value=user,
        ), patch("app.services.development.workspaces.workspace_namespace", return_value="triton-control"), patch(
            "app.services.development.workspaces.k8s.apply_code_server_resources",
            return_value=["Secret/code-7-dev-workspace-secret", "StatefulSet/code-7-dev-workspace"],
        ), patch(
            "app.services.development.workspaces.code_servers.find_first_for_owner",
            return_value=None,
        ), patch(
            "app.services.development.workspaces.code_servers.create",
            side_effect=create_row,
        ) as create, patch(
            "app.services.development.workspaces.code_servers.save",
            side_effect=lambda _session, row: row,
        ) as save:
            result = workspaces.create_code_server(self._request(), SimpleNamespace(get=lambda *args: None), {"email": "u@example.com"})

        create.assert_called_once()
        save.assert_called_once()
        self.assertEqual(result.id, 9)
        self.assertEqual(result.url, "/api/development/9/proxy/?workspace=/workspace/.triton-control/workspace.code-workspace")
        self.assertEqual(created["owner_user_id"], 7)
        self.assertEqual(created["name"], "dev-workspace")
        self.assertEqual(created["statefulset_name"], "code-7-dev-workspace")

    def test_CreateCodeServer_ExistingWorkspace_RaisesBadRequest(self) -> None:
        existing = self._row(status="ready", image="old-image")
        user = SimpleNamespace(id=7)

        with patch("app.services.development.workspaces.kubernetes_enabled", return_value=True), patch(
            "app.services.development.workspaces.require_user_entity",
            return_value=user,
        ), patch(
            "app.services.development.workspaces.code_servers.find_first_for_owner",
            return_value=existing,
        ), patch("app.services.development.workspaces.k8s.apply_code_server_resources") as apply_resources:
            with self.assertRaises(BadRequestError):
                workspaces.create_code_server(self._request(), SimpleNamespace(get=lambda *args: None), {"email": "u@example.com"})

        apply_resources.assert_not_called()

    def test_GetCodeServer_NotFound_RaisesNotFound(self) -> None:
        with patch(
            "app.services.development.workspaces.require_user_entity",
            return_value=self.member,
        ), patch(
            "app.services.development.workspaces.code_servers.find_by_id",
            return_value=None,
        ):
            with self.assertRaises(NotFoundError):
                workspaces.get_code_server(SimpleNamespace(get=lambda *args: None), {"email": "u@example.com"}, 99)

    def test_GetCodeServer_StatusChanges_PersistsReadyStatus(self) -> None:
        row = self._row(status="creating", status_message="Pending")

        with patch(
            "app.services.development.workspaces.require_user_entity",
            return_value=self.member,
        ), patch(
            "app.services.development.workspaces.code_servers.find_by_id",
            return_value=row,
        ), patch("app.services.development.workspaces.kubernetes_enabled", return_value=True), patch(
            "app.services.development.workspaces.k8s.read_status",
            return_value=("ready", "pod Ready"),
        ), patch(
            "app.services.development.workspaces.code_servers.save",
            side_effect=lambda _session, saved: saved,
        ) as save:
            result = workspaces.get_code_server(SimpleNamespace(get=lambda *args: None), {"email": "u@example.com"}, 2)

        save.assert_called_once()
        self.assertEqual(result.status, "ready")
        self.assertEqual(result.status_message, "pod Ready")

    def test_GetCodeServer_KubernetesDisabled_MarksStatusUnavailable(self) -> None:
        row = self._row(status="ready", status_message="old ready")

        with patch(
            "app.services.development.workspaces.require_user_entity",
            return_value=self.member,
        ), patch(
            "app.services.development.workspaces.code_servers.find_by_id",
            return_value=row,
        ), patch("app.services.development.workspaces.kubernetes_enabled", return_value=False), patch(
            "app.services.development.workspaces.code_servers.save",
            side_effect=lambda _session, saved: saved,
        ) as save:
            result = workspaces.get_code_server(SimpleNamespace(get=lambda *args: None), {"email": "u@example.com"}, 2)

        save.assert_called_once()
        self.assertEqual(result.status, "unavailable")
        self.assertIn("Kubernetes is disabled", result.status_message)

    def test_DeleteCodeServer_Success_DeletesKubernetesResourcesAndRecord(self) -> None:
        row = self._row()

        with patch("app.services.development.workspaces.kubernetes_enabled", return_value=True), patch(
            "app.services.development.workspaces.require_user_entity",
            return_value=SimpleNamespace(id=7),
        ), patch("app.services.development.workspaces.code_servers.find_by_id", return_value=row), patch(
            "app.services.development.workspaces.k8s.delete_code_server_resources",
            return_value="StatefulSet/code-7-dev-workspace",
        ) as delete_k8s, patch("app.services.development.workspaces.code_servers.delete") as delete_row:
            result = workspaces.delete_code_server(SimpleNamespace(get=lambda *args: None), {"email": "u@example.com"}, 2)

        delete_k8s.assert_called_once_with(
            namespace="triton-control",
            statefulset_name="code-7-dev-workspace",
            service_name="code-7-dev-workspace-svc",
            secret_name="code-7-dev-workspace-secret",
        )
        delete_row.assert_called_once()
        self.assertEqual(result.status, "deleted")

    def test_DeleteCodeServer_KubernetesError_RaisesBadRequest(self) -> None:
        row = self._row()

        with patch("app.services.development.workspaces.kubernetes_enabled", return_value=True), patch(
            "app.services.development.workspaces.require_user_entity",
            return_value=SimpleNamespace(id=7),
        ), patch("app.services.development.workspaces.code_servers.find_by_id", return_value=row), patch(
            "app.services.development.workspaces.k8s.delete_code_server_resources",
            side_effect=RuntimeError("no kubeconfig"),
        ):
            with self.assertRaises(BadRequestError):
                workspaces.delete_code_server(SimpleNamespace(get=lambda *args: None), {"email": "u@example.com"}, 2)

    def test_WorkspaceNamespace_OutOfClusterWithoutEnv_UsesControlNamespace(self) -> None:
        with patch("app.services.development.workspaces.is_running_in_cluster", return_value=False), patch.dict(
            "os.environ",
            {},
            clear=True,
        ):
            self.assertEqual(workspaces.workspace_namespace(), "triton-control")

    def test_WorkspaceNamespace_InCluster_UsesControlNamespace(self) -> None:
        with patch("app.services.development.workspaces.is_running_in_cluster", return_value=True), patch(
            "app.services.development.workspaces.in_cluster_namespace",
            return_value="triton-control",
        ):
            self.assertEqual(workspaces.workspace_namespace(), "triton-control")

    def test_WorkspaceNamespace_ConfiguredEnv_UsesConfiguredNamespace(self) -> None:
        with patch("app.services.development.workspaces.is_running_in_cluster", return_value=False), patch.dict(
            "os.environ",
            {"KUBERNETES_NAMESPACE": "dev-tools"},
            clear=True,
        ):
            self.assertEqual(workspaces.workspace_namespace(), "dev-tools")

    def test_ListCodeServers_ReturnsOnlyCurrentOwnerRows(self) -> None:
        user = SimpleNamespace(id=7)
        row = SimpleNamespace(
            id=2,
            owner_user_id=7,
            name="workspace",
            namespace="triton-control",
            statefulset_name="code-7-workspace",
            service_name="code-7-workspace-svc",
            image="nvcr.io/nvidia/tritonserver:26.06-py3",
            url="http://code-7-workspace-svc.triton-control.svc.cluster.local:8080",
            password_enc="",
            status="ready",
            status_message="Ready",
            applied_resources=["StatefulSet/code-7-workspace"],
        )

        with patch("app.services.development.workspaces.require_user_entity", return_value=user), patch(
            "app.services.development.workspaces.code_servers.list_for_owner",
            return_value=[row],
        ) as list_for_owner, patch("app.services.development.workspaces._refresh_status") as refresh_status:
            result = workspaces.list_code_servers(SimpleNamespace(get=lambda *args: None), {"email": "u@example.com"})

        list_for_owner.assert_called_once_with(ANY, 7)
        refresh_status.assert_called_once_with(ANY, row)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].url, "/api/development/2/proxy/?workspace=/workspace/.triton-control/workspace.code-workspace")

    def test_GetCodeServer_DifferentOwner_RaisesForbidden(self) -> None:
        row = SimpleNamespace(owner_user_id=8)

        with patch("app.services.development.workspaces.require_user_entity", return_value=self.member), patch(
            "app.services.development.workspaces.code_servers.find_by_id",
            return_value=row,
        ):
            with self.assertRaises(ForbiddenError):
                workspaces.get_code_server(SimpleNamespace(get=lambda *args: None), {"email": "u@example.com"}, 3)

    def test_ApiEndpoints_DelegateToWorkspaceService(self) -> None:
        dto = self._row()
        with patch("app.services.development.workspaces.list_code_servers", return_value=[dto]) as list_service:
            self.assertEqual(code_server_api.list_code_servers(session=SimpleNamespace(get=lambda *args: None), claims={}), [dto])
        with patch("app.services.development.workspaces.create_code_server", return_value=dto) as create_service:
            self.assertEqual(
                code_server_api.create_code_server(self._request(), session=SimpleNamespace(get=lambda *args: None), claims={}),
                dto,
            )
        with patch("app.services.development.workspaces.get_code_server", return_value=dto) as get_service:
            self.assertEqual(code_server_api.get_code_server(2, session=SimpleNamespace(get=lambda *args: None), claims={}), dto)
        with patch(
            "app.services.development.workspaces.delete_code_server",
            return_value=SimpleNamespace(status="deleted"),
        ) as delete_service:
            self.assertEqual(
                code_server_api.delete_code_server(2, session=SimpleNamespace(get=lambda *args: None), claims={}).status,
                "deleted",
            )

        list_service.assert_called_once()
        create_service.assert_called_once()
        get_service.assert_called_once()
        delete_service.assert_called_once()

    def test_ProxyCodeServer_ClosesSessionBeforeProxyingHttp(self) -> None:
        events: list[str] = []
        row = self._row()

        class SessionContext:
            def __enter__(self) -> SimpleNamespace:
                events.append("enter")
                return SimpleNamespace(get=lambda *args: None)

            def __exit__(self, *_args: object) -> None:
                events.append("exit")

        async def proxy_http(target: object, path: str, request: object) -> Response:
            events.append("proxy")
            self.assertEqual(path, "stable/resource")
            self.assertIn("exit", events)
            self.assertLess(events.index("exit"), events.index("proxy"))
            self.assertEqual(target, code_proxy.CodeServerProxyTarget("triton-control", "code-7-dev-workspace-svc"))
            return Response(content=b"ok", status_code=200)

        def lookup_code_server(_session: object, _claims: object, _code_server_id: object) -> SimpleNamespace:
            events.append("lookup")
            return row

        with patch("app.api.development_api.session_factory", return_value=SessionContext()), patch(
            "app.services.development.workspaces.get_owned_code_server",
            side_effect=lookup_code_server,
        ), patch("app.services.development.proxy.proxy_http", side_effect=proxy_http):
            response = asyncio.run(
                code_server_api.proxy_code_server(
                    2,
                    request=SimpleNamespace(get=lambda *args: None),
                    path="stable/resource",
                    claims={"email": "u@example.com"},
                ),
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(events, ["enter", "lookup", "exit", "proxy"])

    def test_ProxyCodeServerWebsocket_ClosesSessionBeforeProxyingWebsocket(self) -> None:
        events: list[str] = []
        row = self._row()

        class SessionContext:
            def __enter__(self) -> SimpleNamespace:
                events.append("enter")
                return SimpleNamespace(get=lambda *args: None)

            def __exit__(self, *_args: object) -> None:
                events.append("exit")

        class WebSocket:
            session = {"user": {"email": "u@example.com"}}

            async def close(self, code: int = 1000) -> None:
                events.append(f"close:{code}")

        async def proxy_websocket(target: object, path: str, websocket: object) -> None:
            events.append("proxy")
            self.assertEqual(path, "stable/socket")
            self.assertIn("exit", events)
            self.assertLess(events.index("exit"), events.index("proxy"))
            self.assertEqual(target, code_proxy.CodeServerProxyTarget("triton-control", "code-7-dev-workspace-svc"))

        def lookup_code_server(_session: object, _claims: object, _code_server_id: object) -> SimpleNamespace:
            events.append("lookup")
            return row

        with patch("app.api.development_api.session_factory", return_value=SessionContext()), patch(
            "app.services.development.workspaces.get_owned_code_server",
            side_effect=lookup_code_server,
        ), patch("app.services.development.proxy.proxy_websocket", side_effect=proxy_websocket):
            asyncio.run(
                code_server_api.proxy_code_server_websocket(
                    WebSocket(),
                    code_server_id=2,
                    path="stable/socket",
                ),
            )

        self.assertEqual(events, ["enter", "lookup", "exit", "proxy"])

    def test_DeploymentNavigation_StoresAndConsumesPerUserTarget(self) -> None:
        claims = {"user_id": 42, "email": "u@example.com"}

        code_server_api.notify_code_server_deployment_navigation(
            code_server_api.CodeServerDeploymentNavigationRequest(instance_id=77),
            claims=claims,
        )

        first = code_server_api.consume_code_server_deployment_navigation(claims=claims)
        second = code_server_api.consume_code_server_deployment_navigation(claims=claims)

        self.assertEqual(first.instance_id, 77)
        self.assertIsNone(second.instance_id)

    def test_ApplyCodeServerResources_AppliesKubernetesObjects(self) -> None:
        applied: list[dict[str, object]] = []

        with patch("app.services.development.kubernetes.api_client", return_value=object()), patch(
            "app.services.development.kubernetes._ensure_namespace",
        ) as ensure_namespace, patch(
            "kubernetes.utils.create_from_dict",
            side_effect=lambda _api_client, data, **_kwargs: applied.append(data),
        ):
            result = k8s.apply_code_server_resources(
                self._request(),
                namespace="triton-control",
                statefulset_name="code-7-dev-workspace",
                service_name="code-7-dev-workspace-svc",
                secret_name="code-7-dev-workspace-secret",
            )

        ensure_namespace.assert_called_once()
        self.assertEqual(result, [
            "Secret/code-7-dev-workspace-secret",
            "ConfigMap/code-7-dev-workspace-triton-deploy-ext",
            "StatefulSet/code-7-dev-workspace",
            "Service/code-7-dev-workspace-svc",
        ])
        self.assertEqual(applied[2]["kind"], "StatefulSet")

    def test_ApplyCodeServerResources_DoesNotExposeSecretErrors(self) -> None:
        sensitive = "generated-deployment-credential"
        api_error = ApiException(status=422, reason=sensitive)
        api_error.body = sensitive
        for error in [api_error, RuntimeError(sensitive)]:
            stderr = io.StringIO()
            with self.subTest(error=type(error).__name__), patch.object(
                k8s, "api_client", return_value=object(),
            ), patch.object(k8s, "_ensure_namespace"), patch.object(
                k8s, "gpu_runtime_class_name", return_value=None,
            ), patch("kubernetes.utils.create_from_dict", side_effect=error), patch(
                "sys.stderr", stderr,
            ), self.assertRaises(BadGatewayError) as raised:
                k8s.apply_code_server_resources(
                    self._request(), namespace="control", statefulset_name="code-7",
                    service_name="code-7-svc", secret_name="code-7-secret",
                )
            self.assertNotIn(sensitive, stderr.getvalue())
            self.assertNotIn(sensitive, raised.exception.detail)

    def test_capacity_denial_only_says_retry_when_workspace_is_absent(self) -> None:
        from kubernetes.utils.create_from_yaml import FailToCreateError  # type: ignore[import-untyped]

        denied = ApiException(status=403)
        denied.body = json.dumps({"message": "admission denied: insufficient GPU capacity"})
        self.enterContext(patch.object(k8s, "api_client"))
        self.enterContext(patch.object(k8s, "_ensure_namespace"))
        self.enterContext(patch.object(k8s, "gpu_runtime_class_name", return_value=None))
        apply = self.enterContext(patch("kubernetes.utils.create_from_dict"))
        read = self.enterContext(patch("kubernetes.client.AppsV1Api")).return_value.read_namespaced_stateful_set

        for missing in (True, False):
            with self.subTest(missing=missing):
                apply.side_effect = [None, None, FailToCreateError([denied])]
                read.side_effect = ApiException(status=404) if missing else None
                with self.assertRaises((BadRequestError, BadGatewayError)) as raised:
                    k8s.apply_code_server_resources(
                        self._request(), namespace="test", statefulset_name="workspace",
                        service_name="workspace-svc", secret_name="workspace-secret",
                    )
                self.assertEqual("Try again later" in raised.exception.detail, missing)

    def test_ReadStatus_PodsReadyAndMissing_ReturnsStatus(self) -> None:
        ready_pod = SimpleNamespace(
            metadata=SimpleNamespace(name="code-0"),
            status=SimpleNamespace(
                phase="Running",
                conditions=[SimpleNamespace(type="Ready", status="True")],
            ),
        )
        core_api = SimpleNamespace(
            list_namespaced_pod=lambda **_kwargs: SimpleNamespace(items=[ready_pod]),
        )
        apps_api = SimpleNamespace(read_namespaced_stateful_set=lambda **_kwargs: SimpleNamespace(get=lambda *args: None))

        with patch("app.services.development.kubernetes.api_client", return_value=object()), patch(
            "kubernetes.client.AppsV1Api",
            return_value=apps_api,
        ), patch(
            "kubernetes.client.CoreV1Api",
            return_value=core_api,
        ):
            status, message = k8s.read_status("triton-control", "code-7-dev-workspace")

        self.assertEqual(status, "ready")
        self.assertIn("Ready", message)

        empty_core_api = SimpleNamespace(
            list_namespaced_pod=lambda **_kwargs: SimpleNamespace(items=[]),
        )
        with patch("app.services.development.kubernetes.api_client", return_value=object()), patch(
            "kubernetes.client.AppsV1Api",
            return_value=apps_api,
        ), patch(
            "kubernetes.client.CoreV1Api",
            return_value=empty_core_api,
        ):
            status, message = k8s.read_status("triton-control", "code-7-dev-workspace")

        self.assertEqual(status, "creating")
        self.assertIn("Waiting", message)

    def test_ReadStatus_StatefulSetMissing_ReturnsMissing(self) -> None:
        def raise_not_found(**_kwargs: object) -> object:
            raise ApiException(status=404, reason="Not Found")

        apps_api = SimpleNamespace(read_namespaced_stateful_set=raise_not_found)

        with patch("app.services.development.kubernetes.api_client", return_value=object()), patch(
            "kubernetes.client.AppsV1Api",
            return_value=apps_api,
        ):
            status, message = k8s.read_status("triton-control", "code-7-dev-workspace")

        self.assertEqual(status, "missing")
        self.assertIn("not found", message)

    def test_read_status_reports_registry_authentication_failure_without_raw_details(self) -> None:
        # Arrange
        waiting = SimpleNamespace(reason="ErrImagePull", message="401 Unauthorized: sensitive request")
        pod = SimpleNamespace(status=SimpleNamespace(
            container_statuses=[SimpleNamespace(name="code-server", state=SimpleNamespace(waiting=waiting))],
        ))
        core_api = SimpleNamespace(
            list_namespaced_pod=lambda **_kwargs: SimpleNamespace(items=[pod]),
        )
        apps_api = SimpleNamespace(read_namespaced_stateful_set=lambda **_kwargs: None)
        with patch.object(k8s, "api_client", return_value=object()), patch(
            "kubernetes.client.AppsV1Api", return_value=apps_api,
        ), patch("kubernetes.client.CoreV1Api", return_value=core_api):
            # Act
            status, message = k8s.read_status("triton-control", "code-7-dev-workspace")

        # Assert
        self.assertEqual(status, "image_pull_auth_failed")
        self.assertNotIn("sensitive request", message)

    def test_read_status_only_reports_an_active_pull_for_the_editor_container(self) -> None:
        # Arrange
        def event(reason, second, container="code-server"):
            return SimpleNamespace(
                reason=reason,
                involved_object=SimpleNamespace(field_path=f"spec.containers{{{container}}}"),
                last_timestamp=datetime(2026, 12, 11, 12, 0, second, tzinfo=timezone.utc),
            )

        pod = SimpleNamespace(metadata=SimpleNamespace(name="code-0", uid="workspace-pod"), status=SimpleNamespace(
            phase="Pending",
        ))
        self.enterContext(patch.object(k8s, "api_client"))
        self.enterContext(patch("kubernetes.client.AppsV1Api"))
        core = self.enterContext(patch("kubernetes.client.CoreV1Api")).return_value
        core.list_namespaced_pod.return_value.items = [pod]
        pulling = event("Pulling", 1)
        sidecar = event("Pulling", 3, "sidecar")
        for events, expected in [
            ([], "creating"),
            (None, "creating"),
            ([sidecar, pulling], "pulling_image"),
            ([event("Pulled", 2), pulling, sidecar], "starting_editor"),
        ]:
            with self.subTest(events=events):
                # Arrange
                core.list_namespaced_event.side_effect = ApiException(status=403) if events is None else None
                core.list_namespaced_event.return_value.items = events
                # Act
                status, details = k8s.read_status("triton-control", "code-7-dev-workspace")
                # Assert
                self.assertEqual(status, expected)
                self.assertIn("code-0: Pending", details)
                core.list_namespaced_event.assert_called_with(
                    namespace="triton-control", field_selector="involvedObject.uid=workspace-pod",
                )

    def test_read_status_shows_changed_unversioned_input_during_stager_backoff(self) -> None:
        # Arrange
        message = "Unversioned task input 'source/model.onnx' changed or disappeared. Submit a new handoff revision."
        init = SimpleNamespace(
            name="stage-task-inputs",
            state=SimpleNamespace(waiting=SimpleNamespace(reason="CrashLoopBackOff")),
            last_state=SimpleNamespace(terminated=SimpleNamespace(exit_code=42, message=message)),
        )
        pod = SimpleNamespace(status=SimpleNamespace(init_container_statuses=[init]))
        self.enterContext(patch.object(k8s, "api_client"))
        self.enterContext(patch("kubernetes.client.AppsV1Api"))
        core_api = self.enterContext(patch("kubernetes.client.CoreV1Api"))
        core_api.return_value.list_namespaced_pod.return_value.items = [pod]

        # Act
        status, detail = k8s.read_status("triton-control", "code-7-dev-workspace")

        # Assert
        self.assertEqual(status, "blocked")
        self.assertEqual(detail, message)

    def test_WorkspaceUrl_RewritesServicePort(self) -> None:
        self.assertEqual(
            k8s.workspace_url("ns", "svc"),
            "http://svc.ns.svc.cluster.local:8080",
        )

    def test_ProxyHttpSync_UsesKubernetesServiceProxyAndStripsFrameHeaders(self) -> None:
        calls: dict[str, object] = {}

        class Upstream:
            data = b"<html>code</html>"

            def release_conn(self) -> None:
                calls["released"] = True

        class Api:
            def call_api(self, resource_path: str, method: str, **kwargs: object) -> object:
                calls["resource_path"] = resource_path
                calls["method"] = method
                calls.update(kwargs)
                return Upstream(), 200, {
                    "Content-Type": "text/html",
                    "Content-Encoding": "gzip",
                    "X-Frame-Options": "DENY",
                }

        with patch("app.services.development.proxy.is_running_in_cluster", return_value=False), patch(
            "app.services.development.proxy.api_client",
            return_value=Api(),
        ):
            response = code_proxy._proxy_http_sync(
                self._row(),
                "index.html",
                "GET",
                {"accept": "text/html"},
                [("v", "1")],
                b"",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.body, b"<html>code</html>")
        self.assertEqual(calls["method"], "GET")
        self.assertEqual(calls["path_params"], {
            "namespace": "triton-control",
            "name": "code-7-dev-workspace-svc:http",
            "path": "index.html",
        })
        self.assertEqual(calls["resource_path"], "/api/v1/namespaces/{namespace}/services/{name}/proxy/{path}?v=1")
        self.assertEqual(calls["query_params"], [])
        self.assertNotIn("x-frame-options", {key.lower() for key in response.headers})
        self.assertNotIn("content-encoding", {key.lower() for key in response.headers})
        self.assertTrue(calls["released"])

    def test_ProxyHttpSync_KubernetesProxyKeepsCodeServerRemoteResourcePathQuery(self) -> None:
        calls: dict[str, object] = {}

        class Upstream:
            data = b'{"name":"Default Dark+"}'

            def release_conn(self) -> None:
                calls["released"] = True

        class Api:
            def call_api(self, resource_path: str, method: str, **kwargs: object) -> object:
                calls["resource_path"] = resource_path
                calls["method"] = method
                calls.update(kwargs)
                return Upstream(), 200, {"Content-Type": "application/json"}

        with patch("app.services.development.proxy.is_running_in_cluster", return_value=False), patch(
            "app.services.development.proxy.api_client",
            return_value=Api(),
        ):
            response = code_proxy._proxy_http_sync(
                self._row(),
                "stable-abc/vscode-remote-resource",
                "GET",
                {"accept": "application/json"},
                [
                    (
                        "path",
                        "/tmp/triton-control-code-server/lib/code-server-4.126.0/lib/vscode/extensions/theme-defaults/themes/dark_plus.json",
                    ),
                    ("tkn", ""),
                ],
                b"",
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Default Dark+", response.body)
        self.assertEqual(calls["path_params"], {
            "namespace": "triton-control",
            "name": "code-7-dev-workspace-svc:http",
            "path": "stable-abc/vscode-remote-resource",
        })
        self.assertIn("/proxy/{path}?path=%2Ftmp%2Ftriton-control-code-server", calls["resource_path"])
        self.assertTrue(str(calls["resource_path"]).endswith("&tkn="))
        self.assertEqual(calls["query_params"], [])
        self.assertTrue(calls["released"])

    def test_ProxyHttpSync_InClusterUsesDirectServiceDns(self) -> None:
        calls: dict[str, object] = {}

        class Client:
            def __init__(self, **kwargs: object) -> None:
                calls["client_kwargs"] = kwargs

            def __enter__(self) -> "Client":
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            def request(self, method: str, url: str, **kwargs: object) -> SimpleNamespace:
                calls["method"] = method
                calls["url"] = url
                calls.update(kwargs)
                return SimpleNamespace(
                    content=b"<html>direct</html>",
                    status_code=200,
                    headers={
                        "Content-Type": "text/html",
                        "Content-Encoding": "gzip",
                        "X-Frame-Options": "DENY",
                    },
                )

        with patch("app.services.development.proxy.is_running_in_cluster", return_value=True), patch(
            "app.services.development.proxy.httpx.Client",
            return_value=Client(),
        ):
            response = code_proxy._proxy_http_sync(
                self._row(),
                "stable/socket",
                "GET",
                {"accept": "text/html"},
                [("v", "1")],
                b"",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.body, b"<html>direct</html>")
        self.assertEqual(calls["method"], "GET")
        self.assertEqual(
            calls["url"],
            "http://code-7-dev-workspace-svc.triton-control.svc.cluster.local:8080/stable/socket?v=1",
        )
        self.assertNotIn("x-frame-options", {key.lower() for key in response.headers})
        self.assertNotIn("content-encoding", {key.lower() for key in response.headers})

    def test_ProxyHttpSync_InClusterRetriesStartupConnectionRefused(self) -> None:
        calls: dict[str, int] = {"count": 0}

        class Client:
            def __init__(self, **_kwargs: object) -> None:
                pass

            def __enter__(self) -> "Client":
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            def request(self, *_args: object, **_kwargs: object) -> SimpleNamespace:
                calls["count"] += 1
                if calls["count"] == 1:
                    raise httpx.ConnectError("[Errno 111] Connection refused")
                return SimpleNamespace(
                    content=b"<html>ready</html>",
                    status_code=200,
                    headers={"Content-Type": "text/html"},
                )

        with patch("app.services.development.proxy.is_running_in_cluster", return_value=True), patch(
            "app.services.development.proxy.httpx.Client",
            return_value=Client(),
        ), patch("app.services.development.proxy._DIRECT_PROXY_RETRY_DELAY_SECONDS", 0):
            response = code_proxy._proxy_http_sync(
                self._row(),
                "",
                "GET",
                {"accept": "text/html"},
                [],
                b"",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.body, b"<html>ready</html>")
        self.assertEqual(calls["count"], 2)

    def test_WebsocketUpstream_InClusterUsesDirectServiceDns(self) -> None:
        with patch("app.services.development.proxy.is_running_in_cluster", return_value=True):
            upstream_url, headers, ssl_context = code_proxy._websocket_upstream(
                self._row(),
                "stable/socket",
                [("reconnectionToken", "abc")],
            )

        self.assertEqual(
            upstream_url,
            "ws://code-7-dev-workspace-svc.triton-control.svc.cluster.local:8080/stable/socket?reconnectionToken=abc",
        )
        self.assertEqual(headers, {})
        self.assertIsNone(ssl_context)

    def test_ApiError_FormatsStatusReasonAndBody(self) -> None:
        message = k8s._api_error(SimpleNamespace(status=500, reason="boom", body="details"))
        self.assertEqual(message, "Kubernetes API error 500: boom - details")


class WebSocketProxyTests(unittest.IsolatedAsyncioTestCase):
    async def test_ProxyWebsocketMessages_UpstreamClose_ClosesBrowser(self) -> None:
        websocket = _FakeWebSocket(receive_messages=[])
        upstream = _FakeUpstream(messages=[])

        await code_proxy._proxy_websocket_messages(websocket, upstream)

        self.assertTrue(websocket.closed)
        self.assertTrue(websocket.receive_cancelled)

    async def test_ProxyWebsocketMessages_BrowserDisconnect_ClosesUpstream(self) -> None:
        websocket = _FakeWebSocket(receive_messages=[{"type": "websocket.disconnect"}])
        upstream = _FakeUpstream(wait_forever=True)

        await code_proxy._proxy_websocket_messages(websocket, upstream)

        self.assertFalse(websocket.closed)
        self.assertTrue(upstream.closed)

    async def test_UpstreamToBrowser_ForwardsTextAndBytes(self) -> None:
        websocket = _FakeWebSocket(receive_messages=[])
        upstream = _FakeUpstream(messages=["hello", b"world"])

        await code_proxy._upstream_to_browser(websocket, upstream)

        self.assertEqual(websocket.sent_text, ["hello"])
        self.assertEqual(websocket.sent_bytes, [b"world"])

    async def test_UpstreamToBrowser_BrowserAlreadyClosed_ReturnsCleanly(self) -> None:
        websocket = _FakeWebSocket(
            receive_messages=[],
            send_error=RuntimeError(
                "Unexpected ASGI message 'websocket.send', after sending "
                "'websocket.close' or response already completed."
            ),
        )
        upstream = _FakeUpstream(messages=[b"late"])

        await code_proxy._upstream_to_browser(websocket, upstream)

        self.assertEqual(websocket.sent_bytes, [])

    async def test_CloseWebsocket_AlreadyClosedByServer_ReturnsCleanly(self) -> None:
        websocket = _FakeWebSocket(
            receive_messages=[],
            close_error=RuntimeError(
                "Unexpected ASGI message 'websocket.close', after sending "
                "'websocket.close' or response already completed."
            ),
        )

        await code_proxy._close_websocket(websocket, code=1011)

        self.assertFalse(websocket.closed)


class _FakeWebSocket:
    def __init__(
        self,
        receive_messages: list[dict[str, Any]],
        send_error: RuntimeError | None = None,
        close_error: RuntimeError | None = None,
    ) -> None:
        self._receive_messages = receive_messages
        self._send_error = send_error
        self._close_error = close_error
        self.client_state = SimpleNamespace(name="CONNECTED")
        self.closed = False
        self.receive_cancelled = False
        self.sent_text: list[str] = []
        self.sent_bytes: list[bytes] = []

    async def receive(self) -> dict[str, Any]:
        if self._receive_messages:
            return self._receive_messages.pop(0)
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.receive_cancelled = True
            raise
        raise AssertionError("unreachable")

    async def close(self, code: int = 1000) -> None:
        if self._close_error:
            raise self._close_error
        self.closed = True
        self.close_code = code
        self.client_state.name = "DISCONNECTED"

    async def send_text(self, message: str) -> None:
        if self._send_error:
            raise self._send_error
        self.sent_text.append(message)

    async def send_bytes(self, message: bytes) -> None:
        if self._send_error:
            raise self._send_error
        self.sent_bytes.append(message)


class _FakeUpstream:
    def __init__(self, messages: list[str | bytes] | None = None, wait_forever: bool = False) -> None:
        self._messages = list(messages or [])
        self._wait_forever = wait_forever
        self.closed = False
        self.sent: list[str | bytes] = []

    def __aiter__(self) -> "_FakeUpstream":
        return self

    async def __anext__(self) -> str | bytes:
        if self._messages:
            return self._messages.pop(0)
        if self._wait_forever:
            await asyncio.Event().wait()
        raise StopAsyncIteration

    async def close(self) -> None:
        self.closed = True

    async def send(self, message: str | bytes) -> None:
        self.sent.append(message)


if __name__ == "__main__":
    unittest.main()
