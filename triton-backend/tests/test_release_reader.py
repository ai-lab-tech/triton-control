"""Manual import and discovery consume the same verified snapshot."""

import hashlib
import io
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import boto3
from botocore.response import StreamingBody
from botocore.stub import Stubber
from pydantic import SecretStr
from urllib3.exceptions import ProtocolError

from app.exceptions import BadGatewayError, ForbiddenError
from app.schemas.serving_metadata import MetadataSource
from app.services import release_reader
from app.services.local_bindings import ResolvedCredential
from app.services.release_reader.types import IncompletePublication, MetadataIntegrityError
from app.services.serving_metadata import MAX_BYTES

FIXTURES = Path(__file__).resolve().parents[2] / "contracts/serving/v1alpha1/fixtures"
TARGET = (FIXTURES / "target.json").read_bytes()
RELEASE = (FIXTURES / "release-manual.json").read_bytes()


class S3ReadTests(unittest.TestCase):
    def setUp(self):
        self.source = MetadataSource.model_validate_json((FIXTURES / "source-s3.json").read_bytes())
        self.bucket = self.source.spec.location.bucket
        self.key = self.source.spec.location.key
        self.release_key = "targets/release-manual.json"
        self.binding = ResolvedCredential(
            "s3",
            {"bucket": self.bucket, "prefix": "targets", "endpoint": "https://s3.example.test"},
            SecretStr("reader"),
            SecretStr("fixture-token"),
        )
        self.client = boto3.client(
            "s3", region_name="us-east-1", aws_access_key_id="fixture", aws_secret_access_key="fixture"
        )
        self.stub = Stubber(self.client)
        self.stub.activate()
        self.addCleanup(self.stub.deactivate)
        self.factory = self.enter_patch(patch.object(release_reader, "open_client", return_value=self.client))

    def enter_patch(self, patcher):
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def queue(self, key, data, version=None, requested=None):
        response = {"ContentLength": len(data), "Body": StreamingBody(io.BytesIO(data), len(data))}
        if version is not None:
            response["VersionId"] = version
        args = {"Bucket": self.bucket, "Key": key}
        if requested is not None:
            args["VersionId"] = requested
        self.stub.add_response("get_object", response, args)

    def test_interrupted_stream_is_a_provider_error(self):
        raw = Mock()
        raw.read.side_effect = ProtocolError("interrupted")
        self.stub.add_response("get_object", {"Body": StreamingBody(raw, 4), "ContentLength": 4})

        with self.assertRaises(BadGatewayError):
            release_reader.read_bound_release(self.source, self.binding)
        raw.close.assert_called_once()

    def test_missing_content_length_still_enforces_size_limit(self):
        for data in (TARGET, b"x" * (MAX_BYTES + 1)):
            with self.subTest(size=len(data)):
                body = StreamingBody(io.BytesIO(data), None)
                self.stub.add_response("get_object", {"Body": body})
                if data == TARGET:
                    self.queue(self.release_key, RELEASE)
                    release_reader.read_bound_release(self.source, self.binding)
                else:
                    with self.assertRaises(MetadataIntegrityError):
                        release_reader.read_bound_release(self.source, self.binding)
                self.stub.assert_no_pending_responses()

    def test_manual_and_scheduled_reads_return_the_same_pinned_publication(self):
        # Arrange
        for _ in range(2):
            self.queue(self.key, TARGET, "target-3", requested="target-3")
            self.queue(self.release_key, RELEASE, "release-1")
        session, actor = Mock(), {"email": "operator@example.test"}
        row = SimpleNamespace(retired=False, document=self.source.model_dump(by_alias=True))
        self.enter_patch(patch.object(release_reader.release_sources, "get", return_value=row))
        authorize = self.enter_patch(patch.object(release_reader, "resolve_source_read", return_value=self.binding))

        # Act
        manual = release_reader.read_release(session, actor, self.source.metadata.name, s3_version_id="target-3")
        scheduled = release_reader.read_bound_release(self.source, self.binding, s3_version_id="target-3")

        # Assert
        self.assertEqual(manual, scheduled)
        authorize.assert_called_once_with(session, actor, self.source)
        self.assertEqual((manual.target_object.version_id, manual.release_object.version_id), ("target-3", "release-1"))
        self.assertEqual(manual.target_object.content_hash, "sha256:" + hashlib.sha256(TARGET).hexdigest())
        self.assertEqual(manual.release_digest, manual.target.spec.release.digest)
        self.assertEqual(manual.release.metadata.name, "toy")
        self.assertEqual(session.mock_calls, [])
        self.stub.assert_no_pending_responses()

    def test_unversioned_identity_and_changed_pointer(self):
        # Arrange
        self.queue(self.key, TARGET, "null")
        self.queue(self.release_key, RELEASE)
        self.queue(self.key, TARGET + b"\n")

        # Act
        first = release_reader.read_bound_release(self.source, self.binding)
        with self.assertRaises(MetadataIntegrityError):
            release_reader.read_bound_release(
                self.source,
                self.binding,
                expected_target_hash=first.target_object.content_hash,
            )

        # Assert
        self.assertIsNone(first.target_object.version_id)
        self.assertIsNone(first.release_object.version_id)
        self.assertEqual(first.release_object.content_hash, "sha256:" + hashlib.sha256(RELEASE).hexdigest())
        self.stub.assert_no_pending_responses()

    def test_versioned_replay_reads_both_selected_versions(self):
        # Arrange
        self.queue(self.key, TARGET, "old-pointer", requested="old-pointer")
        self.queue(self.release_key, RELEASE, "old-release", requested="old-release")

        # Act
        result = release_reader.read_bound_release(
            self.source,
            self.binding,
            s3_version_id="old-pointer",
            s3_release_version_id="old-release",
            expected_target_hash="sha256:" + hashlib.sha256(TARGET).hexdigest(),
        )

        # Assert
        self.assertEqual(result.release_object.version_id, "old-release")
        self.stub.assert_no_pending_responses()

    def test_missing_release_and_denied_access_have_distinct_errors(self):
        for code, error in (("NoSuchKey", IncompletePublication), ("AccessDenied", ForbiddenError)):
            with self.subTest(code=code):
                # Arrange
                self.queue(self.key, TARGET)
                self.stub.add_client_error(
                    "get_object",
                    code,
                    expected_params={"Bucket": self.bucket, "Key": self.release_key},
                )

                # Act / Assert
                with self.assertRaises(error):
                    release_reader.read_bound_release(self.source, self.binding)
                self.stub.assert_no_pending_responses()

    def test_out_of_scope_references_and_targets_are_rejected_before_fetching_release(self):
        for path, target in (
            ("s3://another-bucket/file", "toy-production"),
            ("s3://synthetic-metadata/elsewhere/file", "toy-production"),
            ("release-manual.json", "other-target"),
        ):
            with self.subTest(path=path, target=target):
                # Arrange
                pointer = json.loads(TARGET)
                pointer["metadata"]["name"] = target
                pointer["spec"]["release"]["uri"] = path
                self.queue(self.key, json.dumps(pointer).encode())

                # Act / Assert
                with self.assertRaises(ForbiddenError):
                    release_reader.read_bound_release(self.source, self.binding)
                self.stub.assert_no_pending_responses()

    def test_corrupt_release_or_invalid_document_fails_integrity_check(self):
        for content in (RELEASE.replace(b'"release": "r1"', b'"release": "r2"'), b"invalid", b"x" * (MAX_BYTES + 1)):
            with self.subTest(size=len(content)):
                # Arrange
                self.queue(self.key, TARGET)
                self.queue(self.release_key, content)

                # Act / Assert
                with self.assertRaises(MetadataIntegrityError):
                    release_reader.read_bound_release(self.source, self.binding)
                self.stub.assert_no_pending_responses()

    def test_revoked_access_stops_before_provider_call(self):
        # Arrange
        row = SimpleNamespace(retired=False, document=self.source.model_dump(by_alias=True))
        self.enter_patch(patch.object(release_reader.release_sources, "get", return_value=row))
        self.enter_patch(patch.object(release_reader, "resolve_source_read", side_effect=ForbiddenError("Revoked")))

        # Act
        with self.assertRaises(ForbiddenError):
            release_reader.read_release(Mock(), {"email": "former@example.test"}, self.source.metadata.name)

        # Assert
        self.factory.assert_not_called()
