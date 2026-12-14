"""Build isolated task, evidence and storage fixtures for publication tests."""

import base64
import hashlib
import json
import os
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import urlsplit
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
from app.repositories import operations
from app.schemas.materialization import MaterializationPlan
from app.schemas.preparation import TaskCreate, TaskRevision
from app.schemas.publish_destinations import DestinationInput, NewConnection, WorkspacePublish
from app.schemas.validation import ValidationReport
from app.services import preparation, publish_destinations
from app.services.candidate_validation.attestation import attest
from app.services.candidate_validation.workspace import Evaluation, Option, SharedInputs, resolve
from app.services.candidates.artifacts import S3ArtifactStore
from app.services.publication import workspace
from app.services.publication.storage import run_git
from app.services.validation import artifact_subjects, document_digest
from tests.materialization_fixtures import policy
from tests.test_candidate_import import request
from tests.test_candidate_validation import bound_manifest, fixture

ENDPOINT = os.getenv("CANDIDATE_IMPORT_TEST_S3_ENDPOINT")


def metadata_only_client(client):
    return Mock(wraps=client)


class PublicationFixtures:
    def workspace_api(self, claims):
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_session] = lambda: self.session
        app.dependency_overrides[get_claims] = lambda: claims
        return self.enterContext(TestClient(app))

    def arrange_folder(self, versioned, image=None, require_validation=False):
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
        backend = metadata_only_client(client)
        self.enterContext(patch.object(workspace, "s3_writer", return_value=backend))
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
        contents = {p.relative_to(self.source).as_posix(): p.read_bytes() for p in self.source.rglob("*")
                    if p.is_file()}
        request = FolderPublish.model_validate({
            "image": image, "serving_resources": resources, "destination_revision": preview.destination_revision,
            "files": [{"path": p, "size": len(v), "digest": "sha256:" + hashlib.sha256(v).hexdigest()}
                      for p, v in contents.items()],
        })
        limits = PreparationLimits(require_model_validation=require_validation)
        preparation_settings.update(self.session, self.admin, limits)
        payload = request.model_dump(mode="json", by_alias=True)
        return SimpleNamespace(client=client, http=http, base=base, payload=payload,
                               bucket=bucket, contents=contents, resources=resources, backend=backend)

    def upload_selected_files(self, state):
        response = state.http.post(state.base + "/folder-uploads", json=state.payload)
        response.raise_for_status()
        uploads = response.json()["uploads"]
        for upload in uploads:
            data = state.contents[upload["path"]]
            response = httpx.put(upload["url"], content=data, headers={
                "If-None-Match": "*", "x-amz-checksum-sha256": base64.b64encode(hashlib.sha256(data).digest()).decode(),
            })
            response.raise_for_status()
        return uploads

    def finalize_folder(self, state):
        response = state.http.post(state.base + "/publish-folder", json=state.payload)
        response.raise_for_status()
        return response.json()

    def folder_bytes(self, state, key):
        with state.client.get_object(Bucket=state.bucket, Key=key)["Body"] as stream:
            return stream.read()

    def folder_release(self, state, result):
        return json.loads(self.folder_bytes(state, urlsplit(result["release_link"]).path.lstrip("/")))

    def published_folder_plan(self, state):
        objects = state.client.list_objects_v2(Bucket=state.bucket, Prefix="metadata/receipt-")["Contents"]
        receipt = json.loads(self.folder_bytes(state, objects[0]["Key"]))
        plan = self.folder_bytes(state, "metadata/" + receipt["published_plan"])
        return MaterializationPlan.model_validate_json(plan)

    def arrange_handoff_folder(self, *, defer_evaluation=False):
        from app.schemas.handoffs import EvaluationUpdate, HandoffRequest
        from app.services import conversion_exports, handoffs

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

        task = preparation.claim(
            self.session, self.engineer, receipt.task.id, TaskRevision(expected_revision=receipt.task.revision)
        )
        updated = None if defer_evaluation else update()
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
        def model_versions():
            return {(v["Key"], v["VersionId"]) for v in client.list_object_versions(Bucket=bucket)["Versions"]
                    if v["Key"] not in {"model", "tests", "answers"} and "/evaluation/" not in v["Key"]}

        return SimpleNamespace(export_id=export_id, client=client, bucket=bucket, task=task, binding=binding,
                               updated=updated, update=update, model_versions=model_versions, evaluation=evaluation,
                               prefix=prefix, weight=next(obj["key"] for obj in objects if "/1/" in obj["key"]))

    def capture_handoff(self, state):
        from app.services.candidates.workspace_capture import capture

        return capture(self.session, "dev", "ws", "token", state.export_id, "26.06")

    def options_for(self, state):
        from app.services.candidate_validation.workspace import available

        return available(self.session, state.task.id, state.binding)

    def arrange_untested(self, reference, defaults, claims, task):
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
        identity = state["untestedChoices"][0]["identity"]
        return identity, defaults

    def arrange_evidence(self, reference, defaults, imported, bucket, task):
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
        return identity, option, attempt.id

    def arrange_git(self, headers):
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
                headers.append(environment["GIT_CONFIG_KEY_0"])
                environment = {**environment, "GIT_ALLOW_PROTOCOL": "file"}
            return run_git(*args, environment=environment, **kwargs)

        self.enterContext(patch.object(workspace, "run_git", local_transport))

        return metadata_id

    def arrange_publication(self, *, require_versions=True, untested=False, git=False, transfer=False):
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
            identity, defaults = self.arrange_untested(reference, defaults, claims, task)
            attempt_id = None
            manifest = None
        else:
            identity, option, attempt_id = self.arrange_evidence(reference, defaults, imported, bucket, task)
            manifest = option.manifest
            self.enterContext(patch("app.services.candidate_validation.workspace.choices",
                                    return_value=({identity: option}, [])))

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
        headers: list[str] = []
        if git:
            metadata_id = self.arrange_git(headers)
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
        backend = client if transfer else metadata_only_client(client)
        self.enterContext(patch.object(workspace, "s3_writer", return_value=backend))
        return SimpleNamespace(
            client=client, bucket=destination_bucket, claims=claims, task=task, selection=selection,
            reference=reference, defaults=defaults, manifest=manifest, headers=headers,
            http=self.workspace_api(claims), url=f"/api/publish-destinations/tasks/{task.id}/publish",
        )

    def upload_selection(self, case):
        payload = case.selection.model_dump(mode="json", by_alias=True)
        prepared = case.http.post(case.url, json=payload)
        prepared.raise_for_status()
        for upload in prepared.json()["uploads"]:
            data = (self.source / upload["path"]).read_bytes()
            httpx.put(upload["url"], content=data, headers={
                "If-None-Match": "*", "x-amz-checksum-sha256": base64.b64encode(hashlib.sha256(data).digest()).decode(),
            }).raise_for_status()
        return payload

    def metadata(self, case, key):
        with case.client.get_object(Bucket=case.bucket, Key="metadata/" + key)["Body"] as stream:
            return json.load(stream)
