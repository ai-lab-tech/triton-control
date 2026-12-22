import json
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.exceptions import RequestValidationError

from app import main


class MainAppTests(unittest.IsolatedAsyncioTestCase):
    def test_ParseHelpers_DifferentInputs_ReturnExpectedValues(self) -> None:
        self.assertTrue(main._parse_bool(" yes "))
        self.assertTrue(main._parse_bool(None, default=True))
        self.assertFalse(main._parse_bool("no"))
        self.assertEqual(main._parse_csv(" a, ,b "), ["a", "b"])
        self.assertEqual(main._parse_csv(None), [])

    async def test_RootHealthAndAuthMe_ReturnExpectedPayloads(self) -> None:
        self.assertEqual(await main.root(), {"message": "Hello from Triton Backend!"})
        self.assertEqual(await main.health_check(), {"status": "healthy"})
        request = type("Request", (), {"session": {}})()
        self.assertEqual(
            await main.auth_me(request, {
                "email": "user@example.test", "access_allowed": False, "credential_version": 3,
            }),
            {
                "authenticated": True,
                "access_allowed": False,
                "user": {
                    "email": "user@example.test", "access_allowed": False, "credential_version": 3,
                },
            },
        )
        self.assertEqual(request.session["user"]["email"], "user@example.test")
        self.assertFalse(request.session["user"]["access_allowed"])
        self.assertEqual(request.session["user"]["credential_version"], 3)

    async def test_Startup_InitializesDatabaseAndHealthRefresher(self) -> None:
        # Arrange
        with patch("app.main.init_db") as init_db, patch.object(main.instance_health_refresher, "start") as start, \
                patch.object(main.mlflow_migration, "start") as migrate, \
                patch.object(main.operation_worker, "start") as operations, \
                patch.object(main.capture_worker, "start") as capture, \
                patch.object(main.build_context_retention, "start") as retention, \
                patch.object(main, "sync_release_sources") as sync, \
                patch.object(main.perf_job_reconciler, "start") as start_perf:
            # Act
            await main.on_startup()

        # Assert
        init_db.assert_called_once()
        sync.assert_called_once()
        start.assert_called_once()
        migrate.assert_called_once()
        start_perf.assert_called_once()
        operations.assert_called_once()
        capture.assert_called_once()
        retention.assert_called_once()

    async def test_Shutdown_StopsBackgroundWorkersAndClients(self) -> None:
        with (
            patch.object(main.instance_health_refresher, "stop", AsyncMock()) as stop,
            patch.object(main.mlflow_migration, "stop", AsyncMock()) as stop_migration,
            patch.object(main.perf_job_reconciler, "stop") as stop_perf,
            patch.object(
                main.TritonService,
                "close_all_clients",
                AsyncMock(),
            ) as close_all_clients,
        ):
            await main.on_shutdown()

        stop.assert_awaited_once()
        stop_migration.assert_awaited_once()
        stop_perf.assert_called_once()
        close_all_clients.assert_awaited_once()

    async def test_RequestValidationError_ResponseDoesNotEchoSensitiveInput(self) -> None:
        validation_error = RequestValidationError(
            [
                {
                    "type": "value_error",
                    "loc": ("body",),
                    "msg": "Value error, public_app_url is required",
                    "input": {
                        "smtp_username": "admin@example.test",
                        "smtp_password": "do-not-return",
                    },
                    "ctx": {"error": ValueError("invalid configuration")},
                }
            ]
        )

        response = await main.sanitized_request_validation_error(type("Request", (), {})(), validation_error)
        payload = json.loads(response.body)

        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            payload,
            {
                "detail": [
                    {
                        "type": "value_error",
                        "loc": ["body"],
                        "msg": "Value error, public_app_url is required",
                    }
                ]
            },
        )
        self.assertNotIn("do-not-return", response.body.decode())
        self.assertNotIn("input", response.body.decode())

    def test_Run_HttpAndHttpsModes_PassExpectedUvicornConfig(self) -> None:
        with patch("uvicorn.run") as uvicorn_run, patch.object(main, "server_https_enabled", False):
            main.run()

        http_config = uvicorn_run.call_args.kwargs
        self.assertEqual(http_config["app"], "app.main:app")
        self.assertEqual(http_config["port"], 8000)
        self.assertNotIn("ssl_keyfile", http_config)

        with (
            patch("uvicorn.run") as uvicorn_run,
            patch.object(main, "server_https_enabled", True),
            patch(
                "app.main.os.getenv",
                side_effect=lambda key, default=None: {
                    "TLS_KEY_FILE": "/tls/key.pem",
                    "TLS_CERT_FILE": "/tls/cert.pem",
                }.get(key, default),
            ),
        ):
            main.run()

        https_config = uvicorn_run.call_args.kwargs
        self.assertEqual(https_config["ssl_keyfile"], "/tls/key.pem")
        self.assertEqual(https_config["ssl_certfile"], "/tls/cert.pem")
