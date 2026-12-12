"""Safe production-publication failure details."""

import unittest
from subprocess import CalledProcessError

from botocore.exceptions import EndpointConnectionError, SSLError

from app.exceptions import BadGatewayError, ServiceUnavailableError
from app.services.publication.errors import git_failure, publication_errors


class ProviderFailuresTests(unittest.TestCase):
    def test_git_failure_maps_only_known_causes(self):
        for stderr, reason in ((b"fatal: remote branch unknown", "branch unavailable on the remote"),
                               (b"403: secret-url", "access denied"), (b"unrecognized secret-url", "exit code 128")):
            with self.subTest(stderr=stderr):
                # Arrange
                error = CalledProcessError(128, ["git", "clone", "secret-url"], stderr=stderr)

                # Act
                detail = git_failure(error)

                # Assert
                self.assertEqual(detail, f"Git clone failed ({reason}).")

    def test_connection_errors_hide_provider_urls(self):
        for error, detail in ((EndpointConnectionError(endpoint_url="secret-url"), "could not connect"),
                              (SSLError(endpoint_url="secret-url", error="failed"), "TLS verification"),
                              (TimeoutError("secret-url"), "timed out")):
            with self.subTest(type=type(error)):
                # Arrange
                translate = publication_errors()

                # Act
                with self.assertRaises(BadGatewayError) as caught, translate:
                    raise error

                # Assert
                self.assertIn(detail, caught.exception.detail)
                self.assertNotIn("secret-url", caught.exception.detail)

    def test_unexpected_error_has_correlated_secret_free_log_and_message(self):
        # Arrange
        failure = RuntimeError("private-provider-token")
        capture = self.assertLogs("app.services.publication.errors", level="ERROR")

        # Act
        with capture as log, self.assertRaises(ServiceUnavailableError) as caught, publication_errors():
            raise failure

        # Assert
        reference = caught.exception.detail.removesuffix(".").rsplit(" ", 1)[-1]
        self.assertRegex(reference, "^[0-9a-f]{12}$")
        self.assertIn(reference, log.output[0])
        self.assertNotIn("private-provider-token", caught.exception.detail + log.output[0])
