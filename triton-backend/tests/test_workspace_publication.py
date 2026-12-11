"""A task publication consumes a retained validation result and returns a pinned release."""

import os
import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import boto3
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.core.canonical import digest
from app.core.crypto import encrypt_secret
from app.db.entities import OperationEntity, S3ProfileEntity
from app.exceptions import ConflictError
from app.repositories import operations, preparation as task_records
from app.schemas.preparation import TaskCreate, TaskRevision
from app.schemas.publish_destinations import DestinationInput, NewConnection, WorkspacePublish
from app.schemas.validation import ValidationReport
from app.services import preparation, publish_destinations
from app.services.candidate_validation.attestation import attest
from app.services.candidate_validation.workspace import Evaluation, Option, SharedInputs, resolve
from app.services.candidates.artifacts import S3ArtifactStore
from app.services.publication import workspace
from app.services.serving_metadata import load_metadata
from app.services.validation import artifact_subjects, document_digest
from tests.test_candidate_import import CandidateFixture, request
from tests.test_candidate_validation import bound_manifest, fixture

ENDPOINT = os.getenv("CANDIDATE_IMPORT_TEST_S3_ENDPOINT")


@unittest.skipUnless(ENDPOINT, "requires disposable versioned S3")
class WorkspacePublication(CandidateFixture, unittest.TestCase):
    def test_publishes_tested_bytes_and_reopens_same_receipt(self):
        self.check_publication(require_versions=True)

    def test_publishes_to_unversioned_destination_and_reopens_same_receipt(self):
        self.check_publication(require_versions=False)

    def test_admin_can_allow_publication_without_any_test_environment_or_report(self):
        self.check_publication(require_versions=False, untested=True)

    def check_publication(self, *, require_versions, untested=False):
        client = boto3.client(
            "s3",
            endpoint_url=ENDPOINT,
            region_name="us-east-1",
            aws_access_key_id="candidate_test",
            aws_secret_access_key="candidate_test_password",
        )
        self.addCleanup(client.close)
        bucket = "workspace-" + uuid4().hex
        client.create_bucket(Bucket=bucket)
        client.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
        destination_bucket = "destination-" + uuid4().hex
        client.create_bucket(Bucket=destination_bucket)
        if require_versions:
            client.put_bucket_versioning(Bucket=destination_bucket, VersioningConfiguration={"Status": "Enabled"})
        task = preparation.create_task(self.session, self.admin, TaskCreate(title="Publish iris"))
        task = preparation.claim(self.session, self.engineer, task.id, TaskRevision(expected_revision=1))
        claims = {**self.engineer, "build_task_id": str(task.id)}
        imported = self.do_import(
            request(task_id=task.id, expected_task_revision=task.revision), store=S3ArtifactStore(client, bucket)
        )
        reference, defaults = bound_manifest()
        if untested:
            from app.schemas.preparation_settings import PreparationLimits
            from app.services import preparation_settings
            from app.services.candidate_validation.workspace import overview
            from app.services.candidate_validation.execution import ValidationAdapter
            from app.services.operations import service
            self.enterContext(patch.dict(service.adapters, {operations.VALIDATION_KIND: ValidationAdapter()}))
            self.enterContext(patch.dict(os.environ, S3_SECRET_ENCRYPTION_KEY="workspace-test"))
            self.enterContext(patch("app.repositories.builds.validation_images", return_value=[reference.image]))
            self.enterContext(patch("app.services.candidate_validation.workspace.validation_namespace",
                                    side_effect=AssertionError("Publication must not need a validation namespace")))
            preparation_settings.update(self.session, self.admin, PreparationLimits(require_model_validation=False))
            state = overview(self.session, claims, task.id)
            self.assertIs(state["validationRequired"], False)
            identity = state["untestedChoices"][0]["identity"]
            attempt_id = None
        else:
            inputs = SharedInputs(
                evaluator=defaults.evaluator,
                claim=defaults.claim,
                policy=defaults.policy,
                storage=defaults.storage.model_copy(
                    update={"bucket": bucket, "prefix": "", "endpoint": ENDPOINT, "allow_http": True}
                ),
            )
            selected = inputs.for_candidate(imported)
            evaluation = Evaluation(
                label="iris",
                image=reference.image,
                dataset=reference.dataset,
                expected=reference.expected_outputs,
                criteria=reference.criteria,
                resources=reference.startup.resources_per_replica,
                targets=reference.supported_targets,
            )
            manifest = resolve(imported, selected, evaluation)
            identity = document_digest(manifest)
            option = Option("iris", imported.candidate_digest, manifest, selected)
            report = ValidationReport.model_validate(
                {
                    **fixture("report-passed"),
                    "manifestDigest": identity,
                    "completedAt": datetime.now(timezone.utc),
                    "subjects": artifact_subjects(manifest),
                }
            )
            key = self.root / "key"
            key.write_text(Ed25519PrivateKey.generate().private_bytes_raw().hex())
            self.enterContext(
                patch.dict(
                    os.environ, TRITON_VALIDATION_SIGNING_KEY_FILE=str(key), S3_SECRET_ENCRYPTION_KEY="workspace-test"
                )
            )
            attempt = OperationEntity(
                id=uuid4().hex,
                actor_id=2,
                kind=operations.VALIDATION_KIND,
                target=str(task.id),
                idempotency_key="test",
                state="succeeded",
                payload_hash=identity[7:],
                payload={},
                result={
                    "report": report.model_dump(mode="json", by_alias=True),
                    "reportDigest": document_digest(report),
                    "manifestDigest": identity,
                    **attest(report),
                },
            )
            self.session.add(attempt)
            attempt_id = attempt.id

        self.session.add(
            S3ProfileEntity(
                name="reader",
                owner_user_id=1,
                endpoint=ENDPOINT,
                bucket=bucket,
                access_key="candidate_test",
                secret_key_enc=encrypt_secret("candidate_test_password"),
            )
        )
        self.session.commit()
        config = NewConnection.model_validate(
            {
                "name": "writer",
                "kind": "s3",
                "endpoint": "https://s3.test",
                "credentials": {"access_key": "candidate_test", "secret": "candidate_test_password"},
            }
        )
        writer = publish_destinations.add_connection(self.session, self.admin, config)
        with patch.object(publish_destinations.connections, "check_s3"):
            dest = publish_destinations.save(
                self.session,
                self.admin,
                DestinationInput.model_validate(
                    {
                        "name": "Production",
                        "team_id": task.assigned_team_id,
                        "model_connection": writer.id,
                        "metadata_connection": writer.id,
                        "require_s3_versioning": require_versions,
                        "models": {"bucket": destination_bucket, "prefix": "production"},
                        "metadata": {"bucket": destination_bucket, "prefix": "metadata"},
                    }
                ),
            )
        preview = publish_destinations.select_destination(self.session, claims, task.id, dest.id)
        selection = WorkspacePublish(
            identity=identity, attempt=attempt_id, destination_revision=preview.destination_revision
        )
        if not untested:
            self.enterContext(
                patch("app.services.candidate_validation.workspace.choices", return_value=({identity: option}, []))
            )
        self.enterContext(patch.object(workspace, "s3_writer", return_value=client))

        with self.assertRaises(ConflictError):
            workspace.publish_task(
                self.session, claims, task.id, selection.model_copy(update={"identity": digest("stale")})
            )
        result = workspace.publish_task(self.session, claims, task.id, selection)
        retry = workspace.publish_task(self.session, claims, task.id, selection)

        self.assertEqual(result, retry)
        link = urlsplit(result["release_link"])
        self.assertEqual(link.netloc, destination_bucket)
        self.assertEqual(bool(link.query), require_versions)
        options = {"VersionId": parse_qs(link.query)["versionId"][0]} if require_versions else {}
        with client.get_object(Bucket=link.netloc, Key=link.path.lstrip("/"), **options)["Body"] as body:
            release = load_metadata(body.read()).document
        self.assertEqual(release.spec.image, reference.image)
        if untested:
            self.assertEqual(release.spec.validation.model_dump(), {"status": "not_tested"})
            self.assertEqual(result["validation"], "not_tested")
            preparation_settings.update(self.session, self.admin, PreparationLimits(require_model_validation=True))
            with self.assertRaisesRegex(ConflictError, "passing model test"):
                workspace.publish_task(self.session, claims, task.id, selection)
        else:
            self.assertEqual(release.spec.models, manifest.startup.models)
        self.assertTrue(release.spec.repository.uri.startswith(f"s3://{destination_bucket}/production/models/"))
        events = task_records.events(self.session, task.id, 10, 0)
        self.assertEqual([e.changes for e in events if e.action == "published"], [result])
