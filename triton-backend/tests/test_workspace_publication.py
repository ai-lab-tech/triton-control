"""A task publication consumes a retained validation result and returns a pinned release."""

import json
import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from pydantic import SecretStr

from app.core.canonical import digest
from app.repositories import preparation as task_records
from app.schemas.materialization import MaterializationPlan, StorageBinding
from app.schemas.serving_metadata import ServingRelease
from app.services.candidates.artifacts import CaptureLimits
from app.services.local_bindings import ResolvedCredential
from app.services.materialization.kubernetes import manifests
from app.services.materialization.s3 import VersionedS3
from app.services.publication import untested
from app.services.publication.storage import run_git
from app.services.release_reader.published import read_published
from app.services.serving_metadata import load_metadata
from tests import test_local_bindings
from tests.test_candidate_import import CandidateFixture
from tests.workspace_publication_fixtures import PublicationFixtures

ENDPOINT = os.getenv("CANDIDATE_IMPORT_TEST_S3_ENDPOINT")


@unittest.skipUnless(ENDPOINT, "requires disposable versioned S3")
class WorkspacePublication(PublicationFixtures, CandidateFixture, unittest.TestCase):
    @unittest.skipUnless(os.getenv("DIRECT_S3_TEST_TRITON") and os.getenv("DIRECT_S3_TEST_ENDPOINT")
                         and os.getenv("DIRECT_S3_TEST_KUBECONFIG"), "requires a Triton qualification cluster")
    def test_triton_serves_published_model_directly_from_s3(self):
        from tests.test_perf_validation_kubernetes import PerfValidationTests

        # Arrange
        for path in self.source.rglob("*"):
            if path.is_file():
                path.unlink()
        for path, content in PerfValidationTests.files.items():
            dest = self.source / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
        state = self.arrange_folder(True, image=os.environ["DIRECT_S3_TEST_TRITON"])
        self.upload_selected_files(state)
        result = self.finalize_folder(state)
        release = ServingRelease.model_validate(self.folder_release(state, result))
        plan = self.published_folder_plan(state)
        bucket = state.bucket
        uri = urlsplit(release.spec.repository.uri)
        binding = StorageBinding(bucket=bucket, prefix=uri.path.strip("/"),
                                 endpoint=os.environ["DIRECT_S3_TEST_ENDPOINT"], secret_name="reader", allow_http=True)
        namespace = "direct-s3-" + uuid4().hex[:12]
        pod, = manifests(release, plan, None, binding, name="triton", namespace=namespace, limits=CaptureLimits())
        kube = ["kubectl", "--kubeconfig", os.environ["DIRECT_S3_TEST_KUBECONFIG"]]
        subprocess.run([*kube, "create", "namespace", namespace], check=True)
        self.addCleanup(subprocess.run, [*kube, "delete", "namespace", namespace, "--wait=false"], check=True)
        kube += ["-n", namespace]
        subprocess.run([*kube, "create", "-f", "-"], input=json.dumps({
            "apiVersion": "v1", "kind": "Secret", "metadata": {"name": "reader"},
            "stringData": {"AWS_ACCESS_KEY_ID": "candidate_test", "AWS_SECRET_ACCESS_KEY": "candidate_test_password"}
        }).encode(), check=True)
        # Act
        subprocess.run([*kube, "create", "-f", "-"], input=json.dumps(pod).encode(), check=True)
        ready = subprocess.run([*kube, "wait", "pod/triton", "--for=condition=Ready", "--timeout=150s"])
        if ready.returncode:
            subprocess.run([*kube, "logs", "triton"])
            ready.check_returncode()
        inference = {"inputs": [{"name": "X", "datatype": "INT32", "shape": [1], "data": [3]}]}
        result = subprocess.check_output([*kube, "exec", "triton", "--", "curl", "-fsS",
                                          "localhost:8000/v2/models/check/versions/1/infer",
                                          "-H", "Content-Type: application/json", "-d", json.dumps(inference)])
        # Assert
        self.assertEqual(len(pod["spec"]["containers"]), 1)
        self.assertFalse(pod["spec"].get("initContainers"))
        self.assertEqual(json.loads(result)["outputs"][0]["data"], [6])

    def test_folder_preserves_dotted_model_name_in_startup_settings(self):
        model = self.source / "qwen2.5-0.5b"
        (self.source / "iris").rename(model)
        config = model / "config.pbtxt"
        config.write_bytes(config.read_bytes().replace(b"iris", model.name.encode()))
        state = self.arrange_folder(True)
        self.upload_selected_files(state)

        result = self.finalize_folder(state)

        release = self.folder_release(state, result)
        self.assertEqual(release["metadata"]["name"], "qwen2-5-0-5b-v1")
        self.assertEqual(release["spec"]["models"][0]["name"], model.name)

    def test_invalid_model_name_is_rejected_before_upload(self):
        state = self.arrange_folder(True)
        for file in state.payload["files"]:
            file["path"] = file["path"].replace("iris/", "__/", 1)

        response = state.http.post(state.base + "/folder-uploads", json=state.payload)

        self.assertEqual(response.status_code, 400)
        self.assertIn("Invalid Triton model name", response.text)

    def test_workspace_folder_uses_only_destination_bucket(self):
        for versioned in (False, True):
            with self.subTest(versioned=versioned):
                # Arrange
                state = self.arrange_folder(versioned)
                uploads = self.upload_selected_files(state)

                # Act
                result = self.finalize_folder(state)

                # Assert
                self.assertEqual({entry["path"] for entry in uploads}, set(state.contents))
                self.assertEqual(result["validation"], "not_tested")
                spec = self.folder_release(state, result)["spec"]
                self.assertEqual(spec["resourcesPerReplica"], state.resources)
                location = urlsplit(spec["repository"]["uri"])
                self.assertEqual(location.netloc, state.bucket)
                self.assertTrue(location.path.startswith("/prod/models/"))
                keys = [obj["Key"] for obj in state.client.list_objects_v2(Bucket=state.bucket)["Contents"]]
                self.assertTrue(all(k.startswith(("prod/models/", "metadata/")) for k in keys))
                for path, data in state.contents.items():
                    self.assertEqual(self.folder_bytes(state, location.path.strip("/") + "/" + path), data)
                reads = [call.kwargs["Key"] for call in state.backend.get_object.call_args_list]
                self.assertTrue(all(k.startswith("metadata/") or k.endswith("/config.pbtxt") for k in reads), reads)
                writes = [call.kwargs["Key"] for call in state.backend.put_object.call_args_list]
                self.assertTrue(all(k.startswith("metadata/") for k in writes), writes)
                state.backend.copy_object.assert_not_called()

    def test_folder_import_verifies_embedded_lineage_without_a_lineage_file(self):
        # Arrange
        state = self.arrange_folder(True)
        self.upload_selected_files(state)
        result = self.finalize_folder(state)
        document = self.folder_release(state, result)
        binding = ResolvedCredential("s3", {
            "endpoint": ENDPOINT, "bucket": state.bucket, "prefix": "metadata", "region": "us-east-1",
            "force_path_style": True, "ca_certificate": "",
        }, SecretStr("candidate_test"), SecretStr("candidate_test_password"))

        # Act
        published = read_published(binding, result["release_link"], None)

        # Assert
        self.assertEqual(document["metadata"], {"name": "iris-v1"})
        self.assertEqual(set(document["spec"]["repository"]), {"uri"})
        advanced = document["advanced"]
        self.assertEqual(set(advanced), {"releaseId", "lineage", "lineageChecksum", "notes"})
        self.assertEqual(advanced["lineage"]["taskId"], state.base.split("/")[-1])
        self.assertNotIn("sourceInstallationId", advanced["lineage"])
        lineage = published.release.embedded_lineage
        self.assertEqual(digest(lineage.model_dump(mode="json")), advanced["lineageChecksum"])
        self.assertEqual(lineage.runtime_image, document["spec"]["image"])
        key = "metadata/artifact-" + advanced["lineageChecksum"][7:] + ".json"
        self.assertEqual(state.client.list_objects_v2(Bucket=state.bucket, Prefix=key)["KeyCount"], 0)

    def test_folder_upload_plan_skips_verified_files(self):
        # Arrange
        state = self.arrange_folder(True)
        self.upload_selected_files(state)

        # Act
        response = state.http.post(state.base + "/folder-uploads", json=state.payload)

        # Assert
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["uploads"], [])

    def test_folder_replay_returns_original_published_release(self):
        # Arrange
        state = self.arrange_folder(True)
        self.upload_selected_files(state)
        previous = self.finalize_folder(state)

        # Act
        current = self.finalize_folder(state)

        # Assert
        self.assertEqual(current, previous)

    def test_folder_api_rejects_unvalidated_model_under_required_validation_policy(self):
        # Arrange
        state = self.arrange_folder(True, require_validation=True)

        # Act
        blocked = state.http.post(state.base + "/folder-uploads", json=state.payload)

        # Assert
        self.assertEqual(blocked.status_code, 409, blocked.text)
        self.assertIn("passing model test", blocked.text)

    def test_replay_rejects_replaced_production_file(self):
        # Arrange
        state = self.arrange_folder(True)
        self.upload_selected_files(state)
        previous = self.finalize_folder(state)
        repo = self.folder_release(state, previous)["spec"]["repository"]["uri"]
        path = next(iter(state.contents))
        state.client.put_object(Bucket=state.bucket, Key=urlsplit(repo).path.strip("/") + "/" + path,
                                Body=b"changed", ChecksumAlgorithm="SHA256")

        # Act
        conflict = state.http.post(state.base + "/folder-uploads", json=state.payload)

        # Assert
        self.assertEqual(conflict.status_code, 409, conflict.text)
        self.assertIn(path, conflict.json()["detail"])

    def test_uncaptured_folder_requests_model_selection(self):
        # Arrange
        state = self.arrange_handoff_folder()

        # Act
        choices = untested.choices(self.session, state.task.id)

        # Assert
        self.assertEqual(choices, ({}, "select_model"))

    def test_captured_folder_without_image_requests_build(self):
        # Arrange
        state = self.arrange_handoff_folder()
        self.capture_handoff(state)

        # Act
        choices = untested.choices(self.session, state.task.id)

        # Assert
        self.assertEqual(choices, ({}, "build_image"))

    def test_recapturing_same_folder_returns_saved_candidate(self):
        # Arrange
        state = self.arrange_handoff_folder()
        first = self.capture_handoff(state)

        # Act
        replay = self.capture_handoff(state)

        # Assert
        self.assertEqual(replay, first)

    def test_late_handoff_data_is_bound_to_the_selected_workspace_folder(self):
        # Arrange
        state = self.arrange_handoff_folder()
        candidate = self.capture_handoff(state)

        # Act
        options, missing = self.options_for(state)

        # Assert
        self.assertFalse(missing)
        selected = next(iter(options.values()))
        self.assertEqual(selected.candidate, candidate["candidate_digest"])
        self.assertEqual(selected.manifest.dataset.digest, state.updated.dataset.file.digest)
        self.assertEqual(selected.inputs.storage.prefix, state.prefix + "/repo")
        self.assertEqual(self.folder_bytes(state, selected.inputs.evaluation_keys["expected"]), b"answers")

    def test_prepare_first_then_validate_same_export_after_evaluation_arrives(self):
        # Arrange
        state = self.arrange_handoff_folder(defer_evaluation=True)
        self.capture_handoff(state)
        versions = state.model_versions()
        before, _ = self.options_for(state)
        # Act
        updated = state.update()
        candidate = self.capture_handoff(state)
        after, missing = self.options_for(state)
        # Assert
        self.assertFalse(before)
        self.assertFalse(missing)
        self.assertEqual(state.model_versions(), versions)
        selected = next(iter(after.values()))
        self.assertEqual(selected.candidate, candidate["candidate_digest"])
        self.assertEqual(selected.manifest.dataset.digest, updated.dataset.file.digest)

    def test_changed_answers_invalidate_the_previous_choice(self):
        # Arrange
        state = self.arrange_handoff_folder()
        self.capture_handoff(state)
        state.client.put_object(Bucket=state.bucket, Key="answers", Body=b"changed answers")
        state.update()

        # Act
        options, _ = self.options_for(state)

        # Assert
        self.assertFalse(options)

    def test_recapture_pins_new_evaluation_to_the_same_weight_versions(self):
        # Arrange
        state = self.arrange_handoff_folder()
        state.client.put_object(Bucket=state.bucket, Key=state.weight, Body=b"newer weight version")
        original_versions = state.model_versions()
        first = self.capture_handoff(state)
        previous, _ = self.options_for(state)
        selected = next(iter(previous.values()))
        state.client.put_object(Bucket=state.bucket, Key="answers", Body=b"changed answers")
        state.update()

        # Act
        second = self.capture_handoff(state)

        # Assert
        current, _ = self.options_for(state)
        refreshed = next(iter(current.values()))
        self.assertNotEqual(first, second)
        self.assertTrue(set(previous).isdisjoint(current))
        self.assertEqual(state.model_versions(), original_versions)
        self.assertTrue(refreshed.inputs.selected_objects)
        self.assertEqual(selected.inputs.plan.objects, refreshed.inputs.plan.objects)
        for obj in refreshed.inputs.plan.objects:
            self.assertIn((state.prefix + "/repo/" + obj.path, obj.version_id), original_versions)

    def test_download_reads_verified_export_after_weight_replacement(self):
        # Arrange
        state = self.arrange_handoff_folder()
        state.client.put_object(Bucket=state.bucket, Key=state.weight, Body=b"newer weight version")
        self.capture_handoff(state)
        options, _ = self.options_for(state)
        selected = next(iter(options.values()))
        reader = VersionedS3(state.client, state.bucket, selected.inputs.storage.prefix,
                              selected_objects=selected.inputs.selected_objects)
        directory = Path(self.enterContext(TemporaryDirectory()))
        weight_path = state.weight.removeprefix(state.prefix + "/repo/")

        # Act
        reader.download(selected.inputs.plan, directory, CaptureLimits())

        # Assert
        self.assertEqual((directory / weight_path).read_bytes(), (self.source / weight_path).read_bytes())

    def test_evaluation_without_runtime_offers_build(self):
        from app.services.candidate_validation.workspace import BUILD_IMAGE

        # Arrange
        state = self.arrange_handoff_folder()
        self.capture_handoff(state)
        missing_runtime = state.evaluation.model_copy(update={"image": None})
        state.binding.data["evaluations.json"] = "[" + missing_runtime.model_dump_json(by_alias=True) + "]"
        self.enterContext(patch("app.repositories.builds.validation_images", return_value=[]))

        # Act
        options, missing = self.options_for(state)

        # Assert
        self.assertFalse(options)
        self.assertEqual(missing, [BUILD_IMAGE])


    def test_publish_selects_tested_models_in_an_immutable_version(self):
        # Arrange
        case = self.arrange_publication()
        payload = self.upload_selection(case)

        # Act
        result = case.http.post(case.url, json=payload).json()

        # Assert
        link = urlsplit(result["release_link"])
        self.assertEqual(link.netloc, case.bucket)
        version = parse_qs(link.query)["versionId"][0]
        with case.client.get_object(Bucket=case.bucket, Key=link.path.lstrip("/"), VersionId=version)["Body"] as body:
            release = load_metadata(body.read()).document
        self.assertEqual(release.spec.image, case.reference.image)
        self.assertEqual(release.spec.models, case.manifest.startup.models)
        self.assertEqual(release.embedded_lineage.task_id, case.task.id)
        self.assertEqual(release.embedded_lineage.runtime_image, case.reference.image)

    def test_unversioned_destination_reopens_same_receipt(self):
        # Arrange
        case = self.arrange_publication(require_versions=False)
        payload = self.upload_selection(case)
        first = case.http.post(case.url, json=payload).json()

        # Act
        retry = case.http.post(case.url, json=payload)

        # Assert
        self.assertEqual(retry.json(), first)
        self.assertFalse(urlsplit(first["release_link"]).query)
        events = task_records.events(self.session, case.task.id, 10, 0)
        self.assertEqual([e.changes for e in events if e.action == "published"], [first])

    def test_stale_selection_is_rejected(self):
        # Arrange
        case = self.arrange_publication()
        selection = case.selection.model_copy(update={"identity": digest("stale")})

        # Act
        response = case.http.post(case.url, json=selection.model_dump(mode="json"))

        # Assert
        self.assertEqual(response.status_code, 409)

    def test_saved_candidate_is_transferred_without_workspace_files(self):
        # Arrange
        case = self.arrange_publication(untested=True, transfer=True)
        payload = case.selection.model_dump(mode="json")
        payload["transfer_from_candidate"] = True

        # Act
        response = case.http.post(case.url, json=payload)

        # Assert
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        release = self.metadata(case, result["version"])
        self.assertEqual(result["validation"], "not_tested")
        prefix = urlsplit(release["spec"]["repository"]["uri"]).path.strip("/")
        with case.client.get_object(Bucket=case.bucket, Key=prefix + "/iris/1/model.onnx")["Body"] as stream:
            self.assertEqual(stream.read(), (self.source / "iris/1/model.onnx").read_bytes())

    def test_production_receives_direct_release_and_credentials(self):
        # Arrange
        case = self.arrange_publication(untested=True)
        result = case.http.post(case.url, json=self.upload_selection(case)).json()
        target = self.metadata(case, f"target-task-{case.task.id.hex}.json")
        receipt = self.metadata(case, "receipt-" + digest(target)[7:] + ".json")
        release = ServingRelease.model_validate(self.metadata(case, result["version"]))
        promoted = MaterializationPlan.model_validate(self.metadata(case, receipt["published_plan"]))
        location = urlsplit(release.spec.repository.uri)
        binding = case.defaults.storage.model_copy(
            update={"bucket": location.netloc, "prefix": location.path.strip("/")}
        )

        # Act
        documents = manifests(release, promoted, None, binding, name="iris", namespace="serving",
                              limits=CaptureLimits())

        # Assert
        pod, = documents
        self.assertEqual(target["spec"]["credentials"], {"modelStorage": "prod-reader", "imageRegistry": "prod-images"})
        self.assertFalse(pod["spec"].get("initContainers"))
        self.assertEqual([c["image"] for c in pod["spec"]["containers"]], [case.reference.image])
        self.assertIn("--model-repository=" + release.spec.repository.uri.rstrip("/"),
                      pod["spec"]["containers"][0]["args"])
        self.assertEqual(release.spec.resources_per_replica, case.reference.startup.resources_per_replica)
        self.check_production_binding(release, target, case.bucket)

    def test_workspace_release_id_includes_submitted_default_resources(self):
        case = self.arrange_publication(untested=True)
        defaults = case.reference.startup.resources_per_replica
        case.selection = case.selection.model_copy(update={"serving_resources": defaults})
        payload = self.upload_selection(case)

        response = case.http.post(case.url, json=payload)
        response.raise_for_status()

        release = self.metadata(case, response.json()["version"])
        selection = digest([payload["identity"], release["spec"]["resourcesPerReplica"]])
        name = release["metadata"]["name"]
        fingerprint = digest([str(case.task.id), selection, payload["destination_revision"], name])
        self.assertEqual(release["advanced"]["releaseId"], "r-" + fingerprint[7:47])

    def test_replacement_points_to_the_previous_origin(self):
        # Arrange
        from app.services.candidate_validation.workspace import overview
        case = self.arrange_publication(untested=True)
        result = case.http.post(case.url, json=self.upload_selection(case)).json()
        original = ServingRelease.model_validate(self.metadata(case, result["version"]))
        image = case.reference.image.split("@")[0] + "@" + digest("new-serving-image")
        self.enterContext(patch("app.repositories.builds.validation_images", return_value=[image]))
        identity = overview(self.session, case.claims, case.task.id)["untestedChoices"][0]["identity"]
        selection = case.selection.model_copy(update={"identity": identity})

        # Act
        replacement = case.http.post(case.url, json=selection.model_dump(mode="json")).json()

        # Assert
        updated = ServingRelease.model_validate(self.metadata(case, replacement["version"]))
        self.assertEqual(updated.embedded_lineage.replaces_release, original.embedded_lineage.origin)
        self.assertEqual(updated.embedded_lineage.task_id, case.task.id)
        self.assertEqual(updated.embedded_lineage.candidate.installation_id, "fixture-dev")

    def test_endpoint_rename_keeps_the_prior_release_in_lineage(self):
        # Arrange
        from app.schemas.publish_destinations import DestinationInput
        from app.services import publish_destinations
        case = self.arrange_publication(untested=True)
        result = case.http.post(case.url, json=self.upload_selection(case)).json()
        original = ServingRelease.model_validate(self.metadata(case, result["version"]))
        saved = publish_destinations.publication_plan(self.session, case.claims, case.task.id).destination
        data = DestinationInput.model_validate({
            **saved.model_dump(by_alias=True, exclude={"id", "pointer_name"}), "target_name": "iris-renamed",
        })
        with patch.object(publish_destinations.connections, "check_s3"):
            publish_destinations.save(self.session, self.admin, data, saved.id)
        preview = publish_destinations.preview_destination(self.session, case.claims, case.task.id, saved.id)
        payload = case.selection.model_dump(mode="json", by_alias=True)
        payload["destination_revision"] = preview.destination_revision

        # Act
        result = case.http.post(case.url, json=payload)

        # Assert
        result.raise_for_status()
        release = self.metadata(case, result.json()["version"])
        self.assertEqual(release["metadata"]["endpointName"], "iris-renamed")
        updated = ServingRelease.model_validate(release)
        self.assertEqual(updated.embedded_lineage.replaces_release, original.embedded_lineage.origin)

    def test_policy_change_blocks_untested_retry(self):
        # Arrange
        from app.schemas.preparation_settings import PreparationLimits
        from app.services import preparation_settings
        case = self.arrange_publication(untested=True)
        payload = self.upload_selection(case)
        case.http.post(case.url, json=payload).raise_for_status()
        preparation_settings.update(self.session, self.admin, PreparationLimits(require_model_validation=True))

        # Act
        response = case.http.post(case.url, json=payload)

        # Assert
        self.assertEqual(response.status_code, 409)
        self.assertIn("passing model test", response.text)

    def test_workspace_git_publish_returns_the_pushed_commit_and_release_file(self):
        # Arrange
        case = self.arrange_publication(git=True)
        payload = self.upload_selection(case)

        # Act
        result = case.http.post(case.url, json=payload).json()

        # Assert
        remote = self.root / "remote.git"
        commit = run_git("--git-dir", str(remote), "rev-parse", "main").decode().strip()
        filename = result["version"]
        self.assertEqual(result["release_link"], f"https://git.example.test/team/releases/-/blob/{commit}/{filename}")
        self.assertIn("http.https://git.example.test/team/releases.git.extraHeader", case.headers)
        release = run_git("--git-dir", str(remote), "show", f"{commit}:{filename}")
        self.assertEqual(load_metadata(release).document.spec.image, case.reference.image)

    def test_validated_workspace_direct_upload_keeps_one_weight_version(self):
        # Arrange
        content = b"a" * (5 * 1024**2) + b"last part"
        (self.source / "iris/1/model.onnx").write_bytes(content)
        case = self.arrange_publication()
        payload = self.upload_selection(case)

        # Act
        result = case.http.post(case.url, json=payload).json()

        # Assert
        release = self.metadata(case, result["version"])
        prefix = urlsplit(release["spec"]["repository"]["uri"]).path.strip("/")
        key = prefix + "/iris/1/model.onnx"
        versions = case.client.list_object_versions(Bucket=case.bucket, Prefix=key)["Versions"]
        self.assertEqual(len(versions), 1)
        with case.client.get_object(Bucket=case.bucket, Key=key)["Body"] as body:
            self.assertEqual(body.read(), content)

    def check_production_binding(self, release, target, bucket):
        # The receiving installation owns its database, profiles, and target policy.
        production = test_local_bindings.BindingEnvironment()
        production.initialize(self.addCleanup)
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
