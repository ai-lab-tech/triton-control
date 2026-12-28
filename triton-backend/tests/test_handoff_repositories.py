"""Repository capture, immutable retries and task staging, using Arrange/Act/Assert."""

import hashlib
import io
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from botocore.exceptions import ClientError
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlmodel import Session, select

from app.api.handoffs_api import router
from app.core.canonical import digest
from app.core.security import get_claims
from app.db.database import get_session
from app.db.entities import HandoffEntity, PreparationTaskEntity, S3ProfileEntity
from app.exceptions import BadRequestError, ConflictError, ForbiddenError
from app.repositories import handoffs as handoff_records
from app.repositories import operations
from app.schemas.handoffs import S3RepositoryInput
from app.schemas.preparation import ReasonRequest
from app.schemas.preparation_settings import PreparationLimits
from app.services import (
    engineering_queue,
    handoff_capture,
    handoff_sources,
    handoffs,
    preparation,
    preparation_settings,
    task_workspace_access,
    task_workspaces,
    teams,
)
from app.services import handoff_repositories as repositories
from app.services.development.task_stage_runner import stage
from app.services.operations import OperationService, OperationWorker
from app.services.publication.workspace_bundle import handoff_history
from tests.test_handoffs import HandoffFixture


class RepositoryTests(HandoffFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.configure_storage()

    def configure_storage(self):
        self.contents = {
            "repo/iris/config.pbtxt": b'name: "iris"',
            "repo/iris/1/model.onnx": b"model bytes",
            "repo/iris/1/helpers/__init__.py": b"",
            "repo/serving.json": b'{"image":"registry/serving"}',
            "repo-other/private": b"outside prefix",
            "data.csv": b"data", "baseline.json": b"{}",
        }
        self.client = MagicMock()
        self.client.get_paginator.return_value.paginate.side_effect = self.pages
        self.client.head_object.side_effect = self.head
        self.client.get_object.side_effect = self.get_object
        self.enterContext(patch.object(repositories, "build_s3_client", return_value=self.client))
        self.enterContext(patch.object(handoff_sources, "build_s3_client", return_value=self.client))

    def test_capture_many_models(self):
        names = ["square", "cube", "sum"]
        for name in names:
            self.contents[f"repo/{name}/config.pbtxt"] = b"config"
            self.contents[f"repo/{name}/1/model.py"] = b"one"
            self.contents[f"repo/{name}/2/model.py"] = b"two"
        source = S3RepositoryInput.model_validate({
            "kind": "s3_repository", "profile_id": 1, "path": "repo",
            "model": {"name": "iris", "versions": ["1"]},
            "additional_models": [{"name": name, "versions": ["2"]} for name in names],
        })
        paths = {item.file.path for item in repositories.resolve(self.session, source).files}
        for name in names:
            self.assertIn(f"{name}/2/model.py", paths)
            self.assertNotIn(f"{name}/1/model.py", paths)
        with self.assertRaises(ValueError):
            S3RepositoryInput.model_validate({**source.model_dump(), "additional_models": [source.model]})

    def test_capture_only_the_two_selected_versions(self):
        self.contents.update({"repo/churn/config.pbtxt": b"config", "repo/churn/3/model.py": b"three",
                              "repo/churn/4/model.py": b"four", "repo/other/config.pbtxt": b"other"})
        source = S3RepositoryInput.model_validate({
            "kind": "s3_repository", "profile_id": 1, "path": "repo",
            "model": {"name": "iris", "versions": ["1"]},
            "additional_model": {"name": "churn", "versions": ["3"]},
        })
        result = repositories.resolve(self.session, source)
        self.assertEqual({item.file.path for item in result.files}, {
            "iris/1/model.onnx", "iris/1/helpers/__init__.py", "iris/config.pbtxt",
            "churn/config.pbtxt", "churn/3/model.py",
        })
        del self.contents["repo/churn/3/model.py"]
        with self.assertRaisesRegex(BadRequestError, "churn"):
            repositories.resolve(self.session, source)

    def test_browse_scopes_keys_to_profile_and_filters_invalid_entries(self):
        pages = self.client.get_paginator.return_value.paginate
        pages.side_effect = None
        pages.return_value = [{"CommonPrefixes": [{"Prefix": "allowed/repo/iris/"}]},
                              {"Contents": [{"Key": key} for key in
                                ("allowed/repo/model", "elsewhere", "allowed/repo/../secret")]}]
        result = handoff_sources.browse(self.session, 1, "repo")
        pages.assert_called_once_with(Bucket="models", Prefix="allowed/repo/", Delimiter="/")
        self.assertEqual([(e.type, e.name) for e in result.entries], [("folder", "iris"), ("file", "model")])
        with self.assertRaises(BadRequestError):
            handoff_sources.browse(self.session, 1, "../other")

    def test_new_model_skips_inference_and_requires_no_explicit_link(self):
        first = handoffs.submit(self.session, self.submitter, self.repository_request())
        self.contents["repo/iris/2/model.onnx"] = b"second"
        second = handoffs.submit(self.session, self.submitter, self.repository_request(revision="v2", new_model=True))
        self.assertIsNone(second.inferred_handoff_id)
        self.assertNotEqual(first.api_target_id, second.api_target_id)
        with self.assertRaises(ValidationError):
            self.repository_request(new_model=True, previous_handoff_id=first.id)

    def test_repository_at_profile_root_is_verified_and_captured(self):
        profile = self.session.get(S3ProfileEntity, 1)
        assert profile is not None
        profile.prefix = "allowed/repo/"
        self.session.commit()
        source = S3RepositoryInput(kind="s3_repository", profile_id=1, path=".")
        self.assertEqual(repositories.inspect_source(self.session, source)[1], ("iris", ["1"]))
        result = repositories.resolve(self.session, source)
        self.assertEqual(result.key, "allowed/repo")
        self.assertIn("iris/config.pbtxt", [item.file.path for item in result.files])
        self.assertTrue(all(item.key.startswith("allowed/repo/") for item in result.files))
        for path in ("..", "./iris", "iris/.."):
            with self.assertRaises(BadRequestError):
                handoff_sources.authorize(self.session, source.model_copy(update={"path": path}))
        with self.assertRaisesRegex(BadRequestError, "parent Triton repository"):
            repositories.inspect_source(self.session, source.model_copy(update={"path": "iris"}))

    def test_reset_stays_on_new_target_even_when_old_versions_are_closer(self):
        self.contents["repo/iris/2/model.onnx"] = b"old"
        old = handoffs.submit(self.session, self.submitter, self.repository_request())
        del self.contents["repo/iris/2/model.onnx"]
        reset = handoffs.submit(self.session, self.submitter, self.repository_request(revision="new", new_model=True))
        self.assertNotEqual(reset.api_target_id, old.api_target_id)
        previous = reset
        for version in ("2", "3"):
            self.contents[f"repo/iris/{version}/model.onnx"] = b"new"
            request = self.repository_request(revision=version)
            history = handoffs.folder_history(
                self.session, self.submitter, request.source, "iris", [version], "dev-lab",
            )
            self.assertEqual([item.id for item in history.previous], [previous.id])
            current = handoffs.submit(self.session, self.submitter, request)
            self.assertEqual(current.api_target_id, reset.api_target_id)
            self.assertEqual(current.inferred_handoff_id, previous.id)
            previous = current

    def test_folder_manually_linked_to_mlflow_continues_from_local_installation(self):
        external = self.submit(self.request(
            origin={"installation_id": "mlflow-lab", "record_id": "models:/iris/1"}, revision="external",
        ))
        linked = handoffs.submit(self.session, self.submitter, self.repository_request(
            previous_handoff_id=external.id, origin={"installation_id": "mlflow-lab", "record_id": "iris"}))
        self.contents["repo/iris/2/model.onnx"] = b"second"
        current = handoffs.submit(self.session, self.submitter, self.repository_request(revision="next"))
        self.assertEqual(current.inferred_handoff_id, linked.id)
        self.assertEqual(current.api_target_id, external.task.id)

    def test_folder_check_detects_versions_and_latest_visible_submission(self):
        request = self.repository_request()
        first = handoffs.submit(self.session, self.submitter, request)
        self.contents["repo/iris/2/model.onnx"] = b"second version"
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_session] = lambda: self.session
        app.dependency_overrides[get_claims] = lambda: self.submitter
        client = self.enterContext(TestClient(app))

        def check():
            response = client.post("/api/preparation/handoff-source-check?installation_id=dev-lab",
                                   json=request.source.model_dump(mode="json"))
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()["repository"]

        history = check()
        self.assertEqual(history["versions"], ["1", "2"])
        self.assertEqual(history["model"], "iris")
        self.assertEqual([item["id"] for item in history["previous"]], [str(first.id)])
        second = handoffs.submit(self.session, self.submitter, self.repository_request(revision="second"))
        self.assertEqual(second.inferred_handoff_id, first.id)
        self.assertEqual(second.api_target_id, first.api_target_id)
        self.assertEqual([item["id"] for item in check()["previous"]], [str(second.id)])
        second_file = self.contents.pop("repo/iris/2/model.onnx")
        handoffs.submit(self.session, self.submitter, self.repository_request(revision="older"))
        self.contents["repo/iris/2/model.onnx"] = second_file
        self.assertEqual([item["id"] for item in check()["previous"]], [str(second.id)])
        other = handoffs.submit(self.session, self.submitter, self.repository_request(revision="separate"))
        self.assertEqual([item["id"] for item in check()["previous"]], [str(other.id)])

    def test_folder_versions_share_one_target_without_preview_or_manual_ids(self):
        first = handoffs.submit(self.session, self.submitter, self.repository_request())
        self.contents["repo/iris/2/model.onnx"] = b"second"
        second = handoffs.submit(self.session, self.submitter, self.repository_request(revision="v2"))
        self.contents["repo/iris/3/model.onnx"] = b"third"
        request = self.repository_request(revision="v3", title="Renamed submission")
        third = handoffs.submit(self.session, self.submitter, request)
        retry = handoffs.submit(self.session, self.submitter, request)

        self.assertEqual({item.api_target_id for item in (first, second, third)}, {first.task.id})
        self.assertIsNone(first.inferred_handoff_id)
        self.assertEqual(second.inferred_handoff_id, first.id)
        self.assertEqual(third.inferred_handoff_id, second.id)
        self.assertEqual(retry.id, third.id)
        self.assertEqual(retry.inferred_handoff_id, second.id)
        self.assertIsNone(third.request.previous_handoff_id)
        entry = engineering_queue.overview(self.session, self.submitter, third.task.id)
        self.assertEqual(entry.source.previous_handoff_id, second.id)
        self.assertEqual(entry.source.previous_label, "iris:2")
        self.assertEqual(entry.source.model_version, "3")
        self.assertTrue(entry.can_edit_tests)
        self.assertEqual(handoff_history(self.session, third.task.id).previous_handoff_id, second.id)

    def test_folder_history_through_capture_api_and_worker(self):
        service = OperationService()
        service.register(handoff_capture.KIND, handoff_capture.adapter)
        self.enterContext(patch.object(handoff_capture, "service", service))
        self.enterContext(patch.object(operations, "now", lambda _: datetime.utcnow()))
        worker = OperationWorker(service, lambda: Session(self.engine))
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_session] = lambda: self.session
        app.dependency_overrides[get_claims] = lambda: self.submitter
        client = self.enterContext(TestClient(app))
        base = "/api/preparation"
        receipts: list[dict[str, Any]] = []
        for version in (1, 2, 3):
            self.contents[f"repo/iris/{version}/model.onnx"] = f"weights-{version}".encode()
            request = self.request(source={"kind": "s3_repository", "profile_id": 1, "path": "repo"},
                                   revision=f"revision-{version}").model_dump(mode="json")
            preview = client.post(base + "/handoff-source-check", json=request["source"],
                                  params={"installation_id": request["origin"]["installation_id"]})
            self.assertEqual(preview.status_code, 200, preview.text)
            history = preview.json()["repository"]
            self.assertEqual(history["versions"][-1], str(version))
            self.assertEqual([item["version"] for item in history["previous"]],
                             [str(version - 1)] if receipts else [])

            headers = {"Idempotency-Key": f"folder-capture-{version}"}
            queued = client.post(base + "/handoff-captures", headers=headers, json=request)
            self.assertEqual(queued.status_code, 202, queued.text)
            worker.run_once()
            result = service.read(self.session, self.submitter, queued.json()["id"])
            self.assertEqual(result.state, "succeeded", result.message)
            response = client.get(base + "/handoffs/" + result.result["handoff_id"])
            self.assertEqual(response.status_code, 200, response.text)
            receipt = response.json()
            self.assertEqual(receipt["inferred_handoff_id"], receipts[-1]["id"] if receipts else None)
            receipts.append(receipt)
            self.assertEqual(receipt["api_target_id"], receipts[0]["task"]["id"])
            retry = client.post(base + "/handoff-captures", headers=headers, json=request)
            self.assertEqual(retry.json()["id"], result.id)
        self.assertEqual(len(self.session.exec(select(HandoffEntity)).all()), 3)

    def test_existing_folder_receipt_uses_its_task_as_the_stable_target(self):
        add = handoff_records.add

        def insert_legacy(session, row, recipients):
            row.payload.pop("api_target_id")
            add(session, row, recipients)

        with patch.object(handoff_records, "add", side_effect=insert_legacy):
            first = handoffs.submit(self.session, self.submitter, self.repository_request())
        self.contents["repo/iris/2/model.onnx"] = b"second"

        second = handoffs.submit(self.session, self.submitter, self.repository_request(revision="v2"))

        self.assertEqual(second.api_target_id, first.task.id)
        self.assertEqual(second.inferred_handoff_id, first.id)
        self.assertNotIn("api_target_id", self.session.get(HandoffEntity, first.id).payload)

    def test_folder_history_does_not_cross_installations(self):
        first = handoffs.submit(self.session, self.submitter, self.repository_request())
        self.contents["repo/iris/2/model.onnx"] = b"second"
        request = self.repository_request(revision="v2", origin={"installation_id": "other", "record_id": "iris"})
        second = handoffs.submit(self.session, self.submitter, request)
        self.assertIsNone(second.inferred_handoff_id)
        self.assertNotEqual(second.api_target_id, first.api_target_id)

    def test_folder_detection_requires_one_model_and_sorts_versions_numerically(self):
        files = ["iris/config.pbtxt", "iris/10/model", "iris/2/model", "iris/2/weights", "iris/docs/info"]
        self.assertEqual(repositories.single_model(files), ("iris", ["2", "10"]))
        self.assertIsNone(repositories.single_model([*files, "another/config.pbtxt"]))

    def test_repository_check_uses_only_metadata(self):
        # Arrange
        source = self.repository_request().source
        # Act
        versioned = repositories.check_source(self.session, source)
        # Assert
        self.assertTrue(versioned)
        self.client.get_object.assert_not_called()

    def test_repository_check_rejects_null_versions(self):
        # Arrange
        source = self.repository_request().source
        self.client.head_object.side_effect = None
        self.client.head_object.return_value = {"ContentLength": 1, "VersionId": "null"}
        # Act
        with self.assertRaises(repositories.MissingVersionError) as error:
            repositories.check_source(self.session, source)
        # Assert
        self.assertIn("versioning", str(error.exception))
        self.client.get_object.assert_not_called()

    def test_single_file_version_check_uses_only_metadata(self):
        for version, expected in [("v1", True), ("null", False)]:
            with self.subTest(version=version):
                # Arrange
                source = self.repository_request().dataset
                self.client.head_object.side_effect = None
                self.client.head_object.return_value = {"ContentLength": 1, "VersionId": version, "ETag": "abc"}
                # Act
                versioned = handoff_sources.check_source(self.session, source)
                # Assert
                self.assertEqual(versioned, expected)
                self.client.get_object.assert_not_called()

    def test_single_file_rejects_invalid_size_before_download(self):
        for size in (0, 2**60):
            for action in (handoff_sources.check_source, handoff_sources.resolve):
                with self.subTest(size=size, action=action):
                    # Arrange
                    source = self.repository_request().dataset
                    self.client.head_object.side_effect = None
                    self.client.head_object.return_value = {"ContentLength": size, "VersionId": "v1"}
                    # Act
                    with self.assertRaises(BadRequestError) as error:
                        action(self.session, source)
                    # Assert
                    self.assertIn("limit or is empty", str(error.exception))
                    self.client.get_object.assert_not_called()

    def pages(self, **kwargs):
        entries = [{"Key": "allowed/" + path, "Size": len(data)}
                   for path, data in self.contents.items() if ("allowed/" + path).startswith(kwargs["Prefix"])]
        # Multiple pages exercise full traversal. Directory markers are ignored.
        return [{"Contents": entries[:2]}, {"Contents": entries[2:] + [
            {"Key": kwargs["Prefix"] + "iris/", "Size": 0},
        ]}]

    def head(self, **kwargs):
        data = self.contents[kwargs["Key"].removeprefix("allowed/")]
        return {"ContentLength": len(data), "VersionId": "v1"}

    def get_object(self, **kwargs):
        data = self.contents[kwargs["Key"].removeprefix("allowed/")]
        return {"VersionId": "v1", "Body": io.BytesIO(data)}

    def repository_request(self, **changes):
        return self.request(
            source={"kind": "s3_repository", "profile_id": 1, "path": "repo/"},
            dataset={"profile_id": 1, "path": "data.csv"},
            baseline={"profile_id": 1, "path": "baseline.json"},
            expected_behavior="correct prediction", acceptance_criteria="accuracy >= 0.95", **changes,
        )

    def instance_handoff(
        self, version, revision, previous=None, instance=16, claims=None, *, breaking=False, installation="lab",
    ):
        self.contents[f"repo/iris/{version}/model.onnx"] = b"model"
        source = S3RepositoryInput.model_validate({
            "kind": "s3_repository", "profile_id": 1, "path": "repo",
            "model": {"name": "iris", "versions": [str(version)]},
        })
        request = self.repository_request(
            origin={"installation_id": installation, "record_id": f"instance:{instance}:iris"},
            breaking_api_change=breaking,
            revision=revision, previous_handoff_id=previous,
        )
        return handoffs.submit(self.session, claims or self.submitter, request.model_copy(update={"source": source}))

    def test_latest_revision_per_visible_target_includes_same_version(self):
        # Arrange
        first = self.instance_handoff(2, "first")
        tenth = self.instance_handoff(10, "tenth", first.id)
        retry = self.instance_handoff(10, "retry", tenth.id)
        current = self.instance_handoff(11, "current")
        self.instance_handoff(12, "future")
        self.instance_handoff(9, "other-instance", instance=17)
        self.instance_handoff(9, "private", claims=self.engineer)

        # Act
        matches = handoffs.instance_predecessors(self.session, self.submitter, 16, "iris", 11)
        successor = self.instance_handoff(11, "update", matches[1].id)

        # Assert
        self.assertEqual([(item.id, item.version) for item in matches], [(current.id, "11"), (retry.id, "10")])
        self.assertEqual(successor.api_target_id, first.task.id)
        self.assertEqual(handoffs.instance_predecessors(self.session, self.submitter, 16, "other", 11), [])

    def test_cross_installation_link_remains_visible_without_merging_independent_targets(self):
        # Arrange
        local = self.instance_handoff(1, "local")
        external = self.submit(self.request(
            origin={"installation_id": "mlflow-lab", "record_id": "models:/iris/1"}, revision="external",
        ))
        linked = self.instance_handoff(2, "linked", external.id, installation="mlflow-lab")

        # Act
        matches = handoffs.instance_predecessors(self.session, self.submitter, 16, "iris", 3)

        # Assert
        self.assertEqual([item.id for item in matches], [linked.id, local.id])
        self.assertEqual(linked.api_target_id, external.task.id)

    def test_reset_skips_older_higher_versions_and_stops_at_breaking_change(self):
        # Arrange
        root = self.instance_handoff(1, "first")
        old = self.instance_handoff(2, "second", root.id)
        reset = self.instance_handoff(1, "reset", old.id, breaking=True)

        # Act
        matches = handoffs.instance_predecessors(self.session, self.submitter, 16, "iris", 3)
        new = self.instance_handoff(4, "next-api", reset.id, breaking=True)

        # Assert
        self.assertEqual([item.id for item in matches], [reset.id])
        self.assertEqual(new.api_target_id, root.task.id)
        self.assertEqual(handoffs.instance_predecessors(self.session, self.submitter, 16, "iris", 3), [])

    def test_corrections_link_to_the_latest_submission_including_version_one(self):
        # Arrange
        root = self.instance_handoff(1, "first")
        first = handoffs.instance_predecessors(self.session, self.submitter, 16, "iris", 1)
        second = self.instance_handoff(2, "second", root.id)
        correction = self.instance_handoff(2, "corrected", second.id)

        # Act
        matches = handoffs.instance_predecessors(self.session, self.submitter, 16, "iris", 2)

        # Assert
        self.assertEqual([item.id for item in first], [root.id])
        self.assertEqual([item.id for item in matches], [correction.id])
        self.assertEqual(correction.api_target_id, root.task.id)

    def test_queue_shows_the_previous_model_version_only_while_access_is_current(self):
        # Arrange
        previous = self.instance_handoff(1, "original")
        current = self.instance_handoff(2, "update", previous.id, claims=self.engineer)

        # Act
        before = engineering_queue.overview(self.session, self.engineer, current.task.id)
        teams.set_member(self.session, self.admin, self.team.id, 2, active=False)
        after = engineering_queue.overview(self.session, self.engineer, current.task.id)

        # Assert
        self.assertEqual(before.source.previous_label, "iris:1")
        self.assertEqual(before.source.previous_handoff_id, previous.id)
        self.assertIsNone(after.source.previous_label)
        self.assertIsNone(after.source.previous_handoff_id)

    def test_predecessor_endpoint_omits_cancelled_tasks_and_rejects_viewers(self):
        # Arrange
        previous = self.instance_handoff(1, "original")
        cancelled = self.instance_handoff(1, "discarded")
        preparation.cancel(self.session, self.submitter, cancelled.task.id,
                           ReasonRequest(expected_revision=cancelled.task.revision, reason="Discarded"))
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_session] = lambda: self.session
        app.dependency_overrides[get_claims] = lambda: self.submitter
        client = self.enterContext(TestClient(app))
        path = "/api/preparation/handoff-predecessors?instance_id=16&model=iris&version=2"

        # Act
        result = client.get(path)
        app.dependency_overrides[get_claims] = lambda: self.claims(5)
        denied = client.get(path)

        # Assert
        self.assertEqual(result.status_code, 200)
        self.assertEqual([row["id"] for row in result.json()], [str(previous.id)])
        self.assertEqual(set(result.json()[0]), {"id", "title", "version", "created_at"})
        self.assertEqual(denied.status_code, 403)

    def test_independent_api_targets_require_a_choice_even_with_identical_titles(self):
        # Arrange
        first = self.instance_handoff(1, "one")
        second = self.instance_handoff(1, "two")

        # Act
        matches = handoffs.instance_predecessors(self.session, self.engineer, 16, "iris", 2)

        # Assert
        self.assertCountEqual([item.id for item in matches], [first.id, second.id])

    def test_served_model_handoff_captures_only_selected_version_with_its_config(self):
        # Arrange
        self.contents.update({"repo/iris/2/model.onnx": b"other version", "repo/other/1/model.onnx": b"other model"})
        request = self.repository_request()
        source = S3RepositoryInput.model_validate({
            "kind": "s3_repository", "profile_id": 1, "path": "repo", "model": {"name": "iris", "versions": ["1"]},
        })
        request = request.model_copy(update={"source": source})

        # Act
        receipt = handoffs.submit(self.session, self.submitter, request)

        # Assert
        self.assertEqual([file.file.path for file in receipt.source.files], [
            "iris/1/helpers/__init__.py", "iris/1/model.onnx", "iris/config.pbtxt",
        ])
        self.assertEqual(receipt.request.source, source)

    def test_pair_has_its_own_receipt_and_ignores_version_order(self):
        # Arrange
        self.contents.update({"repo/churn/config.pbtxt": b"config", "repo/churn/3/model.py": b"three",
                              "repo/churn/4/model.py": b"four"})
        request = self.repository_request()

        def submit(versions):
            source = S3RepositoryInput.model_validate({
                "kind": "s3_repository", "profile_id": 1, "path": "repo",
                "model": {"name": "iris", "versions": ["1"]},
                "additional_model": {"name": "churn", "versions": versions} if versions else None,
            })
            return handoffs.submit(self.session, self.submitter, request.model_copy(update={"source": source}))

        # Act
        single = submit([])
        pair = submit(["4", "3"])
        retry = submit(["3", "4"])

        # Assert
        self.assertNotEqual(single.id, pair.id)
        self.assertEqual(pair.id, retry.id)
        self.assertEqual(single.id, submit([]).id)

    def test_selected_models_and_versions_have_independent_idempotent_receipts(self):
        self.contents.update({
            "repo/iris/2/model.onnx": b"version two",
            "repo/other/config.pbtxt": b'name: "other"',
            "repo/other/1/model.onnx": b"other model",
        })
        whole_repository = self.repository_request()
        requests = []
        for model, version in (("iris", "1"), ("iris", "2"), ("other", "1")):
            source = S3RepositoryInput(kind="s3_repository", profile_id=1, path="repo", model={
                "name": model, "versions": [version],
            })
            requests.append(whole_repository.model_copy(update={"source": source}))

        first_request = requests[0]
        add = handoff_records.add

        def add_legacy_receipt(session, row, recipients):
            source = row.payload["source"]
            row.identity_digest = digest({
                "installation_id": first_request.origin.installation_id, "revision": first_request.revision,
                "kind": first_request.source.kind, "endpoint": source["endpoint"],
                "bucket": source["bucket"], "key": source["key"], "version_id": None,
            })
            add(session, row, recipients)

        with patch.object(handoff_records, "add", side_effect=add_legacy_receipt):
            first = handoffs.submit(self.session, self.submitter, first_request)
        requests.append(whole_repository)
        receipts = [first, *(handoffs.submit(self.session, self.submitter, req) for req in requests[1:])]
        self.assertEqual(len({receipt.task.id for receipt in receipts}), len(requests))
        with patch.object(repositories, "resolve", side_effect=AssertionError("retry must reuse the receipt")):
            for req, receipt in zip(requests, receipts, strict=True):
                self.assertEqual(handoffs.submit(self.session, self.submitter, req).id, receipt.id)

    def test_pins_every_file_and_preserves_relative_layout_including_empty_files(self):
        # Arrange
        source = self.repository_request().source
        # Act
        captured = repositories.resolve(self.session, source)
        # Assert
        self.assertEqual([file.file.path for file in captured.files], [
            "iris/1/helpers/__init__.py", "iris/1/model.onnx", "iris/config.pbtxt", "serving.json",
        ])
        for file in captured.files:
            data = self.contents[file.source.path]
            self.assertEqual(file.file.digest, "sha256:" + hashlib.sha256(data).hexdigest())
            self.assertEqual(file.version_id, "v1")
            self.assertEqual(file.file.size, len(data))
        self.assertTrue(all(call.kwargs["VersionId"] == "v1" for call in self.client.get_object.call_args_list))
        self.assertTrue(all(call.kwargs["Prefix"] == "allowed/repo/"
                            for call in self.client.get_paginator.return_value.paginate.call_args_list))

    def test_retry_keeps_snapshot_after_live_folder_changes(self):
        # Arrange
        request = self.repository_request()
        first = handoffs.submit(self.session, self.submitter, request)
        self.contents["repo/iris/1/model.onnx"] = b"changed"
        capture = self.enterContext(patch.object(repositories, "resolve", side_effect=AssertionError("must reuse")))
        # Act
        repeated = handoffs.submit(self.session, self.submitter, request)
        # Assert
        self.assertEqual(repeated.id, first.id)
        self.assertEqual(repeated.source_snapshot.inventory, first.source_snapshot.inventory)
        capture.assert_not_called()
        self.assertEqual(len(self.session.exec(select(HandoffEntity)).all()), 1)

    def test_new_revision_captures_new_inventory(self):
        # Arrange
        first = handoffs.submit(self.session, self.submitter, self.repository_request())
        self.contents["repo/iris/1/model.onnx"] = b"changed model"
        # Act
        second = handoffs.submit(self.session, self.submitter, self.repository_request(revision="2"))
        # Assert
        self.assertNotEqual(first.task.id, second.task.id)
        self.assertNotEqual(first.source_snapshot.inventory, second.source_snapshot.inventory)

    def test_workspace_restores_repository_without_archive_extraction(self):
        # Arrange
        receipt = handoffs.submit(self.session, self.submitter, self.repository_request())
        inputs = task_workspace_access.load_inputs(self.session, receipt.task.id)
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        document = task_workspaces.document(receipt.task.id, inputs)
        def fetch(index):
            return io.BytesIO(self.contents[inputs.files[index].artifact.source.path])
        # Act
        task_workspace_access.authorize_inputs(self.session, inputs)
        stage(root, document, fetch)
        # Assert
        self.assertEqual((root / "verified/source/iris/config.pbtxt").read_bytes(), b'name: "iris"')
        self.assertEqual((root / "verified/source/iris/1/model.onnx").read_bytes(), b"model bytes")
        self.assertEqual((root / "verified/source/iris/1/helpers/__init__.py").read_bytes(), b"")
        self.assertEqual(len(document["files"]), 6)
        # The editor mount enforces read-only access. cp -r preserves owner write on the copy.
        self.assertEqual((root / "verified/source/iris/config.pbtxt").stat().st_mode & 0o777, 0o644)
        self.assertEqual((root / "verified/task.json").stat().st_mode & 0o777, 0o444)

    def test_unversioned_file_rejects_entire_submission(self):
        # Arrange
        self.client.head_object.side_effect = lambda **kwargs: {"VersionId": "null", "ContentLength": 1}
        request = self.repository_request()
        # Act
        with self.assertRaises(BadRequestError) as error:
            handoffs.submit(self.session, self.submitter, request)
        # Assert
        self.assertIn("versioning", str(error.exception))
        self.assertEqual(self.session.exec(select(PreparationTaskEntity)).all(), [])

    def unversioned_repository(self):
        preparation_settings.update(self.session, self.admin, PreparationLimits(require_s3_versioning="optional"))

        def unversioned(**kwargs):
            return {**self.head(**kwargs), "VersionId": "null", "ETag": '"etag"'}

        self.client.head_object.side_effect = unversioned
        self.client.get_object.side_effect = lambda **kwargs: {**self.get_object(**kwargs), "VersionId": "null"}
        return self.repository_request()

    def test_optional_versioning_rejects_unversioned_repository_by_default(self):
        # Arrange
        request = self.unversioned_repository()

        # Act
        with self.assertRaises(repositories.MissingVersionError):
            handoffs.submit(self.session, self.submitter, request)

        # Assert
        self.assertEqual(self.session.exec(select(PreparationTaskEntity)).all(), [])

    def test_preflight_reports_unversioned_repository_when_allowed(self):
        # Arrange
        request = self.unversioned_repository()

        # Act
        versioned = repositories.check_source(self.session, request.source, require_versioning=False)

        # Assert
        self.assertFalse(versioned)
        self.client.get_object.assert_not_called()

    def test_versioning_opt_out_checks_every_repository_file_by_etag(self):
        # Arrange
        request = self.unversioned_repository().model_copy(update={"require_s3_versioning": False})

        # Act
        receipt = handoffs.submit(self.session, self.submitter, request)

        # Assert
        self.assertFalse(receipt.requirements.require_s3_versioning)
        inputs = [*receipt.source.files, receipt.dataset, receipt.baseline]
        self.assertCountEqual([call.kwargs["Key"] for call in self.client.get_object.call_args_list],
                              [item.key for item in inputs])
        self.assertTrue(all(call.kwargs["IfMatch"] == '"etag"' for call in self.client.get_object.call_args_list))

    def test_opt_in_repository_keeps_pinned_versions_and_hashes_unversioned_files(self):
        # Arrange
        preparation_settings.update(self.session, self.admin, PreparationLimits(require_s3_versioning=False))
        mutable_key = "allowed/repo/iris/1/model.onnx"

        def head(**kwargs):
            metadata = self.head(**kwargs)
            return {**metadata, "VersionId": "null", "ETag": '"model"'} if kwargs["Key"] == mutable_key else metadata

        def get_object(**kwargs):
            response = self.get_object(**kwargs)
            return {**response, "VersionId": "null"} if kwargs["Key"] == mutable_key else response

        self.client.head_object.side_effect = head
        self.client.get_object.side_effect = get_object
        request = self.repository_request()

        # Act
        receipt = handoffs.submit(self.session, self.submitter, request)
        inputs = task_workspace_access.load_inputs(self.session, receipt.task.id)

        # Assert
        source = inputs.files[1].artifact
        self.assertIsNone(source.version_id)
        self.assertEqual(source.file.digest, "sha256:" + hashlib.sha256(b"model bytes").hexdigest())
        self.assertEqual(inputs.files[0].artifact.version_id, "v1")
        self.client.get_object.assert_any_call(Bucket="models", Key=mutable_key, IfMatch='"model"')

    def test_unversioned_repository_rejects_same_size_overwrite_after_hashing(self):
        # Arrange
        preparation_settings.update(self.session, self.admin, PreparationLimits(require_s3_versioning=False))
        mutable_key = "allowed/repo/iris/1/model.onnx"
        original_get = self.get_object
        etag = '"original"'

        def head(**kwargs):
            metadata = self.head(**kwargs)
            return {**metadata, "VersionId": None, "ETag": etag} if kwargs["Key"] == mutable_key else metadata

        def get_object(**kwargs):
            nonlocal etag
            response = original_get(**kwargs)
            if kwargs["Key"] == mutable_key:
                etag = '"replaced"'
                response["VersionId"] = None
            return response

        self.client.head_object.side_effect = head
        self.client.get_object.side_effect = get_object
        request = self.repository_request()

        # Act
        with self.assertRaises(ConflictError) as error:
            handoffs.submit(self.session, self.submitter, request)

        # Assert
        self.assertIn("changed during capture", str(error.exception))
        self.assertEqual(self.session.exec(select(HandoffEntity)).all(), [])

    def test_changing_membership_during_capture_creates_no_task(self):
        # Arrange
        original = self.pages
        count = 0
        def changing(**kwargs):
            nonlocal count
            count += 1
            if count == 2:
                self.contents["repo/iris/2/model.onnx"] = b"new version"
            return original(**kwargs)
        self.client.get_paginator.return_value.paginate.side_effect = changing
        # Act
        with self.assertRaises(ConflictError) as error:
            handoffs.submit(self.session, self.submitter, self.repository_request())
        # Assert
        self.assertIn("changed during capture", str(error.exception))
        self.assertEqual(self.session.exec(select(HandoffEntity)).all(), [])

    def test_changed_object_version_during_capture_is_rejected(self):
        # Arrange
        original = self.head
        calls = 0
        def changing(**kwargs):
            nonlocal calls
            calls += 1
            return {**original(**kwargs), "VersionId": "v2" if calls > 8 else "v1"}
        self.client.head_object.side_effect = changing
        # Act
        with self.assertRaises(ConflictError) as error:
            repositories.resolve(self.session, self.repository_request().source)
        # Assert
        self.assertIn("changed during capture", str(error.exception))

    def test_invalid_paths_are_rejected_before_download(self):
        for path in ("../outside", "iris/../escape", "iris//bad", "iris/1/back\\slash", "iris/1/a:b"):
            with self.subTest(path=path):
                # Arrange
                self.contents["repo/" + path] = b"invalid"
                self.client.get_object.reset_mock()
                # Act
                with self.assertRaises(BadRequestError) as error:
                    repositories.resolve(self.session, self.repository_request().source)
                # Assert
                self.assertIn("unsafe", str(error.exception))
                self.client.get_object.assert_not_called()
                del self.contents["repo/" + path]

    def test_file_directory_collision_is_rejected(self):
        # Arrange
        self.contents["repo/iris/1"] = b"file blocking directory"
        # Act
        with self.assertRaises(BadRequestError) as error:
            repositories.resolve(self.session, self.repository_request().source)
        # Assert
        self.assertIn("collision", str(error.exception))

    def test_empty_or_non_repository_prefix_is_rejected(self):
        # Arrange
        source = S3RepositoryInput(kind="s3_repository", profile_id=1, path="missing")
        # Act
        with self.assertRaises(BadRequestError) as error:
            repositories.resolve(self.session, source)
        # Assert
        self.assertIn("config.pbtxt", str(error.exception))

    def test_repository_limits_reject_before_downloading(self):
        for limit in ("MAX_BYTES", "MAX_FILES"):
            with self.subTest(limit=limit):
                # Arrange
                self.client.get_object.reset_mock()
                # Act
                guard = (patch.object(repositories, "MAX_FILES", 1) if limit == "MAX_FILES" else
                         patch.object(repositories, "effective", return_value=PreparationLimits().model_copy(
                             update={"max_input_gib": 0})))
                with guard, self.assertRaises(BadRequestError):
                    repositories.resolve(self.session, self.repository_request().source)
                # Assert
                self.client.get_object.assert_not_called()

    def test_provider_denial_is_sanitized(self):
        # Arrange
        self.client.head_object.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "secret"}}, "HeadObject",
        )
        # Act
        with self.assertRaises(ForbiddenError) as error:
            repositories.resolve(self.session, self.repository_request().source)
        # Assert
        self.assertNotIn("secret", str(error.exception))

    def test_expired_capture_stops_before_listing(self):
        # Arrange
        clock = self.enterContext(patch.object(repositories.time, "monotonic", side_effect=[0, 3601]))
        # Act
        with self.assertRaises(BadRequestError) as error:
            repositories.resolve(self.session, self.repository_request().source)
        # Assert
        self.assertIn("time limit", str(error.exception))
        self.client.get_object.assert_not_called()
        self.assertEqual(clock.call_count, 2)

    def test_source_profile_changes_revoke_workspace_access(self):
        # Arrange
        receipt = handoffs.submit(self.session, self.submitter, self.repository_request())
        inputs = task_workspace_access.load_inputs(self.session, receipt.task.id)
        profile = self.session.get(S3ProfileEntity, 1)
        profile.prefix = "elsewhere"
        self.session.add(profile)
        self.session.commit()
        # Act
        with self.assertRaises(ForbiddenError) as error:
            task_workspace_access.authorize_inputs(self.session, inputs)
        # Assert
        self.assertIn("authorized profile", str(error.exception))

    def test_repository_selector_cannot_claim_a_single_object_version(self):
        # Arrange
        payload = {"kind": "s3_repository", "profile_id": 1, "path": "repo", "version_id": "v1"}
        # Act
        with self.assertRaises(ValidationError) as error:
            S3RepositoryInput.model_validate(payload)
        # Assert
        self.assertIn("extra_forbidden", str(error.exception))

    def test_oversized_inventory_is_rejected_without_creating_a_task(self):
        # Arrange
        self.enterContext(patch.object(repositories, "MAX_MANIFEST_BYTES", 100))
        request = self.repository_request()
        # Act
        with self.assertRaises(BadRequestError) as error:
            handoffs.submit(self.session, self.submitter, request)
        # Assert
        self.assertIn("metadata limit", str(error.exception))
        self.assertEqual(self.session.exec(select(PreparationTaskEntity)).all(), [])

    def test_file_and_folder_at_same_key_remain_distinct_submissions(self):
        # Arrange
        self.contents["repo"] = b"independent object at prefix key"
        first = handoffs.submit(self.session, self.submitter, self.request(source={"profile_id": 1, "path": "repo"}))
        # Act
        folder = handoffs.submit(self.session, self.submitter, self.repository_request())
        repeated = handoffs.submit(self.session, self.submitter, self.repository_request())
        # Assert
        self.assertNotEqual(first.id, folder.id)
        self.assertEqual(folder.id, repeated.id)
        self.assertEqual(len(self.session.exec(select(HandoffEntity)).all()), 2)

    def test_http_roundtrip_exposes_each_file_and_exact_snapshot(self):
        # Arrange
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_session] = lambda: self.session
        app.dependency_overrides[get_claims] = lambda: self.submitter
        client = self.enterContext(TestClient(app))
        request = self.repository_request().model_dump(mode="json")
        # Act
        submitted = client.post("/api/preparation/handoffs", json=request)
        payload = submitted.json()
        fetched = client.get("/api/preparation/handoffs/" + payload["id"])
        # Assert
        self.assertEqual(submitted.status_code, 200)
        self.assertEqual(fetched.status_code, 200)
        self.assertEqual(fetched.json()["source"], payload["source"])
        self.assertEqual(payload["request"]["source"]["kind"], "s3_repository")
        self.assertEqual(len(payload["source"]["files"]), 4)
        self.assertTrue(payload["source_snapshot"]["inventory"].startswith("sha256:"))

    def test_workspace_download_rejects_tampered_version_or_bytes(self):
        for changed in ("version", "bytes"):
            with self.subTest(changed=changed):
                # Arrange
                artifact = repositories.resolve(self.session, self.repository_request().source).files[1]
                root = Path(self.enterContext(tempfile.TemporaryDirectory()))
                response = {"VersionId": "wrong" if changed == "version" else artifact.version_id,
                            "Body": io.BytesIO(b"model bytes" if changed == "version" else b"wrong bytes")}
                original = self.client.get_object.side_effect
                self.client.get_object.side_effect = lambda **kwargs: response
                # Act
                with self.assertRaises(BadRequestError) as error:
                    handoff_sources.download(self.session, artifact, root / "model")
                # Assert
                self.assertIn("snapshot", str(error.exception))
                self.assertTrue(response["Body"].closed)
                self.client.get_object.side_effect = original
