"""Unit tests for singleton MLflow installation and proxy behavior."""

import asyncio
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import httpx
from fastapi import HTTPException
from kubernetes.client.rest import ApiException  # type: ignore[import-untyped]
from pydantic import ValidationError

from app.api import mlflow_api
from app.db.entities import MlflowEntity
from app.exceptions import BadGatewayError, BadRequestError, ConflictError
from app.schemas import InstallMlflowRequest
from app.services.mlflow import installer, proxy
from app.services.mlflow import kubernetes as k8s


class MlflowTests(unittest.TestCase):
    def setUp(self):
        for target, value in (
            ("app.services.mlflow.installer.require_user_entity", SimpleNamespace(id=7)),
            ("app.services.mlflow.installer.s3_profiles.get", SimpleNamespace(id=3)),
            ("app.services.mlflow.installer.s3_profiles.get", SimpleNamespace(id=3, name="artifacts")),
            ("app.services.mlflow.installer.mlflow.prepare_backend_store", "postgresql://fixture"),
            ("app.services.mlflow.installer.k8s.storage_configuration", {"MLFLOW_ARTIFACTS_DESTINATION": "s3://artifacts/mlflow"}),
        ):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_Status_NotInstalled_ReportsConfiguredVersion(self) -> None:
        # Arrange
        session = SimpleNamespace(get=lambda *args: None)
        with (
            patch.dict("os.environ", {"MLFLOW_VERSION": "3.16.1"}),
            patch("app.services.mlflow.installer.mlflow.get", return_value=None),
        ):
            # Act
            result = installer.get_mlflow_status(session)

        # Assert
        self.assertFalse(result.installed)
        self.assertEqual(result.configured_version, "3.16.1")

    def test_InstallRequest_ImageOverride_IsRejected(self) -> None:
        # Arrange
        payload = {"s3_profile_id": 3, "image": "ghcr.io/mlflow/mlflow:v2.0.0"}

        # Act / Assert
        with self.assertRaises(ValidationError) as raised:
            InstallMlflowRequest.model_validate(payload)

        # Assert
        self.assertEqual(
            [(error["loc"], error["type"]) for error in raised.exception.errors()],
            [(("image",), "extra_forbidden")],
        )

    def test_Manifests_Image_ComesFromOperatorConfiguration(self) -> None:
        # Arrange
        request = self._request()
        with patch.dict("os.environ", {
            "MLFLOW_VERSION": "3.14.0",
            "MLFLOW_IMAGE_REPOSITORY": "registry.example/mlflow",
        }):
            # Act
            manifests = k8s._manifests(request, "mlflow", "mlflow", "mlflow-service", storage={})

        # Assert
        deployment = next(item for item in manifests if item["kind"] == "Deployment")
        image = deployment["spec"]["template"]["spec"]["containers"][0]["image"]
        self.assertEqual(image, "registry.example/mlflow:v3.14.0")

    def _request(self) -> InstallMlflowRequest:
        return InstallMlflowRequest(
            installation_name="mlflow",
            s3_profile_id=3,
        )

    def test_InstallMlflow_NameProvided_AppliesNamedResources(self) -> None:
        # Arrange
        request = self._request()
        session = SimpleNamespace(get=lambda *args: None)
        with (
            patch.dict("os.environ", {"POD_NAMESPACE": "use-case-a"}),
            patch("app.services.mlflow.installer.mlflow.get", return_value=None),
            patch(
                "app.services.mlflow.installer.k8s.apply_installation_resources",
                return_value=["Deployment/mlflow", "Service/mlflow-service"],
            ) as apply_resources,
            patch(
                "app.services.mlflow.installer.mlflow.save",
                side_effect=lambda _session, entity: entity,
            ),
        ):
            # Act
            response = installer.install_mlflow(request, session, {"role": "member"})

        # Assert
        apply_resources.assert_called_once()
        self.assertEqual(response.namespace, "use-case-a")
        self.assertEqual(apply_resources.call_args.kwargs["namespace"], "use-case-a")
        self.assertEqual(response.deployment_name, "mlflow")
        self.assertEqual(response.service_name, "mlflow-service")
        self.assertEqual(response.image, "ghcr.io/mlflow/mlflow:v3.14.0")
        self.assertIn("Deployment/mlflow", response.applied_resources)

    def test_upgrade_records_the_new_running_image(self) -> None:
        entity = MlflowEntity(
            namespace="use-case-a", deployment_name="mlflow", service_name="mlflow-service", image="mlflow:old",
        )
        session = MagicMock()
        with (
            patch.object(installer.mlflow, "get", return_value=entity),
            patch.object(installer.mlflow, "save", side_effect=lambda _, row: row) as save,
            patch.object(installer.k8s, "upgrade_installation_resources", return_value=[]),
            patch.object(installer.developments, "list_all", return_value=[]),
            patch.object(installer.config, "server_image", return_value="mlflow:new"),
        ):
            result = installer.upgrade_mlflow_tracking(session)

        self.assertEqual(result.image, "mlflow:new")
        self.assertEqual(save.call_args.args[1].image, "mlflow:new")

    def test_Status_NotInstalled_ReturnsDefaultBasePath(self) -> None:
        with patch("app.services.mlflow.installer.mlflow.get", return_value=None):
            result = installer.get_mlflow_status(SimpleNamespace(get=lambda *args: None))

        self.assertFalse(result.installed)
        self.assertEqual(result.status, "not_installed")
        self.assertEqual(result.base_path, "/api/mlflow/proxy/")

    def test_Status_ReadyRecordWithoutRunningPod_ReturnsCreating(self) -> None:
        entity = MlflowEntity(
            namespace="triton-control",
            deployment_name="mlflow",
            service_name="mlflow-service",
            image="mlflow:test",
            status="ready",
            status_message="previous",
        )
        with (
            patch("app.services.mlflow.installer.mlflow.get", return_value=entity),
            patch(
                "app.services.mlflow.installer.k8s.read_installation_readiness",
                return_value=(False, "still starting"),
            ),
        ):
            result = installer.get_mlflow_status(SimpleNamespace(get=lambda *args: None))

        self.assertEqual(result.status, "creating")
        self.assertEqual(result.status_message, "still starting")
        self.assertFalse(result.ready)

    def test_Status_Installed_ReportsClusterServiceUrl(self) -> None:
        entity = MlflowEntity(
            namespace="triton-control",
            deployment_name="mlflow",
            service_name="mlflow-service",
            image="mlflow:test",
            status="ready",
            status_message="ready",
        )
        with (
            patch("app.services.mlflow.installer.mlflow.get", return_value=entity),
            patch(
                "app.services.mlflow.installer.k8s.read_installation_readiness",
                return_value=(True, "MLflow pod is Running."),
            ),
        ):
            result = installer.get_mlflow_status(SimpleNamespace(get=lambda *args: None))

        self.assertTrue(result.ready)
        self.assertEqual(
            result.service_url,
            "http://mlflow-service.triton-control.svc.cluster.local:5000",
        )

    def test_Status_NotInstalled_HasEmptyServiceUrl(self) -> None:
        with patch("app.services.mlflow.installer.mlflow.get", return_value=None):
            result = installer.get_mlflow_status(SimpleNamespace(get=lambda *args: None))

        self.assertEqual(result.service_url, "")

    def test_InstallMlflow_ExistingInstallation_RaisesConflict(self) -> None:
        with patch("app.services.mlflow.installer.mlflow.get", return_value=object()):
            with self.assertRaises(ConflictError):
                installer.install_mlflow(self._request(), SimpleNamespace(get=lambda *args: None), {"role": "member"})

    def test_InstallMlflow_ApplyFails_CleansUpDatabaseRecord(self) -> None:
        saved: list[MlflowEntity] = []

        def save_entity(_session: object, entity: MlflowEntity) -> MlflowEntity:
            saved.append(entity)
            return entity

        with (
            patch("app.services.mlflow.installer.mlflow.get", return_value=None),
            patch(
                "app.services.mlflow.installer.mlflow.save",
                side_effect=save_entity,
            ),
            patch(
                "app.services.mlflow.installer.k8s.apply_installation_resources",
                side_effect=BadGatewayError("no cluster"),
            ),
            patch("app.services.mlflow.installer.mlflow.delete") as delete,
        ):
            with self.assertRaises(BadGatewayError):
                installer.install_mlflow(self._request(), SimpleNamespace(get=lambda *args: None), {"role": "member"})

        self.assertEqual(saved[-1].status, "failed")
        delete.assert_called_once()

    def test_uninstall_records_retryable_kubernetes_failure(self) -> None:
        # Arrange
        entity = MlflowEntity(namespace="test", deployment_name="tracking", service_name="tracking", image="test")
        session = MagicMock()
        self.enterContext(patch.object(installer.mlflow, "get", return_value=entity))
        save = self.enterContext(patch.object(installer.mlflow, "save"))
        self.enterContext(patch.object(k8s, "delete_installation_resources", side_effect=BadGatewayError("denied")))
        # Act
        with self.assertRaises(BadGatewayError) as error:
            installer.uninstall_mlflow(session)
        # Assert
        self.assertIn("denied", str(error.exception))
        save.assert_called_with(session, entity)
        self.assertEqual(entity.status, "delete_failed")
        self.assertIn("retry", entity.status_message)
        session.delete.assert_not_called()

    def test_deleting_status_after_restart(self):
        for minutes, expected in [(1, "deleting"), (6, "delete_failed")]:
            with self.subTest(minutes=minutes):
                # Arrange
                session = MagicMock()
                session.get.return_value = MlflowEntity(
                    namespace="test", deployment_name="tracking", service_name="tracking", image="fixture",
                    status="deleting", last_transition_at=datetime.utcnow() - timedelta(minutes=minutes),
                )
                # Act
                status = installer.get_mlflow_status(session)
                # Assert
                self.assertEqual(status.status, expected)
                self.assertFalse(status.ready)
                session.commit.assert_not_called()

    def test_active_uninstall_rejects_duplicate_cleanup(self):
        # Arrange
        session = MagicMock()
        session.get.return_value = MlflowEntity(status="deleting")
        cleanup = self.enterContext(patch.object(k8s, "delete_installation_resources"))
        # Act
        with self.assertRaises(ConflictError) as error:
            installer.uninstall_mlflow(session)
        # Assert
        self.assertIn("already in progress", str(error.exception))
        cleanup.assert_not_called()

    def test_uninstall_removes_only_installed_resources(self):
        for namespace, status in [("triton-control", "ready"), ("legacy-mlflow", "ready"), ("test", "deleting")]:
            with self.subTest(namespace=namespace):
                # Arrange
                session = MagicMock()
                entity = MlflowEntity(
                    namespace=namespace, deployment_name="mlflow", service_name="mlflow-service", image="fixture",
                    status=status, last_transition_at=datetime.utcnow() - timedelta(minutes=6),
                )
                session.get.return_value = entity
                with patch.object(k8s, "delete_installation_resources", return_value="Deployment/mlflow") as cleanup:
                    # Act
                    result = installer.uninstall_mlflow(session)
                # Assert
                cleanup.assert_called_once_with(
                    namespace=namespace, deployment_name="mlflow", service_name="mlflow-service",
                )
                session.delete.assert_called_once_with(entity)
                self.assertEqual(result.status, "deleted")

    def test_Manifests_DockerConfigProvided_AddsImagePullSecret(self) -> None:
        dockerconfigjson = '{"auths":{"registry.example":{"auth":"token"}}}'
        request = self._request().model_copy(update={"dockerconfigjson": dockerconfigjson})

        manifests = k8s._manifests(request, "mlflow", "mlflow", "mlflow-service", storage={})

        secret = manifests[0]
        deployment = next(item for item in manifests if item["kind"] == "Deployment")
        service = next(item for item in manifests if item["kind"] == "Service")
        probe = deployment["spec"]["template"]["spec"]["containers"][0]["readinessProbe"]
        self.assertIn("127.0.0.1:5001/health", probe["exec"]["command"][-1])
        self.assertEqual(secret["kind"], "Secret")
        self.assertEqual(secret["stringData"][".dockerconfigjson"], dockerconfigjson)
        self.assertFalse(any(item["kind"] == "PersistentVolumeClaim" for item in manifests))
        self.assertEqual(deployment["spec"]["template"]["spec"]["imagePullSecrets"], [{"name": "mlflow-pull-secret"}])
        self.assertEqual(service["metadata"]["name"], "mlflow-service")

    def test_Manifests_MlflowPod_UsesRestrictedSecurityContext(self) -> None:
        manifests = k8s._manifests(self._request(), "mlflow", "mlflow", "mlflow-service", storage={})

        deployment = next(manifest for manifest in manifests if manifest["kind"] == "Deployment")
        pod_spec = deployment["spec"]["template"]["spec"]
        container = pod_spec["containers"][0]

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
        self.assertEqual(
            container["securityContext"],
            {
                "allowPrivilegeEscalation": False,
                "capabilities": {"drop": ["ALL"]},
            },
        )
        command = " ".join(container["args"])
        self.assertIn("--allowed-hosts", command)
        self.assertIn("mlflow-service.mlflow.svc.cluster.local:5000", command)
        self.assertIn("--serve-artifacts", command)
        self.assertIn('--artifacts-destination "$MLFLOW_ARTIFACTS_DESTINATION"', command)
        self.assertNotIn("--default-artifact-root /mlflow-data/artifacts", command)

    def test_ApiStatus_ViewerIsRejected(self) -> None:
        with self.assertRaises(HTTPException) as raised:
            mlflow_api.get_mlflow_status(session=SimpleNamespace(get=lambda *args: None), claims={"role": "viewer"})
        self.assertEqual(raised.exception.status_code, 403)

    def test_ApiStatus_MemberDelegates(self) -> None:
        expected = mlflow_api.MlflowStatusResponse(
            installed=True,
            status="ready",
            ready=True,
            status_message="ok",
            base_path="/api/mlflow/proxy/",
            installation=mlflow_api.MlflowInstallResponse(
                namespace="triton-control",
                deployment_name="mlflow",
                service_name="mlflow-service",
                image="ghcr.io/mlflow/mlflow:v3.14.0",
                applied_resources=["Deployment/mlflow"],
            ),
        )
        with patch("app.api.mlflow_api.installer.get_mlflow_status", return_value=expected):
            result = mlflow_api.get_mlflow_status(
                session=SimpleNamespace(get=lambda *args: None), claims={"role": "member"},
            )
        self.assertEqual(result, expected)

    def test_ApiInstall_MemberDelegates(self) -> None:
        payload = self._request()
        expected = mlflow_api.MlflowInstallResponse(
            namespace="triton-control",
            deployment_name="mlflow",
            service_name="mlflow-service",
            image="ghcr.io/mlflow/mlflow:v3.14.0",
            applied_resources=["Deployment/mlflow"],
        )
        with patch("app.api.mlflow_api.installer.install_mlflow", return_value=expected) as mocked:
            result = mlflow_api.install_mlflow(
                payload, session=SimpleNamespace(get=lambda *args: None), claims={"role": "member"},
            )

        mocked.assert_called_once()
        self.assertEqual(result, expected)

    def test_ApiDelete_NonAdminIsRejectedBeforeUninstall(self) -> None:
        for role in ("member", "viewer"):
            with self.subTest(role=role), patch("app.api.mlflow_api.installer.uninstall_mlflow") as uninstall:
                with self.assertRaises(HTTPException) as denied:
                    mlflow_api.uninstall_mlflow(session=SimpleNamespace(), claims={"role": role})

                self.assertEqual(denied.exception.status_code, 403)
                uninstall.assert_not_called()

    def test_ApiDelete_AdminDelegates(self) -> None:
        expected = mlflow_api.MlflowDeleteResponse(
            status="deleted",
            message="Namespace deletion requested.",
            namespace="triton-control",
        )
        with patch("app.api.mlflow_api.installer.uninstall_mlflow", return_value=expected) as mocked:
            result = mlflow_api.uninstall_mlflow(
                session=SimpleNamespace(get=lambda *args: None), claims={"role": "admin"},
            )

        mocked.assert_called_once_with(ANY)
        self.assertEqual(result, expected)

    def test_ApiProxy_MemberDelegates(self) -> None:
        response = SimpleNamespace(status_code=200)
        with patch("app.api.mlflow_api.proxy.proxy_http", AsyncMock(return_value=response)) as mocked:
            result = asyncio.run(
                mlflow_api.proxy_mlflow(
                    request=SimpleNamespace(get=lambda *args: None),
                    path="api/2.0/mlflow/experiments/list",
                    claims={"role": "member"},
                )
            )
        mocked.assert_awaited_once()
        self.assertIs(result, response)

    def test_GetProxyServerUrl_NotInstalled_RaisesBadRequest(self) -> None:
        with patch("app.services.mlflow.installer.mlflow.get", return_value=None):
            with self.assertRaises(BadRequestError):
                installer.get_proxy_server_url(SimpleNamespace(get=lambda *args: None))

    def test_GetProxyServerUrl_FailedInstallation_RaisesBadRequest(self) -> None:
        with patch(
            "app.services.mlflow.installer.mlflow.get",
            return_value=SimpleNamespace(status="failed"),
        ):
            with self.assertRaises(BadRequestError):
                installer.get_proxy_server_url(SimpleNamespace(get=lambda *args: None))

    def test_KubernetesReadiness_CoversReadyErrorAndPending(self) -> None:
        with (
            patch("app.services.mlflow.kubernetes._client", return_value=object()),
            patch(
                "app.services.mlflow.kubernetes._ready_pod_name",
                return_value="mlflow-123",
            ),
        ):
            self.assertTrue(k8s.read_installation_readiness("ns", "mlflow")[0])

        with (
            patch("app.services.mlflow.kubernetes._client", return_value=object()),
            patch(
                "app.services.mlflow.kubernetes._ready_pod_name",
                return_value="",
            ),
            patch("app.services.mlflow.kubernetes._pod_error_reason", return_value="ImagePullBackOff"),
        ):
            ready, message = k8s.read_installation_readiness("ns", "mlflow")
            self.assertFalse(ready)
            self.assertIn("ImagePullBackOff", message)

        with (
            patch("app.services.mlflow.kubernetes._client", return_value=object()),
            patch(
                "app.services.mlflow.kubernetes._ready_pod_name",
                return_value="",
            ),
            patch("app.services.mlflow.kubernetes._pod_error_reason", return_value=""),
        ):
            self.assertIn("not Ready yet", k8s.read_installation_readiness("ns", "mlflow")[1])

    def test_InstallationWaitsUntilPodIsReady(self) -> None:
        with (
            patch("app.services.mlflow.kubernetes._ready_pod_name", side_effect=["", "mlflow-123"]) as ready,
            patch("app.services.mlflow.kubernetes._pod_error_reason", return_value=""),
            patch("app.services.mlflow.kubernetes.time.sleep") as sleep,
        ):
            k8s._wait_for_ready_pod(object(), "ns", "mlflow")
        self.assertEqual(ready.call_count, 2)
        sleep.assert_called_once_with(k8s._POD_WAIT_INTERVAL_SECONDS)

    def test_KubernetesPodHelpers_DetectRunningAndTerminalReasons(self) -> None:
        running = SimpleNamespace(
            metadata=SimpleNamespace(name="mlflow-123"),
            status=SimpleNamespace(
                phase="Running", container_statuses=[],
                conditions=[SimpleNamespace(type="Ready", status="True")],
            ),
        )
        failed = SimpleNamespace(
            metadata=SimpleNamespace(name="mlflow-456"),
            status=SimpleNamespace(phase="Failed", container_statuses=[]),
        )
        waiting = SimpleNamespace(
            metadata=SimpleNamespace(name="mlflow-789"),
            status=SimpleNamespace(
                phase="Pending",
                container_statuses=[
                    SimpleNamespace(state=SimpleNamespace(waiting=SimpleNamespace(reason="ImagePullBackOff")))
                ],
            ),
        )
        with patch("kubernetes.client.CoreV1Api") as core:
            core.return_value.list_namespaced_pod.return_value = SimpleNamespace(items=[running])
            self.assertEqual(k8s._ready_pod_name(object(), "ns", "mlflow"), "mlflow-123")
            running.status.conditions[0].status = "False"
            self.assertEqual(k8s._ready_pod_name(object(), "ns", "mlflow"), "")
            running.status.conditions = []
            self.assertEqual(k8s._ready_pod_name(object(), "ns", "mlflow"), "")
            core.return_value.list_namespaced_pod.return_value = SimpleNamespace(items=[failed])
            self.assertEqual(k8s._pod_error_reason(object(), "ns", "mlflow"), "Failed")
            core.return_value.list_namespaced_pod.return_value = SimpleNamespace(items=[waiting])
            self.assertEqual(k8s._pod_error_reason(object(), "ns", "mlflow"), "ImagePullBackOff")

    def test_DeleteInstallationResources_IgnoresNotFound(self) -> None:
        apps = MagicMock()
        core = MagicMock()
        apps.delete_namespaced_deployment.side_effect = ApiException(status=404)
        core.delete_namespaced_service.side_effect = ApiException(status=404)
        core.delete_namespaced_persistent_volume_claim.side_effect = ApiException(status=404)
        core.delete_namespaced_secret.side_effect = ApiException(status=404)
        with (
            patch("kubernetes.client.AppsV1Api", return_value=apps),
            patch(
                "kubernetes.client.CoreV1Api",
                return_value=core,
            ),
            patch("app.services.mlflow.kubernetes._client", return_value=object()),
        ):
            result = k8s.delete_installation_resources("ns", "mlflow", "mlflow-service")

        self.assertEqual(result, "No MLflow resources found to delete.")

    def test_DirectProxy_ReturnsFilteredResponseAndRewritesLocation(self) -> None:
        upstream = SimpleNamespace(
            headers={"location": "/#/runs", "content-length": "12", "x-test": "yes"},
            content=b"ok",
            status_code=302,
        )
        client = MagicMock()
        client.__enter__.return_value.request.return_value = upstream
        with patch("app.services.mlflow.proxy.httpx.Client", return_value=client):
            response = proxy._direct_proxy_http_sync(
                "http://mlflow:5000",
                "api/test",
                "GET",
                {},
                [("x", "1")],
                b"",
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["location"], "/api/mlflow/proxy/#/runs")
        self.assertEqual(response.headers["x-test"], "yes")

    def test_DirectProxy_HttpError_RaisesBadGateway(self) -> None:
        client = MagicMock()
        client.__enter__.return_value.request.side_effect = httpx.ConnectError("offline")
        with patch("app.services.mlflow.proxy.httpx.Client", return_value=client):
            with self.assertRaises(BadGatewayError):
                proxy._direct_proxy_http_sync("http://mlflow:5000", "", "GET", {}, [], b"")

    def test_ServiceIdentity_InvalidUrl_RaisesBadGateway(self) -> None:
        with self.assertRaises(BadGatewayError):
            proxy._service_identity("http://mlflow:5000")

    def test_ProxyRewriteLocation_AbsolutePath_AddsBasePrefix(self) -> None:
        headers = {"location": "/#/experiments"}
        proxy._rewrite_location_header(headers, "http://mlflow-service.triton-control.svc.cluster.local:5000")
        self.assertEqual(headers["location"], "/api/mlflow/proxy/#/experiments")

    def test_ProxyRequestSkipHeaders_StripsConditionalCacheHeaders(self) -> None:
        self.assertIn("if-none-match", proxy._REQUEST_SKIP_HEADERS)
        self.assertIn("if-modified-since", proxy._REQUEST_SKIP_HEADERS)
        self.assertIn("origin", proxy._REQUEST_SKIP_HEADERS)
        self.assertIn("referer", proxy._REQUEST_SKIP_HEADERS)
