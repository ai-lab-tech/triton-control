"""Folder preflight and config verification without Kubernetes or S3."""

import hashlib
import io
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from app.exceptions import BadRequestError, ConflictError, UnprocessableEntityError
from app.schemas.candidate_import import ModelInventory
from app.schemas.lineage import FileEntry, InventoryV1
from app.schemas.materialization import MaterializationPlan, ObjectVersion
from app.services.candidates.artifacts import CaptureLimits
from app.services.publication import folder


class FolderChecksTests(unittest.TestCase):
    def config_fixture(
        self, data: bytes, root_helper: bool = False
    ) -> tuple[Mock, str, str, MaterializationPlan, tuple[ModelInventory, ...], str]:
        path = "m/config.pbtxt"
        config = FileEntry(path=path, size=len(data), digest="sha256:" + hashlib.sha256(data).hexdigest())
        files = [config]
        if root_helper:
            files.append(FileEntry(path="m/model.py", size=0, digest="sha256:" + "0" * 64))
        inventory = InventoryV1(files=tuple(files))
        plan = MaterializationPlan(materializer_image=None, source_inventory=inventory, prepared_inventory=inventory,
                                   objects=tuple(ObjectVersion(path=f.path, version_id="v1") for f in files))
        client = Mock()
        client.get_object.return_value = {"Body": io.BytesIO(data), "VersionId": "v1"}
        return client, "bucket", "prefix", plan, (ModelInventory(name="m", backend=None, versions=("1",)),), "r26.06"

    def test_mismatch_shows_config_path_and_exact_name_change(self):
        args = self.config_fixture(b'name: "other" backend: "python"')

        with self.assertRaises(BadRequestError) as error:
            folder.checked_configs(*args, CaptureLimits())

        self.assertEqual(error.exception.detail, 'Model name mismatch in m/config.pbtxt. '
                         'Change name: "other" to name: "m" to match the folder.')

    def test_rejects_malformed_config_before_publication(self):
        # Arrange
        args = self.config_fixture(b'backend: "python" invalid_field: 1')

        # Act
        with self.assertRaises(UnprocessableEntityError) as error:
            folder.checked_configs(*args, CaptureLimits())

        # Assert
        self.assertIn("Invalid Triton config.pbtxt", error.exception.detail)

    def test_rejects_root_python_helper_for_other_backends(self):
        # Arrange
        args = self.config_fixture(b'name: "m" backend: "onnxruntime"', root_helper=True)

        # Act
        with self.assertRaises(BadRequestError) as error:
            folder.checked_configs(*args, CaptureLimits())

        # Assert
        self.assertIn("Python backend", error.exception.detail)

    def test_limits_config_read_before_parsing(self):
        # Arrange
        args = self.config_fixture(b'a' * 64)
        limits = CaptureLimits(max_config_bytes=32)

        # Act
        with self.assertRaises(ConflictError) as error:
            folder.checked_configs(*args, limits)

        # Assert
        self.assertIn("config differs", error.exception.detail)

    def test_required_validation_blocks_folder_preflight(self):
        # Arrange
        self.enterContext(patch.object(folder.publish_destinations, "publication_plan"))
        policy = SimpleNamespace(require_model_validation=True)
        self.enterContext(patch.object(folder, "effective", return_value=policy))
        writer = self.enterContext(patch.object(folder.workspace, "s3_writer"))

        # Act
        with self.assertRaises(ConflictError) as error:
            folder.preflight(Mock(), {}, uuid4(), Mock())

        # Assert
        self.assertIn("passing model test", error.exception.detail)
        writer.assert_not_called()

    def test_preflight_validates_required_destination_versioning(self):
        # Arrange
        plan = Mock()
        plan.destination.require_s3_versioning = True
        plan.destination.models.bucket = "target"
        self.enterContext(patch.object(folder, "_settings", return_value=(plan, None, None, None)))
        self.enterContext(patch.object(folder.workspace, "writer", return_value=(None, None)))
        store = self.enterContext(patch.object(folder.workspace, "s3_writer")).return_value
        store.get_bucket_versioning.return_value = {"Status": "Suspended"}

        # Act
        with self.assertRaises(BadRequestError) as error:
            folder.preflight(Mock(), {}, uuid4(), Mock())

        # Assert
        self.assertIn("Versioning required", error.exception.detail)
        store.get_bucket_versioning.assert_called_once_with(Bucket="target")
