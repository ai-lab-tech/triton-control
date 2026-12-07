"""Integration of Task 2 preparation with retained Task 1 conversion objects."""

import hashlib
import json
import os
import subprocess
import tempfile
import time
import unittest
from contextlib import ExitStack, nullcontext
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.request import Request, urlopen
from uuid import uuid4

import boto3
from botocore.exceptions import ClientError
from cryptography.fernet import Fernet

from app.core.canonical import inventory_digest
from app.exceptions import BadRequestError, ConflictError, ForbiddenError
from app.repositories import conversion_exports, preparation, teams
from app.schemas.preparation import TaskRevision
from app.schemas.version_preparation import AssembleVersions
from app.services import engineering_queue
from app.services import preparation as task_service
from app.services.builds.contexts_storage import ContextStore
from app.services.candidate_validation.workspace import Evaluation, SharedInputs, resolve
from app.services.candidates.artifacts import CaptureLimits
from app.services.candidates.task_versions import assemble, choices, configuration
from app.services.candidates.version_assembly import SavedModel, VersionAssembly
from app.services.conversion_exports import ConversionExport, verify_objects
from app.services.materialization.s3 import VersionedS3
from app.services.publication.models import promote_models
from app.services.publication.storage import GitStore
from app.services.triton.config import parse_triton_config_pbtxt
from tests.test_candidate_s3 import MemoryS3
from tests.test_candidate_validation import bound_manifest
from tests.test_handoffs import HandoffFixture
from tests.version_preparation_cluster import workspace_pvc
from tests.version_preparation_publication import publish_fixture

CONFIG = """name: "iris"
backend: "python"
max_batch_size: 0
input [{ name: "x" data_type: TYPE_INT32 dims: [1] }]
output [{ name: "y" data_type: TYPE_INT32 dims: [1] }]
instance_group [{ kind: KIND_CPU count: 1 }]
version_policy { all {} }
"""
MODEL = """import triton_python_backend_utils as pb
class TritonPythonModel:
    def execute(self, requests):
        return [pb.InferenceResponse(output_tensors=[
            pb.Tensor("y", pb.get_input_tensor_by_name(req, "x").as_numpy() + OFFSET)
        ]) for req in requests]
"""


class AssemblyStagingTests(unittest.TestCase):
    def test_capture_rejects_redirected_model_and_config_outputs(self):
        for redirected in ("iris/2", "iris/config.pbtxt"):
            with self.subTest(redirected=redirected), tempfile.TemporaryDirectory() as directory:
                # Arrange
                root = Path(directory)
                staging = root / "staging"
                (staging / "iris").mkdir(parents=True)
                outside = root / "outside"
                outside.mkdir()
                (staging / redirected).symlink_to(outside if redirected == "iris/2" else outside / "config.pbtxt")
                source = Mock(spec=SavedModel)
                source.files = {"iris/2/model.py": Mock(size=0, sha256="0" * 64)}
                source.receipt = {}
                source.config.return_value = CONFIG.encode()
                limits = CaptureLimits()
                assembly = VersionAssembly(source, None, "iris", "2", CONFIG.encode(), "26.06", limits)

                # Act
                with self.assertRaises(BadRequestError):
                    assembly.capture(staging, limits)

                # Assert
                self.assertEqual(list(outside.iterdir()), [])


class VersionStorage(MemoryS3):
    def close(self):
        pass

    def head_object(self, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        return super().head_object(Bucket, Key)


class VersionPreparationTests(HandoffFixture, unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, S3_SECRET_ENCRYPTION_KEY=Fernet.generate_key().decode()))
        super().setUp()
        self.storage = VersionStorage()
        self.bucket = "models"
        self.live = self._testMethodName == "test_version_specific_inference_from_the_registered_repository"
        endpoint = os.getenv("CANDIDATE_IMPORT_TEST_S3_ENDPOINT")
        if self.live and endpoint:
            from app.db.entities import S3ProfileEntity

            self.storage = boto3.client(
                "s3",
                endpoint_url=endpoint,
                region_name="us-east-1",
                aws_access_key_id=os.environ["CANDIDATE_IMPORT_TEST_S3_ACCESS_KEY"],
                aws_secret_access_key=os.environ["CANDIDATE_IMPORT_TEST_S3_SECRET_KEY"],
            )
            self.bucket = "versions-" + uuid4().hex
            self.storage.create_bucket(Bucket=self.bucket)
            self.addCleanup(self.cleanup_storage)
            self.storage.put_bucket_versioning(Bucket=self.bucket, VersioningConfiguration={"Status": "Enabled"})
            profile = self.session.get(S3ProfileEntity, 1)
            profile.bucket = self.bucket
            self.session.commit()
        self.enterContext(patch.object(self.storage, "close"))
        self.enterContext(patch("app.services.candidates.profiles.build_s3_client", return_value=self.storage))
        self.enterContext(patch.dict(os.environ, TRITON_INSTALLATION_ID="dev"))
        first = self.submit()
        self.old = self.claim(first.task)
        self.old_export, self.old_selection = self.export(self.old, "1")
        self.first = assemble(self.session, self.engineer, self.old.id, self.old_selection)
        second = self.submit(self.request(previous_handoff_id=str(first.id), revision="2"))
        self.new = self.claim(second.task)
        _, base = self.export(self.new, "2")
        self.selection = base.model_copy(
            update={
                "predecessor": self.first.candidate.origin,
                "predecessor_export": self.old_export,
                "include_previous": True,
            }
        )
        if isinstance(self.storage, VersionStorage):
            self.storage.calls.clear()

    def resolved(self, session, source):
        return super().resolved(session, source).model_copy(update={"bucket": self.bucket})

    def cleanup_storage(self):
        for page in self.storage.get_paginator("list_object_versions").paginate(Bucket=self.bucket):
            objects = [
                {"Key": item["Key"], "VersionId": item["VersionId"]}
                for kind in ("Versions", "DeleteMarkers")
                for item in page.get(kind, [])
            ]
            if objects:
                self.storage.delete_objects(Bucket=self.bucket, Delete={"Objects": objects})
        self.storage.delete_bucket(Bucket=self.bucket)

    def export(self, task, version):
        export = uuid4()
        prefix = f"allowed/task-conversions/{task.id}/{export}"
        objects = []
        with ExitStack() as stack:
            root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            (root / "iris" / version).mkdir(parents=True)
            (root / "iris/config.pbtxt").write_text(CONFIG)
            (root / f"iris/{version}/model.py").write_text(MODEL.replace("OFFSET", version))
            context = os.getenv("VERSION_PREPARATION_KUBE_CONTEXT")
            reader = stack.enter_context(
                workspace_pvc(root, context, os.environ["VERSION_PREPARATION_WORKSPACE_IMAGE"])
                if context and self.live and version == "1"
                else nullcontext(Path.read_bytes)
            )
            for file in sorted(p for p in root.rglob("*") if p.is_file()):
                data = reader(file)
                key = f"{prefix}/{file.relative_to(root)}"
                written = self.storage.put_object(Bucket=self.bucket, Key=key, Body=data)
                objects.append(
                    dict(
                        key=key,
                        version_id=written["VersionId"],
                        size=len(data),
                        sha256=hashlib.sha256(data).hexdigest(),
                    )
                )
            verify_objects(
                ContextStore(self.storage, self.bucket),
                ConversionExport(export_id=export, profile_id=1, directory="iris", objects=objects),
                prefix,
                time.monotonic() + 30,
            )
        row = preparation.get(self.session, task.id)
        row.revision += 1
        preparation.add_event(
            self.session,
            row,
            2,
            conversion_exports.VERIFIED,
            dict(
                export_id=str(export),
                profile_id=1,
                directory="iris",
                bucket=self.bucket,
                endpoint="https://s3.test.invalid",
                prefix=prefix,
                objects=objects,
            ),
        )
        self.session.commit()
        return export, AssembleVersions(
            current_export=export,
            model="iris",
            version=version,
            config=CONFIG,
            include_previous=False,
            triton_release="26.06",
            expected_revision=row.revision,
        )

    def test_replace_without_reading_previous_weights(self):
        # Arrange
        request = self.selection.model_copy(
            update={
                "include_previous": False,
                "config": CONFIG.replace("all {}", "specific { versions: 1 }"),
            }
        )

        # Act
        tuned = configuration(self.session, self.engineer, self.new.id, request)["config"]
        candidate = assemble(self.session, self.engineer, self.new.id, request)

        # Assert
        self.assertEqual(tuned, CONFIG)
        self.assertEqual(candidate.models[0].versions, ("2",))
        self.assertEqual(candidate.candidate.previous_serving_candidate, self.first.candidate.origin)
        self.assertFalse(any(str(self.old_export) in key and key.endswith("model.py") for key, _ in self.storage.calls))

    def test_combined_inventory_chain_validation_and_promotion(self):
        # Arrange
        previous_key = f"allowed/task-conversions/{self.old.id}/{self.old_export}/iris/1/model.py"
        self.storage.put_object(Bucket="models", Key=previous_key, Body=b"later unrelated bytes")

        # Act
        result = assemble(self.session, self.engineer, self.new.id, self.selection)
        inputs, manifest = self.validate_inputs(result)
        uri, promoted = promote_models(
            self.storage, manifest.repository.uri, "production", "serving", inputs.plan, CaptureLimits()
        )

        # Assert
        self.assertEqual(result.models[0].versions, ("1", "2"))
        self.assertEqual(manifest.startup.models[0].versions, ("1", "2"))
        self.assertEqual(result.candidate.output_inventory, manifest.repository.inventory_digest)
        self.assertEqual(result.candidate.previous_serving_candidate, self.first.candidate.origin)
        conversion, assembly, capture = result.candidate.attempts
        self.assertEqual(result.candidate.derived_from_snapshot.inventory, conversion.input_inventory)
        self.assertEqual(conversion.output_inventory, assembly.input_inventory)
        self.assertEqual(assembly.output_inventory, capture.output_inventory)
        self.assertEqual(inventory_digest(promoted.source_inventory), capture.output_inventory)
        self.assertEqual(result.source_receipt["exports"][1]["export_id"], str(self.old_export))
        self.assertEqual(len(choices(self.session, self.engineer, self.new.id)), 1)
        overview = engineering_queue.overview(self.session, self.engineer, self.new.id)
        self.assertEqual(overview.candidates[0].models, {"iris": ["1", "2"]})
        key = uri.removeprefix("s3://production/") + "iris/1/model.py"
        self.assertEqual(
            self.storage.get_object(Bucket="production", Key=key)["Body"].read(), MODEL.replace("OFFSET", "1").encode()
        )

    def validate_inputs(self, result):
        baseline, fixture = bound_manifest()
        profile = SharedInputs(
            evaluator=fixture.evaluator,
            claim=fixture.claim,
            policy=fixture.policy,
            storage={"bucket": self.bucket, "prefix": "allowed/candidate-imports", "secret_name": "readonly"},
        )
        inputs = profile.for_candidate(result)
        evaluation = Evaluation(
            label="iris",
            image=baseline.image,
            dataset=baseline.dataset,
            expected=baseline.expected_outputs,
            criteria=baseline.criteria,
            resources=baseline.startup.resources_per_replica,
            targets=baseline.supported_targets,
        )
        return inputs, resolve(result, inputs, evaluation)

    def test_published_replacements_keep_the_prior_release_for_rollback(self):
        # Arrange
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        metadata = root / "metadata"
        subprocess.run(["git", "init", "-q", str(metadata)], check=True)
        for key, value in (("user.name", "Fixture"), ("user.email", "fixture@example.test")):
            subprocess.run(["git", "-C", str(metadata), "config", key, value], check=True)
        store = GitStore(metadata)
        inputs, manifest = self.validate_inputs(self.first)
        first = publish_fixture(self.session, self.storage, store, root / "first", self.first, inputs, manifest, "r1")
        prior_bytes = (metadata / "release-toy.r1.json").read_bytes()
        previous = ("r1", first)

        for keep, label, expected in ((False, "r2", ["2"]), (True, "r3", ["1", "2"])):
            # Act
            result = assemble(
                self.session, self.engineer, self.new.id, self.selection.model_copy(update={"include_previous": keep})
            )
            inputs, manifest = self.validate_inputs(result)
            target = publish_fixture(
                self.session, self.storage, store, root / label, result, inputs, manifest, label, previous
            )

            # Assert
            release = json.loads((metadata / f"release-toy.{label}.json").read_bytes())
            self.assertEqual(release["spec"]["models"][0]["versions"], expected)
            self.assertEqual(release["spec"]["repository"]["inventoryDigest"], result.candidate.output_inventory)
            self.assertEqual((metadata / "release-toy.r1.json").read_bytes(), prior_bytes)
            previous = (label, target)

    def test_checksum_failure_preserves_previous_candidate_and_allows_explicit_replacement(self):
        # Arrange
        key = f"allowed/task-conversions/{self.old.id}/{self.old_export}/iris/1/model.py"
        versions = self.storage.objects["models", key]
        version, data = versions[0]
        versions[0] = (version, b"!" * len(data))

        # Act
        with self.assertRaises(ConflictError):
            assemble(self.session, self.engineer, self.new.id, self.selection)

        # Assert
        self.assertFalse(engineering_queue.overview(self.session, self.engineer, self.new.id).candidates)
        fresh = assemble(
            self.session, self.engineer, self.new.id, self.selection.model_copy(update={"include_previous": False})
        )
        self.assertEqual(fresh.models[0].versions, ("2",))
        self.assertEqual(
            engineering_queue.overview(self.session, self.engineer, self.old.id).candidates[0].candidate_digest,
            self.first.candidate_digest,
        )

    def test_old_claim_can_change_or_be_released(self):
        # Arrange
        row = preparation.get(self.session, self.old.id)
        row.assignee_user_id = 3
        self.session.commit()
        self.assertEqual(len(choices(self.session, self.engineer, self.new.id)), 1)
        task_service.release_claim(self.session, self.admin, row.id, TaskRevision(expected_revision=row.revision))

        # Act
        result = assemble(self.session, self.engineer, self.new.id, self.selection)

        # Assert
        self.assertEqual(result.models[0].versions, ("1", "2"))

    def test_denied_predecessor_cannot_be_read(self):
        # Arrange
        row = preparation.get(self.session, self.old.id)
        row.assigned_team_id = teams.create(self.session, "Other engineering team", True).id
        self.session.commit()

        # Act
        with self.assertRaises(ForbiddenError):
            configuration(self.session, self.engineer, self.new.id, self.selection)

        # Assert
        self.assertEqual(choices(self.session, self.engineer, self.new.id), [])
        self.assertEqual(self.storage.calls, [])

    def test_combined_versions_use_exact_policy_and_reviewed_tuning(self):
        # Arrange
        config = CONFIG.replace("version_policy { all {} }", "").replace("count: 1", "count: 2")
        request = self.selection.model_copy(update={"config": config})
        task = preparation.get(self.session, self.new.id)
        task.missing_inputs = []
        self.session.commit()

        # Act
        result = assemble(self.session, self.engineer, self.new.id, request)
        inputs, _ = self.validate_inputs(result)
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        VersionedS3(self.storage, inputs.storage.bucket, inputs.storage.prefix).download(
            inputs.plan, root, CaptureLimits()
        )

        stored = parse_triton_config_pbtxt((root / "iris/config.pbtxt").read_bytes(), "26.06")

        # Assert
        self.assertEqual(list(stored.version_policy.specific.versions), [1, 2])
        self.assertEqual(stored.instance_group[0].count, 2)
        self.assertEqual(result.completeness, "evaluation_inputs_declared")
        self.assertEqual(result.missing_evaluation_inputs, ())

    def test_rejects_incompatible_input_contract(self):
        # Arrange
        request = self.selection.model_copy(update={"config": CONFIG.replace('name: "x"', 'name: "z"')})

        # Act
        with self.assertRaises(ConflictError):
            assemble(self.session, self.engineer, self.new.id, request)

        # Assert
        self.assertFalse(engineering_queue.overview(self.session, self.engineer, self.new.id).candidates)

    @unittest.skipUnless(os.getenv("VERSION_PREPARATION_TRITON_IMAGE"), "requires a local CPU Triton image")
    def test_version_specific_inference_from_the_registered_repository(self):
        # Arrange
        result = assemble(self.session, self.engineer, self.new.id, self.selection)
        inputs, manifest = self.validate_inputs(result)
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        VersionedS3(self.storage, inputs.storage.bucket, inputs.storage.prefix).download(
            inputs.plan, root, CaptureLimits()
        )
        image = os.environ["VERSION_PREPARATION_TRITON_IMAGE"]
        container = subprocess.check_output(
            [
                "docker",
                "run",
                "-d",
                "--rm",
                "-p",
                "127.0.0.1::8000",
                "-v",
                f"{root}:/models:ro",
                image,
                "tritonserver",
                "--model-repository=/models",
            ],
            text=True,
        ).strip()
        self.addCleanup(subprocess.run, ["docker", "stop", "-t", "1", container], capture_output=True)
        host = subprocess.check_output(["docker", "port", container, "8000/tcp"], text=True).strip()
        url = f"http://{host}/v2"
        for _ in range(90):
            try:
                with urlopen(url + "/health/ready", timeout=1) as response:
                    if response.status == 200:
                        break
            except OSError:
                time.sleep(1)
        # Act
        outputs = []
        for version in manifest.startup.models[0].versions:
            body = json.dumps({"inputs": [{"name": "x", "shape": [1], "datatype": "INT32", "data": [10]}]}).encode()
            with urlopen(
                Request(
                    f"{url}/models/iris/versions/{version}/infer",
                    data=body,
                    headers={"Content-Type": "application/json"},
                ),
                timeout=10,
            ) as response:
                outputs.append(json.load(response)["outputs"][0]["data"])
        # Assert
        self.assertEqual(outputs, [[11], [12]])
