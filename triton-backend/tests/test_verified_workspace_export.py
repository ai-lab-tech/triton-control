"""Verify immutable workspace receipts without transferring model weights."""

import unittest
from pathlib import Path
from unittest.mock import Mock

from app.exceptions import ConflictError
from app.services.builds.contexts_storage import ContextStore
from app.services.candidates.artifacts import CaptureLimits
from app.services.candidates.verified_export import VerifiedExport


class VerifiedExportTests(unittest.TestCase):
    def setUp(self):
        self.size = 5 * 1024**3 + 1
        self.client = Mock()
        self.export = VerifiedExport(ContextStore(self.client, "models"), "prefix/",
                                     {"model/1/model.bin": (self.size, "sha256:" + "1" * 64, "version")}, {})
        self.limits = CaptureLimits()

    def test_registered_shard_over_five_gib_uses_immutable_metadata(self):
        # Arrange
        self.client.head_object.return_value = {"VersionId": "version", "ContentLength": self.size}

        # Act
        result = self.export.capture(Path("."), self.limits)

        # Assert
        self.assertEqual(result.inventory.files[0].size, self.size)
        self.client.head_object.assert_called_once_with(Bucket="models", Key="prefix/model/1/model.bin",
                                                       VersionId="version")
        self.client.get_object.assert_not_called()

    def test_changed_object_version_prevents_registration(self):
        # Arrange
        self.client.head_object.return_value = {"VersionId": "replacement", "ContentLength": self.size}

        # Act
        with self.assertRaises(ConflictError) as error:
            self.export.capture(Path("."), self.limits)

        # Assert
        self.assertIn("verified version", error.exception.detail)
