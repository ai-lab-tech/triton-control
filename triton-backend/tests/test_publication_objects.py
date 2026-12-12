"""Fast tests for verification and transfer plans, independent of a provider."""

import base64
import hashlib
import io
import time
import unittest
from unittest.mock import Mock, call

from botocore.exceptions import ClientError

from app.exceptions import ConflictError
from app.schemas.lineage import FileEntry, InventoryV1
from app.services.publication.errors import PublicationError
from app.services.publication.models import (
    MULTIPART_BYTES,
    check_object_metadata,
    destination_files,
    require_versioning,
)


class DestinationObjectTests(unittest.TestCase):
    def setUp(self):
        self.body = b"weights"
        self.entry = FileEntry(path="m/1/weights", size=7, digest="sha256:" + hashlib.sha256(self.body).hexdigest())
        self.location = {"Bucket": "target", "Key": "models/m/1/weights"}
        self.client = Mock()
        self.head = {"ContentLength": 7, "VersionId": "v1"}
        self.client.get_object.return_value = {**self.head, "Body": io.BytesIO(self.body)}
        self.deadline = time.monotonic() + 30

    def test_verifies_bytes_when_checksum_is_absent(self):
        # Arrange
        head = self.head

        # Act
        check_object_metadata(self.client, self.location, head, self.entry, "v1", self.deadline)

        # Assert
        self.client.get_object.assert_called_once_with(**self.location, VersionId="v1")

    def test_verifies_bytes_for_composite_checksum(self):
        # Arrange
        head = {**self.head, "ChecksumSHA256": "multipart-digest-2"}

        # Act
        check_object_metadata(self.client, self.location, head, self.entry, "v1", self.deadline)

        # Assert
        self.client.get_object.assert_called_once_with(**self.location, VersionId="v1")

    def test_full_checksum_mismatch_rejects_without_streaming(self):
        # Arrange
        head = {**self.head, "ChecksumSHA256": base64.b64encode(bytes(32)).decode()}

        # Act
        with self.assertRaises(ConflictError) as error:
            check_object_metadata(self.client, self.location, head, self.entry, "v1", self.deadline)

        # Assert
        self.assertIn(self.entry.path, error.exception.detail)
        self.client.get_object.assert_not_called()

    def test_file_over_five_gib_gets_bounded_multipart_plan(self):
        # Arrange
        size = 5 * 1024**3 + 1
        inventory = InventoryV1(files=(self.entry.model_copy(update={"size": size}),))
        self.client.head_object.side_effect = ClientError({"Error": {"Code": "404"}}, "HeadObject")
        self.client.create_multipart_upload.return_value = {"UploadId": "parts"}
        self.client.generate_presigned_url.side_effect = lambda operation, **_: operation

        # Act
        uploads, versions = destination_files(self.client, "target", "models", inventory, self.deadline,
                                             prepare=True, require_versions=True)

        # Assert
        multipart = uploads[0]["multipart"]
        self.assertEqual(len(multipart["part_urls"]), 81)
        self.assertEqual(multipart["part_size"], MULTIPART_BYTES)
        self.assertEqual((multipart["complete_url"], multipart["abort_url"]),
                         ("complete_multipart_upload", "abort_multipart_upload"))
        self.assertIn(call("upload_part", Params={**self.location, "UploadId": "parts", "PartNumber": 81,
                                                  "ContentLength": 1}, ExpiresIn=3600),
                      self.client.generate_presigned_url.call_args_list)
        self.assertEqual(versions, [])

    def test_disabled_bucket_versioning_rejected(self):
        # Arrange
        self.client.get_bucket_versioning.return_value = {"Status": "Suspended"}

        # Act
        with self.assertRaises(PublicationError) as error:
            require_versioning(self.client, "target")

        # Assert
        self.assertIn("Versioning required", str(error.exception))
