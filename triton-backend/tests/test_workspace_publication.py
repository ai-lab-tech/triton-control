"""A task publication consumes a retained validation result and returns a pinned release."""

import base64
import hashlib
import json
import os
import subprocess
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import boto3
import httpx
from botocore.config import Config
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.publish_destinations_api import router
from app.core.canonical import digest
from app.core.crypto import encrypt_secret
from app.core.security import get_claims
from app.db.database import get_session
from app.db.entities import OperationEntity, S3ProfileEntity
from app.exceptions import ConflictError
from app.repositories import operations
from app.repositories import preparation as task_records
from app.schemas.materialization import MaterializationPlan, StorageBinding
from app.schemas.preparation import TaskCreate, TaskRevision
from app.schemas.publish_destinations import DestinationInput, NewConnection, WorkspacePublish
from app.schemas.serving_metadata import ServingRelease
from app.schemas.validation import ValidationReport
from app.services import preparation, publish_destinations
from app.services.candidate_validation.attestation import attest
from app.services.candidate_validation.workspace import Evaluation, Option, SharedInputs, resolve
from app.services.candidates.artifacts import CaptureLimits, S3ArtifactStore
from app.services.materialization.kubernetes import manifests
from app.services.materialization.s3 import VersionedS3
from app.services.publication import untested, workspace
from app.services.publication.storage import run_git
from app.services.serving_metadata import load_metadata
from app.services.validation import artifact_subjects, document_digest
from tests import test_local_bindings
from tests.materialization_fixtures import policy
from tests.test_candidate_import import CandidateFixture, request
from tests.test_candidate_validation import bound_manifest, fixture

ENDPOINT = os.getenv("CANDIDATE_IMPORT_TEST_S3_ENDPOINT")


def metadata_only_client(client):
    guarded = Mock(wraps=client)
    def metadata(method):
        def invoke(**kwargs):
            if not kwargs["Key"].startswith("metadata/"):
                raise AssertionError(f"Backend attempted {method} on a model file")
            return getattr(client, method)(**kwargs)
        return invoke
    guarded.get_object.side_effect = metadata("get_object")
    guarded.put_object.side_effect = metadata("put_object")
    guarded.copy_object.side_effect = AssertionError("Unexpected server-side model copy")
    return guarded


@unittest.skipUnless(ENDPOINT, "requires disposable versioned S3")
class WorkspacePublication(CandidateFixture, unittest.TestCase):
    def workspace_api(self, claims):
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_session] = lambda: self.session
        app.dependency_overrides[get_claims] = lambda: claims
        return self.enterContext(TestClient(app))

    def test_workspace_folder_uses_only_destination_bucket(self):
        for versioned in (False, True):
            with self.subTest(versioned=versioned):
                self.publish_folder_to_s3(versioned)

    @unittest.skipUnless(os.getenv("DIRECT_S3_TEST_TRITON") and os.getenv("DIRECT_S3_TEST_ENDPOINT")
                         and os.getenv("DIRECT_S3_TEST_KUBECONFIG"), "requires a Triton qualification cluster")
    def test_triton_serves_published_model_directly_from_s3(self):
        from tests.test_perf_validation_kubernetes import PerfValidationTests

        for path in self.source.rglob("*"):
            if path.is_file():
                path.unlink()
        for path, content in PerfValidationTests.files.items():
            dest = self.source / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
        release, plan, bucket = self.publish_folder_to_s3(True, image=os.environ["DIRECT_S3_TEST_TRITON"])
        uri = urlsplit(release.spec.repository.uri)
        binding = StorageBinding(bucket=bucket, prefix=uri.path.strip("/"), endpoint=os.environ["DIRECT_S3_TEST_ENDPOINT"],
                                 secret_name="reader", allow_http=True)
        namespace = "direct-s3-" + uuid4().hex[:12]
        pod, = manifests(release, plan, None, binding, name="triton", namespace=namespace, limits=CaptureLimits())
        self.assertEqual(len(pod["spec"]["containers"]), 1)
        self.assertFalse(pod["spec"].get("initContainers"))
        kube = ["kubectl", "--kubeconfig", os.environ["DIRECT_S3_TEST_KUBECONFIG"]]
        subprocess.run([*kube, "create", "namespace", namespace], check=True)
        self.addCleanup(subprocess.run, [*kube, "delete", "namespace", namespace, "--wait=false"], check=True)
        kube += ["-n", namespace]
        subprocess.run([*kube, "create", "-f", "-"], input=json.dumps({
            "apiVersion": "v1", "kind": "Secret", "metadata": {"name": "reader"},
            "stringData": {"AWS_ACCESS_KEY_ID": "candidate_test", "AWS_SECRET_ACCESS_KEY": "candidate_test_password"}
        }).encode(), check=True)
        subprocess.run([*kube, "create", "-f", "-"], input=json.dumps(pod).encode(), check=True)
        ready = subprocess.run([*kube, "wait", "pod/triton", "--for=condition=Ready", "--timeout=150s"])
        if ready.returncode:
            subprocess.run([*kube, "logs", "triton"])
            self.fail("Published Triton pod did not become ready")
        inference = {"inputs": [{"name": "X", "datatype": "INT32", "shape": [1], "data": [3]}]}
        result = subprocess.check_output([*kube, "exec", "triton", "--", "curl", "-fsS",
                                          "localhost:8000/v2/models/check/versions/1/infer",
                                          "-H", "Content-Type: application/json", "-d", json.dumps(inference)])
        self.assertEqual(json.loads(result)["outputs"][0]["data"], [6])

    def publish_folder_to_s3(self, versioned, image=None):
        from app.schemas.preparation_settings import PreparationLimits
        from app.schemas.publish_destinations import FolderPublish
        from app.services import preparation_settings
        from app.services.publication import folder

        self.enterContext(patch.dict(os.environ, S3_SECRET_ENCRYPTION_KEY="workspace-test"))
        client = boto3.client("s3", endpoint_url=ENDPOINT, region_name="us-east-1", aws_access_key_id="candidate_test",
                              aws_secret_access_key="candidate_test_password", config=Config(signature_version="s3v4"))
        self.addCleanup(client.close)
        task = preparation.create_task(self.session, self.admin, TaskCreate(title="Publish folder"))
        task = preparation.claim(self.session, self.engineer, task.id, TaskRevision(expected_revision=1))
        claims = {**self.engineer, "build_task_id": str(task.id)}
        http = self.workspace_api(claims)
        base = f"/api/publish-destinations/tasks/{task.id}"
        reference, _ = bound_manifest()
        image = image or reference.image
        resources = reference.startup.resources_per_replica.model_dump(by_alias=True)
        resources.update(requests={"cpu": "100m", "memory": "512Mi"}, limits={"cpu": "2", "memory": "2Gi"}, gpuCount=0)
        writer = publish_destinations.add_connection(self.session, self.admin, NewConnection.model_validate({
            "name": "output-" + uuid4().hex, "kind": "s3", "endpoint": "https://s3.test",
            "credentials": {"access_key": "candidate_test", "secret": "candidate_test_password"},
        }))
        self.enterContext(patch.object(folder, "task_images", return_value=[image]))
        self.enterContext(patch.object(folder.task_workspaces, "get", return_value=SimpleNamespace(
            workspace_id=1, recovery_reason=None, configuration={"image": "runtime:26.06"})))
        self.enterContext(patch.object(workspace, "s3_writer", return_value=metadata_only_client(client)))
        self.enterContext(patch.object(publish_destinations.connections, "check_s3"))
        bucket = "publish-" + uuid4().hex
        client.create_bucket(Bucket=bucket)
        if versioned:
            client.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
        dest = publish_destinations.save(self.session, self.admin, DestinationInput.model_validate({
            "name": bucket, "team_id": task.assigned_team_id, "model_connection": writer.id,
            "metadata_connection": writer.id, "require_s3_versioning": versioned,
            "models": {"bucket": bucket, "prefix": "prod"},
            "metadata": {"bucket": bucket, "prefix": "metadata"},
        }))
        preview = publish_destinations.select_destination(self.session, claims, task.id, dest.id)
        contents = {p.relative_to(self.source).as_posix(): p.read_bytes() for p in self.source.rglob("*") if p.is_file()}
        request = FolderPublish.model_validate({
            "image": image, "serving_resources": resources, "destination_revision": preview.destination_revision,
            "files": [{"path": p, "size": len(v), "digest": "sha256:" + hashlib.sha256(v).hexdigest()}
                      for p, v in contents.items()],
        })
        preparation_settings.update(self.session, self.admin, PreparationLimits(require_model_validation=True))
        payload = request.model_dump(mode="json", by_alias=True)
        blocked = http.post(base + "/folder-uploads", json=payload)
        self.assertEqual(blocked.status_code, 409, blocked.text)
        self.assertIn("passing model test", blocked.text)
        preparation_settings.update(self.session, self.admin, PreparationLimits(require_model_validation=False))
        response = http.post(base + "/folder-uploads", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        uploads = response.json()["uploads"]
        self.assertEqual(len(uploads), len(contents))
        for upload in uploads:
            data = contents[upload["path"]]
            put = httpx.put(upload["url"], content=data, headers={
                "If-None-Match": "*", "x-amz-checksum-sha256": base64.b64encode(hashlib.sha256(data).digest()).decode(),
            })
            self.assertEqual(put.status_code, 200, put.text)
        self.assertEqual(folder.publish_folder(self.session, claims, task.id, request, prepare=True)["uploads"], [])
        response = http.post(base + "/publish-folder", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["validation"], "not_tested")
        self.assertEqual(folder.publish_folder(self.session, claims, task.id, request, prepare=False), result)
        key = urlsplit(result["release_link"]).path.lstrip("/")
        with client.get_object(Bucket=bucket, Key=key)["Body"] as stream:
            release = json.load(stream)
        spec = release["spec"]
        self.assertNotIn("lineage", spec)
        self.assertNotIn("preparedInventoryDigest", spec["repository"])
        lineage_ref = spec["lineageManifest"]
        with client.get_object(Bucket=bucket, Key="metadata/" + lineage_ref["uri"])["Body"] as stream:
            lineage_bytes = stream.read()
        self.assertEqual("sha256:" + hashlib.sha256(lineage_bytes).hexdigest(), lineage_ref["digest"])
        self.assertEqual(json.loads(lineage_bytes)["runtime_image"], spec["image"])
        model_uri = urlsplit(spec["repository"]["uri"])
        self.assertEqual(model_uri.netloc, bucket)
        self.assertTrue(model_uri.path.startswith("/prod/models/"))
        keys = [obj["Key"] for obj in client.list_objects_v2(Bucket=bucket)["Contents"]]
        self.assertTrue(all(k.startswith(("prod/models/", "metadata/")) for k in keys))
        for file, data in contents.items():
            with client.get_object(Bucket=bucket, Key=model_uri.path.strip("/") + "/" + file)["Body"] as stream:
                self.assertEqual(stream.read(), data)

        receipt_key = next(k for k in keys if k.startswith("metadata/receipt-"))
        with client.get_object(Bucket=bucket, Key=receipt_key)["Body"] as body:
            plan_key = json.load(body)["published_plan"]
        with client.get_object(Bucket=bucket, Key="metadata/" + plan_key)["Body"] as body:
            plan = MaterializationPlan.model_validate_json(body.read())
        self.assertEqual(release["spec"]["resourcesPerReplica"], resources)
        # Replaying even a completed publish must detect replaced production bytes.
        if image != os.getenv("DIRECT_S3_TEST_TRITON"):
            key = next(iter(contents))
            client.put_object(Bucket=bucket, Key=model_uri.path.strip("/") + "/" + key, Body=b"changed",
                              ChecksumAlgorithm="SHA256")
            conflict = http.post(base + "/folder-uploads", json=payload)
            self.assertEqual(conflict.status_code, 409, conflict.text)
            self.assertIn(key, conflict.json()["detail"])
        return ServingRelease.model_validate(release), plan, bucket

    def test_late_handoff_data_is_bound_to_the_selected_workspace_folder(self):
        from app.schemas.handoffs import EvaluationUpdate, HandoffRequest
        from app.services import conversion_exports, handoffs
        from app.services.candidate_validation.workspace import BUILD_IMAGE, available
        from app.services.candidates.workspace_capture import capture

        self.enterContext(patch.dict(os.environ, S3_SECRET_ENCRYPTION_KEY="workspace-test"))
        client = boto3.client(
            "s3",
            endpoint_url=ENDPOINT,
            region_name="us-east-1",
            aws_access_key_id="candidate_test",
            aws_secret_access_key="candidate_test_password", config=Config(signature_version="s3v4"),
        )
        self.addCleanup(client.close)
        bucket = "workspace-" + uuid4().hex
        client.create_bucket(Bucket=bucket)
        client.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
        profile = S3ProfileEntity(
            name="workspace",
            owner_user_id=1,
            endpoint=ENDPOINT,
            bucket=bucket,
            force_path_style=True,
            access_key="candidate_test",
            secret_key_enc=encrypt_secret("candidate_test_password"),
        )
        self.session.add(profile)
        self.session.commit()
        for key in ("model", "tests", "answers"):
            client.put_object(Bucket=bucket, Key=key, Body=key.encode())
        receipt = handoffs.submit(
            self.session,
            self.other,
            HandoffRequest.model_validate(
                {
                    "origin": {"installation_id": "dev", "record_id": "iris"},
                    "revision": "1",
                    "title": "Iris",
                    "source": {"profile_id": profile.id, "path": "model"},
                }
            ),
        )
        reference, defaults = bound_manifest()
        metric = next(c.metric for c in reference.criteria if c.category == "correctness")

        def update():
            task = preparation.get_task(self.session, self.other, receipt.task.id)
            return handoffs.update_evaluation(
                self.session,
                self.other,
                receipt.id,
                EvaluationUpdate.model_validate(
                    {
                        "expected_revision": task.revision,
                        "dataset": {"profile_id": profile.id, "path": "tests"},
                        "baseline": {"profile_id": profile.id, "path": "answers"},
                        "acceptance_criteria": metric + " >= 0.9",
                    }
                ),
            )

        updated = update()
        task = preparation.claim(
            self.session, self.engineer, receipt.task.id, TaskRevision(expected_revision=updated.task.revision)
        )
        prefix = "task-conversions/" + str(task.id) + "/" + uuid4().hex
        objects = []
        for path in self.source.rglob("*"):
            if path.is_file():
                data = path.read_bytes()
                key = prefix + "/repo/" + path.relative_to(self.source).as_posix()
                version = client.put_object(Bucket=bucket, Key=key, Body=data, ChecksumAlgorithm="SHA256")["VersionId"]
                objects.append(
                    {"key": key, "version_id": version, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                )
        saved = {
            "workspace": "ws",
            "namespace": "dev",
            "directory": "restored/repo",
            "profile_id": profile.id,
            "prefix": prefix,
            "endpoint": ENDPOINT,
            "bucket": bucket,
            "objects": objects,
        }
        self.enterContext(
            patch.object(
                conversion_exports,
                "_workspace_task",
                return_value=(SimpleNamespace(owner_user_id=2, image="registry/custom@sha256:" + "f" * 64), task.id),
            )
        )
        self.enterContext(patch.object(conversion_exports, "saved_receipt", return_value=saved))
        store = defaults.storage.model_copy(
            update={"bucket": bucket, "prefix": "", "endpoint": ENDPOINT, "allow_http": True}
        )
        shared = SharedInputs(evaluator=defaults.evaluator, claim=defaults.claim, policy=defaults.policy, storage=store)
        evaluation = Evaluation(
            label="iris",
            image=reference.image,
            dataset=reference.dataset,
            expected=reference.expected_outputs,
            criteria=reference.criteria,
            resources=reference.startup.resources_per_replica,
            targets=reference.supported_targets,
        )
        binding = SimpleNamespace(
            immutable=True,
            metadata=SimpleNamespace(name="validation-defaults"),
            data={
                "inputs.json": shared.model_dump_json(by_alias=True),
                "evaluations.json": "[" + evaluation.model_dump_json(by_alias=True) + "]",
            },
        )
        export_id = uuid4()
        self.assertEqual(untested.choices(self.session, task.id), ({}, "select_model"))
        def model_versions():
            return {(v["Key"], v["VersionId"]) for v in client.list_object_versions(Bucket=bucket)["Versions"]
                    if v["Key"] not in {"model", "tests", "answers"} and "/evaluation/" not in v["Key"]}

        weight = next(obj for obj in objects if "/1/" in obj["key"])
        client.put_object(Bucket=bucket, Key=weight["key"], Body=b"a newer version outside the verified export")
        original_versions = model_versions()
        first = capture(self.session, "dev", "ws", "token", export_id, "26.06")
        self.assertEqual(untested.choices(self.session, task.id), ({}, "build_image"))
        self.assertEqual(first, capture(self.session, "dev", "ws", "token", export_id, "26.06"))
        options, missing = available(self.session, task.id, binding)
        self.assertFalse(missing)
        selected = next(iter(options.values()))
        self.assertEqual(selected.candidate, first["candidate_digest"])
        self.assertEqual(selected.manifest.dataset.digest, updated.dataset.file.digest)
        self.assertEqual(
            client.get_object(Bucket=bucket, Key=selected.inputs.evaluation_keys["expected"])["Body"].read(), b"answers"
        )
        client.put_object(Bucket=bucket, Key="answers", Body=b"changed answers")
        update()
        self.assertFalse(available(self.session, task.id, binding)[0])
        second = capture(self.session, "dev", "ws", "token", export_id, "26.06")
        self.assertNotEqual(first, second)
        refreshed = next(iter(available(self.session, task.id, binding)[0].values()))
        self.assertEqual(model_versions(), original_versions)
        self.assertTrue(refreshed.inputs.selected_objects)
        self.assertEqual(selected.inputs.storage.prefix, prefix + "/repo")
        self.assertEqual(selected.inputs.plan.objects, refreshed.inputs.plan.objects)
        for obj in refreshed.inputs.plan.objects:
            self.assertIn((prefix + "/repo/" + obj.path, obj.version_id), original_versions)
        with TemporaryDirectory() as directory:
            VersionedS3(client, bucket, refreshed.inputs.storage.prefix,
                        selected_objects=refreshed.inputs.selected_objects).download(
                refreshed.inputs.plan, Path(directory), CaptureLimits())
            weight_path = weight["key"].removeprefix(prefix + "/repo/")
            self.assertEqual((Path(directory) / weight_path).read_bytes(), (self.source / weight_path).read_bytes())
        self.assertTrue(set(options).isdisjoint(available(self.session, task.id, binding)[0]))
        binding.data["evaluations.json"] = "[" + evaluation.model_copy(update={"image": None}).model_dump_json(by_alias=True) + "]"
        with patch("app.repositories.builds.validation_images", return_value=[]):
            options, missing = available(self.session, task.id, binding)
        self.assertFalse(options)
        self.assertEqual(missing, [BUILD_IMAGE])

    def test_publishes_tested_bytes_and_reopens_same_receipt(self):
        self.check_publication(require_versions=True)

    def test_publishes_to_unversioned_destination_and_reopens_same_receipt(self):
        self.check_publication(require_versions=False)

    def test_admin_can_allow_publication_without_any_test_environment_or_report(self):
        self.check_publication(require_versions=False, untested=True)

    def test_workspace_git_publish_returns_the_pushed_commit_and_release_file(self):
        self.check_publication(require_versions=True, git=True)

    def test_validated_workspace_direct_upload_smoke(self):
        part_size = 5 * 1024**2
        (self.source / "iris/1/model.onnx").write_bytes(b"a" * part_size + b"last part")
        self.check_publication(require_versions=True, check_versions=True)

    def check_publication(self, *, require_versions, untested=False, git=False, check_versions=False):
        client = boto3.client(
            "s3",
            endpoint_url=ENDPOINT,
            region_name="us-east-1",
            aws_access_key_id="candidate_test",
            aws_secret_access_key="candidate_test_password", config=Config(signature_version="s3v4"),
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
            helper = "registry.example.invalid/synthetic/materializer@" + digest("qualified")
            defaults = defaults.model_copy(update={"policy": policy(helper)})
            from app.schemas.preparation_settings import PreparationLimits
            from app.services import preparation_settings
            from app.services.candidate_validation.execution import ValidationAdapter
            from app.services.candidate_validation.workspace import overview
            from app.services.operations import service

            self.enterContext(patch.dict(service.adapters, {operations.VALIDATION_KIND: ValidationAdapter()}))
            self.enterContext(patch.dict(os.environ, S3_SECRET_ENCRYPTION_KEY="workspace-test"))
            self.enterContext(patch("app.repositories.builds.validation_images", return_value=[reference.image]))
            self.enterContext(
                patch(
                    "app.services.candidate_validation.workspace.validation_namespace",
                    side_effect=AssertionError("Publication must not need a validation namespace"),
                )
            )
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
        metadata_id = writer.id
        if git:
            endpoint = "https://git.example.test/team/releases"
            remote = self.root / "remote.git"
            seed = self.root / "seed"
            run_git("init", "--bare", "-b", "main", str(remote))
            run_git("init", "-b", "main", str(seed))
            run_git(
                "-c",
                "user.name=CI",
                "-c",
                "user.email=ci@localhost",
                "commit",
                "--allow-empty",
                "--no-gpg-sign",
                "-m",
                "Init",
                cwd=seed,
            )
            run_git("push", str(remote), "HEAD:main", cwd=seed)
            metadata_id = publish_destinations.add_connection(
                self.session,
                self.admin,
                NewConnection.model_validate(
                    {"name": "GitLab", "kind": "gitlab", "endpoint": endpoint, "credentials": {"secret": "test-token"}}
                ),
            ).id
            self.enterContext(patch.object(publish_destinations.connections, "check_git", return_value="main"))
            config_file = self.root / "gitconfig"
            run_git("config", "--file", str(config_file), f"url.{remote.as_uri()}.insteadOf", endpoint + ".git")
            run_git("config", "--file", str(config_file), "commit.gpgsign", "true")
            self.enterContext(patch.dict(os.environ, GIT_CONFIG_GLOBAL=str(config_file)))

            def local_transport(*args, environment=None, **kwargs):
                if environment:
                    self.assertEqual(environment["GIT_CONFIG_KEY_0"], f"http.{endpoint}.git.extraHeader")
                    environment = {**environment, "GIT_ALLOW_PROTOCOL": "file"}
                return run_git(*args, environment=environment, **kwargs)

            self.enterContext(patch.object(workspace, "run_git", local_transport))
        with patch.object(publish_destinations.connections, "check_s3"):
            dest = publish_destinations.save(
                self.session,
                self.admin,
                DestinationInput.model_validate(
                    {
                        "name": "Production",
                        "team_id": task.assigned_team_id,
                        "model_connection": writer.id,
                        "metadata_connection": metadata_id,
                        "require_s3_versioning": require_versions,
                        "serving_resources": reference.startup.resources_per_replica.model_dump(by_alias=True),
                        "model_storage_binding": "prod-reader",
                        "registry_binding": "prod-images",
                        "models": {"bucket": destination_bucket, "prefix": "production"},
                        "metadata": None if git else {"bucket": destination_bucket, "prefix": "metadata"},
                        "branch": "main" if git else None,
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
        self.enterContext(patch.object(workspace, "s3_writer", return_value=metadata_only_client(client)))

        with self.assertRaises(ConflictError):
            workspace.publish_task(
                self.session, claims, task.id, selection.model_copy(update={"identity": digest("stale")})
            )
        http = self.workspace_api(claims)
        url = f"/api/publish-destinations/tasks/{task.id}/publish"
        payload = selection.model_dump(mode="json")
        response = http.post(url, json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        for upload in response.json()["uploads"]:
            data = (self.source / upload["path"]).read_bytes()
            put = httpx.put(upload["url"], content=data, headers={
                "If-None-Match": "*", "x-amz-checksum-sha256": base64.b64encode(hashlib.sha256(data).digest()).decode(),
            })
            self.assertEqual(put.status_code, 200, put.text)
        response = http.post(url, json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        expected_events = [result]
        response = http.post(url, json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        retry = response.json()

        self.assertEqual(result, retry)
        link = urlsplit(result["release_link"])
        if git:
            commit = run_git("--git-dir", str(remote), "rev-parse", "main").decode().strip()
            filename = result["version"]
            self.assertEqual(result["release_link"], f"{endpoint}/-/blob/{commit}/{filename}")
            release_bytes = run_git("--git-dir", str(remote), "show", f"{commit}:{filename}")
            self.assertEqual(load_metadata(release_bytes).document.spec.image, reference.image)
            return
        self.assertEqual(link.netloc, destination_bucket)
        self.assertEqual(bool(link.query), require_versions)
        options = {"VersionId": parse_qs(link.query)["versionId"][0]} if require_versions else {}
        with client.get_object(Bucket=link.netloc, Key=link.path.lstrip("/"), **options)["Body"] as body:
            release = load_metadata(body.read()).document
        self.assertEqual(release.spec.image, reference.image)
        if untested:
            self.assertEqual(release.spec.validation.model_dump(), {"status": "not_tested"})
            self.assertEqual(result["validation"], "not_tested")

            def metadata(key):
                with client.get_object(Bucket=link.netloc, Key="metadata/" + key)["Body"] as stream:
                    return json.loads(stream.read())

            target = metadata(f"target-task-{task.id.hex}.json")
            self.assertEqual(
                target["spec"]["credentials"], {"modelStorage": "prod-reader", "imageRegistry": "prod-images"}
            )
            receipt = metadata("receipt-" + digest(target)[7:] + ".json")
            promoted = MaterializationPlan.model_validate(metadata(receipt["published_plan"]))
            location = urlsplit(release.spec.repository.uri)
            binding = defaults.storage.model_copy(
                update={"bucket": location.netloc, "prefix": location.path.strip("/")}
            )
            self.check_production_binding(release, target, destination_bucket)
            documents = manifests(
                release, promoted, defaults.policy, binding, name="iris", namespace="serving", limits=CaptureLimits()
            )
            self.assertEqual(len(documents), 1)
            pod = documents[0]["spec"]
            self.assertFalse(pod.get("initContainers"))
            self.assertEqual([server["image"] for server in pod["containers"]], [reference.image])
            self.assertEqual(pod["containers"][0]["args"][0], "--model-repository=" + release.spec.repository.uri.rstrip("/"))
            self.assertEqual(release.spec.resources_per_replica, reference.startup.resources_per_replica)
            replacement_image = reference.image.split("@")[0] + "@" + digest("new-serving-image")
            with patch("app.repositories.builds.validation_images", return_value=[replacement_image]):
                next_id = overview(self.session, claims, task.id)["untestedChoices"][0]["identity"]
                replacement = workspace.publish_task(
                    self.session, claims, task.id, selection.model_copy(update={"identity": next_id})
                )
                expected_events.insert(0, replacement)
                next_spec = metadata(replacement["version"])["spec"]
                lineage = metadata(next_spec["lineageManifest"]["uri"])
                self.assertEqual(lineage["replaces_release"], metadata(release.spec.lineage_manifest.uri)["origin"])
            preparation_settings.update(self.session, self.admin, PreparationLimits(require_model_validation=True))
            with self.assertRaisesRegex(ConflictError, "passing model test"):
                workspace.publish_task(self.session, claims, task.id, selection)
        else:
            self.assertEqual(release.spec.models, manifest.startup.models)
        self.assertTrue(release.spec.repository.uri.startswith(f"s3://{destination_bucket}/production/models/"))
        if check_versions:
            prefix = urlsplit(release.spec.repository.uri).path.strip("/") + "/"
            weight_key = prefix + "iris/1/model.onnx"
            versions = client.list_object_versions(Bucket=destination_bucket, Prefix=weight_key)["Versions"]
            self.assertEqual(len(versions), 1)
            with client.get_object(Bucket=destination_bucket, Key=weight_key)["Body"] as body:
                self.assertEqual(body.read(), (self.source / "iris/1/model.onnx").read_bytes())
        events = task_records.events(self.session, task.id, 10, 0)
        self.assertEqual([e.changes for e in events if e.action == "published"], expected_events)

    def check_production_binding(self, release, target, bucket):
        # The receiving installation owns its database, profiles, and target policy.
        production = test_local_bindings.LocalBindingTests()
        self.addCleanup(production.doCleanups)
        production.setUp()
        name = target["metadata"]["name"]
        source = production.request_data["source"]
        source["spec"]["allowedTargets"] = [name]
        model = production.profiles[1]
        model.bucket, model.prefix = bucket, "production"
        production.session.add(model)
        production.session.commit()
        raw = production.raw_policy
        raw["model_storage"] = {"prod-reader": production.binding(model)}
        raw["registry_pull"] = {"prod-images": raw["registry_pull"]["serving-registry"]}
        grant = raw["targets"].pop("toy-production")
        grant.update(model_storage=["prod-reader"], registry_pull=["prod-images"])
        raw["targets"][name] = grant
        with patch.dict(os.environ, TRITON_CONTROL_MODE="production"):
            raw["build_push"] = {}
            raw["build_user_ids"] = []
            production.configure()
            outcome = production.admit({"release": release, "source": source, "target": target, "hardware": "cpu"})
            self.assertEqual(outcome.release_digest, target["spec"]["release"]["digest"])
