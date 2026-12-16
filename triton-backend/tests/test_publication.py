"""Release publication conformance and integration with real versioned storage."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import uuid4

import boto3
from botocore import UNSIGNED
from botocore.config import Config
from botocore.exceptions import ClientError
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.core.canonical import canonical_bytes
from app.exceptions import AppError, BadRequestError
from app.schemas.materialization import MaterializationPlan, StorageBinding
from app.schemas.publication import PublicationReceipt
from app.schemas.validation import EvidenceEnvelope, ValidationManifest, ValidationReport
from app.services.gate_evidence import package_evidence, signing_message
from app.services.materialization.kubernetes import manifests
from app.services.materialization.normalization import MaterializationError
from app.services.materialization.s3 import VersionedS3
from app.services.publication.cli import main
from app.services.publication.errors import PublicationError, publication_errors
from app.services.publication.models import _upload, model_prefix, promote_models
from app.services.publication.service import publish
from app.services.publication.storage import GitStore, S3Store, checksum, run_git
from app.services.serving_metadata import load_metadata
from app.services.validation import artifact_subjects, document_digest
from tests.materialization_fixtures import IMAGE, LIMITS, policy
from tests.test_validation_contracts import ROOT, data

FIXTURES = ROOT / "contracts/serving/v1alpha1/fixtures"
ENDPOINT = os.getenv("CANDIDATE_IMPORT_TEST_S3_ENDPOINT")


class ReceiptSchemaTest(unittest.TestCase):
    def test_export_matches_schema(self):
        schema = ROOT / "contracts/publication/v1/PublicationReceipt.schema.json"
        self.assertEqual(json.loads(schema.read_bytes()), PublicationReceipt.model_json_schema())


class PublicationErrorsTest(unittest.TestCase):
    def test_git_rejects_changed_or_unreadable_release_without_overwriting_it(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        store = GitStore(root)
        key = "release-toy.r1.json"
        release = data("release")
        proposed = canonical_bytes(release)
        release["metadata"]["release"] = "r2"

        for current in (canonical_bytes(release), b"invalid"):
            with self.subTest(current=current[:20]):
                (root / key).write_bytes(current)

                with self.assertRaisesRegex(PublicationError, "Publication conflict"):
                    store.write(key, proposed)

                self.assertEqual(store.read(key), current)

    def test_missing_git_reaches_the_publisher(self):
        with patch("shutil.which", return_value=None), self.assertRaisesRegex(AppError, "backend image is missing Git"):
            with publication_errors():
                run_git("clone", "repository")

    def test_provider_errors_identify_the_operation_without_echoing_credentials(self):
        failures = (
            (ClientError({"Error": {"Code": "AccessDenied", "Message": "private-token"}}, "PutObject"),
             "S3 PutObject failed (AccessDenied)."),
            (subprocess.CalledProcessError(128, ["git", "-c", "hooks", "clone", "repository"],
                                           stderr=b"fatal: Authentication failed for https://private-token@host"),
             "Git clone failed (authentication failed)."),
        )
        for failure, message in failures:
            with self.subTest(message=message), self.assertRaises(AppError) as exc:
                with publication_errors():
                    raise failure
            self.assertEqual(exc.exception.detail, message)


class TransferDeadlineTest(unittest.TestCase):
    def test_expired_multipart_upload_is_aborted_before_completion(self):
        client = Mock()
        client.create_multipart_upload.return_value = {"UploadId": "upload"}
        client.upload_part.return_value = {"ETag": "part"}
        location = dict(Bucket="destination", Key="model")
        root = Path(self.enterContext(TemporaryDirectory()))
        file = root / "model"
        file.write_bytes(b"model")

        with patch("app.services.publication.models.MULTIPART_BYTES", 4), patch(
            "app.services.publication.models.time.monotonic", side_effect=[0, 1, 3]
        ), self.assertRaises(TimeoutError):
            _upload(client, location, file, deadline=2)

        client.upload_part.assert_called_once()
        client.abort_multipart_upload.assert_called_once_with(**location, UploadId="upload")
        client.complete_multipart_upload.assert_not_called()


@unittest.skipUnless(ENDPOINT, "requires disposable versioned S3")
class PublicationTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.client = boto3.client("s3", endpoint_url=ENDPOINT, aws_access_key_id="candidate_test",
                                   aws_secret_access_key="candidate_test_password", region_name="us-east-1")
        self.source, self.destination = ["publication-" + uuid4().hex for _ in range(2)]
        for bucket in (self.source, self.destination):
            self.client.create_bucket(Bucket=bucket)
            self.client.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
        self.store = S3Store(self.client, self.destination, "metadata")
        files = FIXTURES / "artifacts"
        for name in ("candidate.json", "lineage.json"):
            (self.root / name).write_bytes((files / name).read_bytes())
        inventory = json.loads((files / "inventory.json").read_bytes())
        self.weights = (files / "weights.txt").read_bytes()
        path = inventory["files"][0]["path"]
        location = dict(Bucket=self.source, Key="source/" + path)
        version = self.client.put_object(**location, Body=self.weights)["VersionId"]
        self.client.put_object(**location, Body=b"changed development bytes")
        self.write("plan", {"materializer_image": IMAGE, "source_inventory": inventory, "prepared_inventory": inventory,
                            "objects": [{"path": path, "version_id": version}]})
        release = data("release")
        spec = release["spec"]
        spec["repository"].update(uri=f"s3://{self.source}/source/", materializerImage=IMAGE)
        manifest_data = data("manifest")
        manifest_data["repository"] = spec["repository"]
        manifest = ValidationManifest.model_validate(manifest_data)
        subjects = artifact_subjects(manifest).model_dump(by_alias=True)
        report_data = data("report-passed")
        report_data.update(manifestDigest=document_digest(manifest), subjects=subjects)
        report = ValidationReport.model_validate(report_data)
        env = data("evidence")
        env["subjects"] = subjects
        env["report"]["digest"] = document_digest(report)
        envelope = EvidenceEnvelope.model_validate(env)
        key = Ed25519PrivateKey.generate()
        archive = package_evidence(manifest, report, envelope, key.sign(signing_message(envelope)).hex())
        (self.root / "validation-archive.json").write_bytes(archive)
        spec["validation"].update(subjects=subjects, digest=document_digest(envelope))
        self.write("release", release)
        self.target = json.loads((FIXTURES / "target.json").read_bytes())
        self.point_target()

    def write(self, name, value):
        (self.root / (name + ".json")).write_bytes(canonical_bytes(value))

    def point_target(self):
        self.target["spec"]["release"]["digest"] = load_metadata((self.root / "release.json").read_bytes()).digest
        self.write("target", self.target)

    def run_publish(self, store=None, previous=None):
        return publish(self.root, store or self.store, self.client, self.destination, "published", LIMITS, previous)

    def get(self, key, **options):
        with self.client.get_object(Bucket=self.destination, Key=key, **options)["Body"] as stream:
            return stream.read()

    pointer_key = "metadata/target-toy-production.json"

    def interrupt_release_write(self):
        write = self.store.write

        def interrupt(key, value):
            if key.startswith("release-"):
                raise InterruptedError()
            write(key, value)

        return patch.object(self.store, "write", side_effect=interrupt)

    def test_interruption_leaves_target_absent(self):
        with self.interrupt_release_write(), self.assertRaises(InterruptedError):
            self.run_publish()

        with self.assertRaises(ClientError) as absent:
            self.get(self.pointer_key)
        self.assertEqual(absent.exception.response["ResponseMetadata"]["HTTPStatusCode"], 404)

    def test_retry_finishes_interrupted_publication(self):
        with self.interrupt_release_write(), self.assertRaises(InterruptedError):
            self.run_publish()

        result = self.run_publish()

        self.assertEqual(load_metadata(self.get(self.pointer_key)).digest, result)

    def direct_release(self):
        release = json.loads((self.root / "release.json").read_bytes())
        release["spec"]["repository"]["materializerImage"] = None
        release["spec"]["validation"] = {"status": "not_tested"}
        self.write("release", release)
        self.point_target()
        plan = json.loads((self.root / "plan.json").read_bytes())
        self.write("plan", {**plan, "materializer_image": None})

        def publish_direct():
            return publish(self.root, self.store, self.client, self.destination, "published", LIMITS, None,
                           allow_untested=True)

        return publish_direct

    def test_direct_release_omits_empty_fields(self):
        # Arrange
        publish_direct = self.direct_release()

        # Act
        publish_direct()

        # Assert
        reference = load_metadata(self.get(self.pointer_key)).document.spec.release
        key = "metadata/" + reference.uri
        raw = self.get(key)
        spec = json.loads(raw)["spec"]
        self.assertEqual(spec["repositoryAccess"], "direct-s3")
        self.assertNotIn("materializerImage", spec["repository"])
        self.assertNotIn("security", spec)
        self.assertNotIn("lineage", spec)
        self.assertNotIn("preparedInventoryDigest", spec["repository"])
        metadata = load_metadata(raw)
        self.assertEqual(reference.digest, metadata.digest)

    def test_direct_release_accepts_legacy_retry(self):
        # Arrange
        publish_direct = self.direct_release()
        pointer = publish_direct()
        key = "metadata/" + load_metadata(self.get(self.pointer_key)).document.spec.release.uri
        metadata = load_metadata(self.get(key))
        legacy = self.client.put_object(Bucket=self.destination, Key=key, Body=metadata.canonical)

        # Act
        result = publish_direct()

        # Assert
        self.assertEqual(result, pointer)
        self.assertEqual(self.client.head_object(Bucket=self.destination, Key=key)["VersionId"], legacy["VersionId"])

    def test_workspace_rejects_missing_external_task_before_transfer(self):
        # Arrange
        with patch("app.services.publication.service.promote_models") as transfer:
            # Act
            with self.assertRaises(BadRequestError) as error, publication_errors():
                publish(self.root, self.store, self.client, self.destination, "published", LIMITS, None,
                        embed_lineage=True)

        # Assert
        self.assertIn("valid task ID", error.exception.detail)
        transfer.assert_not_called()
        self.assertIsNone(self.store.read("target-toy-production.json"))

    def test_workspace_retry_preserves_compact_release_and_restores_referenced_lineage(self):
        # Arrange
        release = json.loads((self.root / "release.json").read_bytes())
        lineage = release["spec"].pop("lineage")
        lineage.update(task_id=str(uuid4()), replaces_release=None)
        lineage["origin"]["record_id"] = release["metadata"]["release"]
        self.write("lineage", lineage)
        record = canonical_bytes(lineage)
        release["spec"]["lineageManifest"]["digest"] = checksum(record)
        self.write("release", release)
        self.point_target()
        pointer = self.run_publish()
        key = "metadata/release-toy.r1.json"
        stored = load_metadata(self.get(key)).document.model_dump(mode="json", by_alias=True, exclude_none=True)
        del stored["spec"]["repository"]["preparedInventoryDigest"]
        previous = self.client.put_object(Bucket=self.destination, Key=key, Body=canonical_bytes(stored))
        artifact = "metadata/" + stored["spec"]["lineageManifest"]["uri"]
        self.client.delete_object(Bucket=self.destination, Key=artifact)

        # Act
        result = publish(self.root, self.store, self.client, self.destination, "published", LIMITS, None,
                         embed_lineage=True)

        # Assert
        self.assertEqual(result, pointer)
        self.assertEqual(self.client.head_object(Bucket=self.destination, Key=key)["VersionId"], previous["VersionId"])
        self.assertEqual(self.get(artifact), record)

    def test_retry_resumes_an_immutable_inline_lineage_release_from_a_compact_bundle(self):
        self.run_publish()
        key = "release-toy.r1.json"
        identity_key = "identity-" + key
        original = json.loads((self.root / "release.json").read_bytes())
        legacy = json.loads(load_metadata(self.get("metadata/" + key)).canonical)
        legacy["spec"]["lineage"] = original["spec"]["lineage"]
        legacy["spec"]["repository"]["preparedInventoryDigest"] = original["spec"]["repository"]["inventoryDigest"]
        legacy_raw = canonical_bytes(load_metadata(canonical_bytes(legacy)).document.model_dump(
            mode="json", by_alias=True, exclude_none=True
        ))
        legacy_digest = load_metadata(legacy_raw).digest
        identity = json.loads(self.get("metadata/" + identity_key))
        identity["release_digest"] = legacy_digest
        identity["origin_release"] = "artifact-" + load_metadata(canonical_bytes(original)).digest[7:] + ".json"
        store = S3Store(self.client, self.destination, "interrupted")
        store.write(identity_key, canonical_bytes(identity))
        store.write(key, legacy_raw)

        del original["spec"]["lineage"]
        del original["spec"]["repository"]["preparedInventoryDigest"]
        original["spec"]["repositoryAccess"] = "direct-s3"
        self.write("release", original)
        self.point_target()
        self.run_publish(store)

        target = load_metadata(self.get("interrupted/target-toy-production.json"))
        self.assertEqual(target.document.spec.release.digest, legacy_digest)
        self.assertEqual(self.get("interrupted/" + key), legacy_raw)

    def test_compact_release_requires_matching_lineage_artifact(self):
        release = json.loads((self.root / "release.json").read_bytes())
        lineage = release["spec"].pop("lineage")
        lineage["runtime_image"] = "registry.example/test@" + "sha256:" + "1" * 64
        self.write("lineage", lineage)
        release["spec"]["lineageManifest"]["digest"] = checksum((self.root / "lineage.json").read_bytes())
        self.write("release", release)
        self.point_target()
        with self.assertRaisesRegex(ValueError, "Lineage manifest differs"):
            self.run_publish()

    def test_completed_publication_is_idempotent(self):
        expected = self.run_publish()
        version = self.client.head_object(Bucket=self.destination, Key=self.pointer_key)["VersionId"]

        result = self.run_publish()

        self.assertEqual(result, expected)
        self.assertEqual(self.client.head_object(Bucket=self.destination, Key=self.pointer_key)["VersionId"], version)

    def test_frozen_versions_produce_a_deployable_plan_after_source_changes(self):
        plan = json.loads((self.root / "plan.json").read_bytes())
        self.client.put_object(Bucket=self.source, Key="source/unrelated", Body=b"new")
        self.client.delete_object(Bucket=self.source, Key="source/" + plan["objects"][0]["path"])

        with patch("app.services.publication.models.TemporaryDirectory", side_effect=AssertionError("model staging")):
            result = self.run_publish()

        receipt = PublicationReceipt.model_validate_json(self.get("metadata/receipt-" + result[7:] + ".json"))
        copied = MaterializationPlan.model_validate_json(self.get("metadata/" + receipt.published_plan))
        release = load_metadata(self.get("metadata/release-toy.r1.json")).document
        prefix = release.spec.repository.uri.removeprefix(f"s3://{self.destination}/").rstrip("/")
        reference = copied.objects[0]
        self.assertEqual(self.get(prefix + "/" + reference.path, VersionId=reference.version_id), self.weights)
        assert receipt.validation_archive is not None
        self.assertEqual(self.get("metadata/" + receipt.validation_archive),
                         (self.root / "validation-archive.json").read_bytes())
        binding = StorageBinding(bucket=self.destination, prefix=prefix, secret_name="storage")
        resources = manifests(release, copied, policy(), binding, name="toy", namespace="test", limits=LIMITS)
        self.assertIn("Pod", [resource["kind"] for resource in resources])

    def test_unversioned_destination_verifies_files_on_publication_and_read(self):
        bucket = "publication-" + uuid4().hex
        self.client.create_bucket(Bucket=bucket)
        store = S3Store(self.client, bucket, "metadata", require_versions=False)
        result = publish(self.root, store, self.client, bucket, "published", LIMITS, None, require_versions=False)

        def metadata(key):
            with self.client.get_object(Bucket=bucket, Key="metadata/" + key)["Body"] as stream:
                return stream.read()

        receipt = PublicationReceipt.model_validate_json(metadata("receipt-" + result[7:] + ".json"))
        plan = MaterializationPlan.model_validate_json(metadata(receipt.published_plan))
        self.assertIsNone(plan.objects[0].version_id)
        release = load_metadata(metadata("release-toy.r1.json")).document
        prefix = release.spec.repository.uri.removeprefix(f"s3://{bucket}/").rstrip("/")
        reader = VersionedS3(self.client, bucket, prefix)
        reader.download(plan, self.root / "download", LIMITS)
        path = plan.objects[0].path
        self.assertEqual((self.root / "download" / path).read_bytes(), self.weights)
        self.client.put_object(Bucket=bucket, Key=prefix + "/" + path, Body=bytes(len(self.weights)))
        with self.assertRaisesRegex(MaterializationError, "content differs"):
            reader.download(plan, self.root / "changed", LIMITS)

    def test_direct_release_rejects_replaced_destination_version(self):
        plan = MaterializationPlan.model_validate_json((self.root / "plan.json").read_bytes())
        entry, = plan.source_inventory.files
        prefix = model_prefix("published", plan)
        location = {"Bucket": self.destination, "Key": prefix + "/" + entry.path}
        version = self.client.put_object(**location, Body=self.weights)["VersionId"]
        self.client.put_object(**location, Body=b"later destination version")
        plan = plan.model_copy(update={"objects": (plan.objects[0].model_copy(update={"version_id": version}),)})

        with self.assertRaisesRegex(ValueError, "version differs"):
            promote_models(self.client, f"s3://{self.destination}/{prefix}", self.destination,
                           "published", plan, LIMITS, source_client=self.client)

    def test_missing_materializer_fails_before_model_transfer(self):
        release = json.loads((self.root / "release.json").read_bytes())
        release["spec"]["repository"].pop("materializerImage")
        release["spec"]["validation"]["subjects"]["materializerImage"] = None
        self.write("release", release)
        self.point_target()

        with self.assertRaisesRegex(ValueError, "plan and release inputs differ"):
            self.run_publish()

        self.assertEqual(self.client.list_objects_v2(Bucket=self.destination)["KeyCount"], 0)

    def test_target_update_rejects_stale_digest(self):
        expected = self.run_publish()
        self.target["spec"]["replicas"] = 2
        self.point_target()

        with self.assertRaisesRegex(ValueError, "Publication conflict"):
            self.run_publish(previous="sha256:" + "0" * 64)

        self.assertEqual(load_metadata(self.get(self.pointer_key)).digest, expected)

    def test_target_update_accepts_canonical_digest_of_formatted_json(self):
        formatted = json.dumps(self.target, indent=2).encode()
        self.client.put_object(Bucket=self.destination, Key=self.pointer_key, Body=formatted)

        result = self.run_publish(previous=load_metadata(formatted).digest)

        self.assertEqual(load_metadata(self.get(self.pointer_key)).digest, result)

    def test_origin_cannot_be_reused_under_a_different_label(self):
        expected = self.run_publish()
        release = json.loads((self.root / "release.json").read_bytes())
        release["metadata"]["release"] = "r2"
        self.write("release", release)
        self.point_target()

        with self.assertRaisesRegex(ValueError, "Publication conflict at origin-"):
            self.run_publish(previous=expected)

        self.assertEqual(load_metadata(self.get(self.pointer_key)).digest, expected)

    def test_label_cannot_be_reused_for_a_different_origin(self):
        expected = self.run_publish()
        release = json.loads((self.root / "release.json").read_bytes())
        release["spec"]["lineage"]["origin"]["record_id"] = "conflicting-release"
        self.write("lineage", release["spec"]["lineage"])
        release["spec"]["lineageManifest"]["digest"] = checksum((self.root / "lineage.json").read_bytes())
        self.write("release", release)
        self.point_target()

        with self.assertRaisesRegex(ValueError, "Publication conflict at identity-"):
            self.run_publish(previous=expected)

        self.assertEqual(load_metadata(self.get(self.pointer_key)).digest, expected)

    def test_unauthorized_publisher_cannot_create_target(self):
        anonymous = boto3.client("s3", endpoint_url=ENDPOINT, region_name="us-east-1",
                                 config=Config(signature_version=UNSIGNED))
        self.addCleanup(anonymous.close)
        with self.assertRaises(ClientError) as denied:
            S3Store(anonymous, self.destination, "metadata").write("target-toy.json", b"unauthorized")
        self.assertEqual(denied.exception.response["ResponseMetadata"]["HTTPStatusCode"], 403)
        with self.assertRaises(ClientError) as absent:
            self.get("metadata/target-toy.json")
        self.assertEqual(absent.exception.response["ResponseMetadata"]["HTTPStatusCode"], 404)

    def test_git_publication_order_and_receipt(self):
        repo = self.root / "git"
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        env = {
            "GIT_AUTHOR_NAME": "Test Publisher", "GIT_COMMITTER_NAME": "Test Publisher",
            "GIT_AUTHOR_EMAIL": "fixture@example.invalid", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
            "AWS_ACCESS_KEY_ID": "candidate_test", "AWS_SECRET_ACCESS_KEY": "candidate_test_password",
            "AWS_ENDPOINT_URL_S3": str(ENDPOINT), "AWS_DEFAULT_REGION": "us-east-1",
        }
        formatted = json.dumps(self.target, indent=2).encode()
        (repo / "target-toy-production.json").write_bytes(formatted)
        remote = self.root / "remote.git"
        self.write("limits", {"max_bytes": 1024**2, "max_file_bytes": 1024**2, "deadline_seconds": 30})
        args = ["triton-publish-release", str(self.root), "--limits", str(self.root / "limits.json"),
                "--model-bucket", self.destination, "--model-prefix", "published",
                "--previous-target", load_metadata(formatted).digest, "git", str(remote), "main"]
        with patch.dict(os.environ, env), patch.object(sys, "argv", args):
            subprocess.run(["git", "add", "target-toy-production.json"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "Initial"], cwd=repo, check=True)
            subprocess.run(["git", "clone", "--bare", "-q", str(repo), str(remote)], check=True)
            status = main()
        self.assertEqual(status, 0)
        target = subprocess.check_output(["git", "show", "main:target-toy-production.json"], cwd=remote)
        result = load_metadata(target).digest
        history = subprocess.check_output(["git", "log", "--format=%s", "-3"], cwd=remote, text=True).splitlines()
        self.assertEqual(history, ["Publish target-toy-production.json", "Publish receipt-" + result[7:] + ".json",
                                   "Publish release-toy.r1.json"])
