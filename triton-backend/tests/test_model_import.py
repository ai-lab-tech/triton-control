"""Fresh production database, real production middleware and provider fixtures."""

import hashlib
import json
import os
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.core import installation_policy
from app.core.security import get_claims
from app.db.database import get_session
from app.db.entities import ImportBindingEntity, UserEntity
from app.exceptions import ConflictError, ForbiddenError
from app.main import app
from app.services import production_rollout as rollout
from app.services.import_bindings import resolve
from app.services.model_import import verify_image
from app.services.publication.service import publish
from tests import test_publication, test_release_reader_git
from tests.test_rollout_minikube import entry, template

ENDPOINT = os.getenv("CANDIDATE_IMPORT_TEST_S3_ENDPOINT", "")
SOURCE = {"target": "production", "metadata": "releases"}
LINK = "s3://release-bucket/metadata/release-toy.r1.json"


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(installation_policy, "mode", return_value="production"))
        self.enterContext(patch.dict(os.environ, S3_SECRET_ENCRYPTION_KEY="disposable"))
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        SQLModel.metadata.create_all(engine)
        self.session = self.enterContext(Session(engine))
        for uid, role in enumerate(["admin", "member", "viewer", "member"], 1):
            self.session.add(UserEntity(id=uid, name=role, role=role, email=f"{uid}@example.org"))
        self.session.commit()
        self.uid = 1
        self.enterContext(patch.dict(app.dependency_overrides, {
            get_session: lambda: self.session, get_claims: lambda: {"email": f"{self.uid}@example.org"},
        }))
        self.api = TestClient(app)
        self.addCleanup(self.api.close)
        self.binding = dict(name="releases", provider="s3", endpoint="https://s3.example.org",
                            target="production", bucket="release-bucket", users=[2, 3],
                            username="fixture", password="secret-token")

    def save(self, data):
        response = self.api.put("/api/models/bindings", json=data)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("secret-token", response.text)

    def test_rollout_binds_live_generation_predecessor_reviewer_and_breaking_acknowledgement(self):
        active, candidate = entry(2), entry(3)
        self.session.add_all([active, candidate, entry(5)])
        self.session.commit()
        api = MagicMock()
        current = api.read_namespaced_deployment.return_value
        current.metadata.annotations = {rollout.CURRENT: active.digest, rollout.TARGET: "iris"}
        current.metadata.uid = "live"
        current.metadata.generation = current.status.observed_generation = 1
        current.spec.paused = False
        current.spec.replicas = current.status.replicas = 1
        current.status.updated_replicas = current.status.available_replicas = 1
        current.spec.template.metadata.labels = {"app": "iris"}
        api.patch_namespaced_deployment.return_value = current
        config = rollout.Endpoint.model_construct(namespace="production", deployment="iris")
        self.enterContext(patch.object(rollout, "endpoint", return_value=config))
        self.enterContext(patch.object(rollout.kubernetes_client, "api_client"))
        self.enterContext(patch("kubernetes.client.AppsV1Api", return_value=api))
        self.enterContext(patch.object(rollout, "render", return_value=template(3)))
        request = {"target": "iris", "digest": candidate.digest}
        review = "/api/models/review"
        approve = "/api/models/approve"
        self.uid = 2
        self.assertEqual(self.api.post(review, json=request).status_code, 403)
        self.uid = 1
        self.assertEqual(self.api.post(review, json={**request, "digest": entry(5).digest}).status_code, 409)
        result = self.api.post(review, json=request)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(result.json()["breaking"])
        approval = {**request, "approve": True, "review": result.json()["review"]}
        self.assertEqual(self.api.post(approve, json=approval).status_code, 409)
        approval["accept_breaking_change"] = True
        current.metadata.generation = current.status.observed_generation = 2
        self.assertEqual(self.api.post(approve, json=approval).status_code, 409)
        api.patch_namespaced_deployment.assert_not_called()
        approval["review"] = self.api.post(review, json=request).json()["review"]
        self.assertEqual(self.api.post(approve, json=approval).status_code, 200)
        api.patch_namespaced_deployment.assert_called_once()

    def test_member_profiles_follow_target_grants(self):
        # Arrange
        self.save({**self.binding, "users": [2, 4]})
        files = {**self.binding, "name": "files", "bucket": "model-bucket", "storage_only": True, "users": []}
        self.uid = 2
        self.save(files)

        # Act
        self.uid = 4
        catalog = self.api.get("/api/models")
        shared = next(p for p in catalog.json()["bindings"] if p["name"] == "files")

        # Assert
        self.assertTrue(shared["share_target"])
        self.assertFalse(shared["editable"])
        self.assertNotIn("secret-token", catalog.text)
        self.assertNotIn("owner", shared)
        self.assertEqual(self.api.put("/api/models/bindings", json={**files, "revision": 1}).status_code, 403)
        self.assertEqual(self.api.put("/api/models/bindings", json={**files, "target": "other"}).status_code, 403)

        # Revoking the grant also removes the creator's access to shared profiles.
        self.uid = 1
        self.save({**self.binding, "revision": 1, "users": []})
        for self.uid in (2, 4):
            self.assertEqual(self.api.get("/api/models").json()["bindings"], [])
            self.assertEqual(self.api.put("/api/models/bindings", json={**files, "name": "new"}).status_code, 403)

    @unittest.skipUnless(ENDPOINT.startswith("https://"), "requires disposable private TLS S3")
    def test_auto_profiles_distinguish_buckets_at_one_endpoint(self):
        # Arrange
        publication = test_publication.PublicationTest()
        self.addCleanup(publication.doCleanups)
        publication.setUp()
        publication.run_publish()
        client = publication.client
        for obj in client.list_objects_v2(Bucket=publication.destination, Prefix="metadata/")["Contents"]:
            client.copy_object(Bucket=publication.source, Key=obj["Key"],
                               CopySource={"Bucket": publication.destination, "Key": obj["Key"]})
        profile = {**self.binding, "endpoint": ENDPOINT, "bucket": publication.source, "users": [2, 4],
                   "ca": Path(os.environ["AWS_CA_BUNDLE"]).read_text() if os.getenv("AWS_CA_BUNDLE") else "",
                   "username": "candidate_test", "password": "candidate_test_password"}
        self.save(profile)
        request = {**SOURCE, "link": LINK.replace("release-bucket", publication.source)}
        url = "/api/models/test?auto_profiles=true"

        # Act
        with patch("app.services.model_import.verify_image"):
            self.uid = 2
            missing = self.api.post(url, json=request)
            self.save({**profile, "name": "files", "storage_only": True, "users": [],
                       "bucket": publication.destination})
            self.uid = 4
            ready = self.api.post(url, json=request)

        # Assert
        self.assertEqual(missing.status_code, 200, missing.text)
        self.assertEqual(missing.json()["needs"], ["storage"])
        self.assertEqual(ready.status_code, 200, ready.text)
        self.assertEqual(ready.json()["errors"], {})
        self.assertEqual(ready.json()["entry"]["storage"], "files")

    def test_scoped_roles_and_rotation(self):
        self.save(self.binding)
        row = self.session.get(ImportBindingEntity, ("production", "releases"))
        self.assertNotIn("secret-token", row.secret_enc)
        self.assertNotIn("secret-token", self.api.get("/api/models").text)
        for self.uid in (2, 3, 4):
            self.assertEqual(self.api.put("/api/models/bindings", json=self.binding).status_code, 403)
            for path in ("test", "import"):
                response = self.api.post("/api/models/" + path, json={
                    **SOURCE, "target": "other" if self.uid == 2 else "production",
                    "link": LINK, "expected_hash": "sha256:" + "a" * 64,
                })
                self.assertEqual(response.status_code, 403)
        self.uid = 1
        self.save({**self.binding, "revision": 1, "password": "replacement", "users": []})
        self.uid = 2
        self.assertEqual(self.api.post("/api/models/browse", json=SOURCE).status_code, 403)
        with patch.object(installation_policy, "mode", return_value="development"):
            self.assertEqual(self.api.get("/api/models").status_code, 403)

    def test_credential_in_url_and_out_of_scope_link_are_rejected(self):
        invalid = {**self.binding, "endpoint": "https://secret-token@s3.example.org"}
        response = self.api.put("/api/models/bindings", json=invalid)
        self.assertEqual(response.status_code, 422)
        self.assertNotIn("secret-token", response.text)
        bad_ca = self.api.put("/api/models/bindings", json={**self.binding, "ca": "invalid certificate"})
        self.assertEqual(bad_ca.status_code, 400)
        self.save({**self.binding, "prefix": "allowed"})
        self.assertEqual(self.api.post("/api/models/test", json={**SOURCE, "link": LINK}).status_code, 403)

    def registry_fixture(self):
        manifest = b'{"schemaVersion":2}'
        image = "registry.example.org/org/iris@sha256:" + hashlib.sha256(manifest).hexdigest()
        self.save(dict(name="pull", provider="registry", endpoint="https://registry.example.org",
                       prefix="org", target="production", username="reader", password="token"))
        binding = resolve(self.session.get(ImportBindingEntity, ("production", "pull")))
        factory = self.enterContext(patch("app.services.model_import.httpx.Client"))
        return image, binding, manifest, factory.return_value.__enter__.return_value.get

    def test_pull_challenge_requests_only_the_selected_repository(self):
        # Arrange
        image, binding, manifest, get = self.registry_fixture()
        request = httpx.Request("GET", "https://registry.example.org/")
        get.side_effect = [
            httpx.Response(401, headers={"WWW-Authenticate": 'Bearer realm="https://registry.example.org/token"'}),
            httpx.Response(200, json={"token": "short-lived"}, request=request),
            httpx.Response(200, content=manifest, request=request),
        ]

        # Act
        verify_image(image, binding)

        # Assert
        self.assertEqual(get.call_args_list[1].kwargs["params"]["scope"], "repository:org/iris:pull")
        self.assertEqual(get.call_args.kwargs["headers"]["Authorization"], "Bearer short-lived")

    def test_registry_rejects_changed_manifest(self):
        # Arrange
        image, binding, _, get = self.registry_fixture()
        request = httpx.Request("GET", "https://registry.example.org/")
        get.return_value = httpx.Response(200, content=b"changed", request=request)

        # Act
        with self.assertRaises(ConflictError) as caught:
            verify_image(image, binding)

        # Assert
        self.assertIn("digest", caught.exception.detail)

    def test_registry_rejects_external_token_issuer(self):
        # Arrange
        image, binding, _, get = self.registry_fixture()
        get.return_value = httpx.Response(401, headers={"WWW-Authenticate": 'Bearer realm="https://other.example.org"'})

        # Act
        with self.assertRaises(ForbiddenError):
            verify_image(image, binding)

        # Assert
        get.assert_called_once()

    def test_registry_checks_repository_scope_before_sending_credentials(self):
        # Arrange
        image, binding, _, get = self.registry_fixture()

        # Act
        with self.assertRaises(ForbiddenError):
            verify_image(image.replace("org/iris", "other/iris"), binding)

        # Assert
        get.assert_not_called()

    def test_storage_only_grant_cannot_browse_metadata(self):
        self.save({**self.binding, "storage_only": True})
        self.uid = 2
        self.assertEqual(self.api.post("/api/models/browse", json=SOURCE).status_code, 403)
        self.assertEqual(self.api.post("/api/models/test", json={**SOURCE, "link": LINK}).status_code, 403)

    @unittest.skipUnless(ENDPOINT.startswith("https://"), "requires disposable private TLS S3")
    def test_changed_validation_artifact_blocks_preview_even_with_intact_archive(self):
        # Arrange
        publication = test_publication.PublicationTest()
        self.addCleanup(publication.doCleanups)
        publication.setUp()
        publication.run_publish()
        self.save({**self.binding, "endpoint": ENDPOINT, "bucket": publication.destination,
                   "ca": Path(os.environ["AWS_CA_BUNDLE"]).read_text() if os.getenv("AWS_CA_BUNDLE") else "",
                   "username": "candidate_test", "password": "candidate_test_password"})
        release = json.loads(publication.get("metadata/release-toy.r1.json"))
        key = "metadata/" + release["spec"]["validation"]["uri"]
        publication.client.put_object(Bucket=publication.destination, Key=key, Body=b"changed")
        request = {**SOURCE, "link": LINK.replace("release-bucket", publication.destination)}

        # Act
        response = self.api.post("/api/models/test", json=request)

        # Assert
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("artifact hash", response.json()["detail"])

    @unittest.skipUnless(ENDPOINT.startswith("https://"), "requires disposable private TLS S3")
    def test_untested_release_and_changed_live_model(self):
        publication = test_publication.PublicationTest()
        self.addCleanup(publication.doCleanups)
        publication.setUp()
        release = json.loads((publication.root / "release.json").read_bytes())
        release["spec"]["validation"] = {"status": "not_tested"}
        publication.write("release", release)
        publication.point_target()
        publish(publication.root, publication.store, publication.client, publication.destination, "published",
                test_publication.LIMITS, None, allow_untested=True)
        self.save({**self.binding, "endpoint": ENDPOINT, "bucket": publication.destination,
                   "ca": Path(os.environ["AWS_CA_BUNDLE"]).read_text() if os.getenv("AWS_CA_BUNDLE") else "",
                   "username": "candidate_test", "password": "candidate_test_password"})
        self.uid = 2
        request = {**SOURCE, "link": LINK.replace("release-bucket", publication.destination)}
        preview = self.api.post("/api/models/test", json=request)
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(preview.json()["entry"]["validation"], "not_tested")
        self.assertEqual(set(preview.json()["errors"]), {"registry"})
        contents = publication.client.list_objects_v2(Bucket=publication.destination, Prefix="published/")
        key = contents["Contents"][0]["Key"]
        publication.client.put_object(Bucket=publication.destination, Key=key, Body=b"changed")
        retry = self.api.post("/api/models/test", json=request)
        self.assertIn("hash", retry.json()["errors"]["storage"])
        request.update(expected_hash=preview.json()["entry"]["object"]["content_hash"])
        self.assertEqual(self.api.post("/api/models/import", json=request).status_code, 409)
        self.assertEqual(self.api.get("/api/models").json()["entries"], [])

    @unittest.skipUnless(ENDPOINT.startswith("https://"), "requires disposable private TLS S3")
    def test_private_s3_and_git(self):
        publication = test_publication.PublicationTest()
        self.addCleanup(publication.doCleanups)
        publication.setUp()
        publication.run_publish()
        git = test_release_reader_git.PrivateGitTests()
        self.addCleanup(git.doCleanups)
        git.setUp()
        root = git.release.parent.parent
        for obj in publication.client.list_objects_v2(Bucket=publication.destination, Prefix="metadata/")["Contents"]:
            (root / Path(obj["Key"]).name).write_bytes(publication.get(obj["Key"]))
        git.git("add", ".")
        git.git("commit", "-m", "Published version")
        self.save({**self.binding, "endpoint": ENDPOINT, "bucket": publication.destination,
                   "ca": Path(os.environ["AWS_CA_BUNDLE"]).read_text() if os.getenv("AWS_CA_BUNDLE") else "",
                   "username": "candidate_test", "password": "candidate_test_password"})
        self.save(dict(name="git", target="production", provider="git", endpoint=git.binding.scope["repository"] + "/",
                       username="fixture", password="reader-token", users=[2]))
        self.save(dict(name="pull", target="production", provider="registry",
                       endpoint="https://registry.example.invalid", prefix="synthetic", username="reader",
                       password="pull-token", users=[2]))
        self.uid = 2
        for name in ("git", "releases"):
            source = {**SOURCE, "metadata": name}
            listing = self.api.post("/api/models/browse", json=source)
            self.assertEqual(listing.status_code, 200, listing.text)
            link = next(url for url in listing.json() if url.endswith("/release-toy.r1.json"))
            if name == "git":
                self.assertIn("/metadata/blob/", link)
            request = {**source, "link": link, "registry": "pull"}
            if name == "git":
                request["storage"] = "releases"
            with patch("app.services.model_import.verify_image") as image:
                result = self.api.post("/api/models/test", json=request)
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(result.json()["errors"], {})
                self.assertEqual(image.call_args.args[1].password.get_secret_value(), "pull-token")
                entry = result.json()["entry"]
                self.assertEqual(entry["validation"], "passed")
                self.assertTrue(entry["commit"] if name == "git" else entry["object"]["version_id"])
                request.update(link=entry["link"], expected_hash="sha256:" + "0" * 64)
                self.assertEqual(self.api.post("/api/models/import", json=request).status_code, 409)
                request.update(expected_hash=entry["object"]["content_hash"])
                response = self.api.post("/api/models/import", json=request)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["reused"], name == "releases")
        self.uid = 3
        self.assertEqual(len(self.api.get("/api/models").json()["entries"]), 1)
        self.uid = 4
        self.assertEqual(self.api.get("/api/models").json()["entries"], [])
