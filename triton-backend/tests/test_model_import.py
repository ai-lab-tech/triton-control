"""Fresh production database, real production middleware and provider fixtures."""

import hashlib
import json
import os
import ssl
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
from tests.rollout_fixtures import entry, template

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
            get_session: lambda: self.session, get_claims: lambda: {
                "email": f"{self.uid}@example.org", "role": {1: "admin", 3: "viewer"}.get(self.uid, "member"),
            },
        }))
        self.api = TestClient(app)
        self.addCleanup(self.api.close)
        self.binding = dict(name="releases", provider="s3", endpoint="https://s3.example.org",
                            target="production", bucket="release-bucket",
                            username="fixture", password="secret-token")

    def save(self, data):
        response = self.api.put("/api/models/bindings", json=data)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("secret-token", response.text)

    def create_use_case(self, name="iris", members=(2, 4)):
        response = self.api.post("/api/access-groups", json={
            "name": name.title(), "use_case": name, "user_ids": list(members),
        })
        self.assertEqual(response.status_code, 201, response.text)
        self.group = response.json()

    def arrange_rollout(self):
        self.create_use_case()
        self.save({**self.binding, "target": "iris"})
        self.uid = 4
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
        current.spec.template.spec.containers = []
        current.spec.template.spec.attribute_map = {}
        api.patch_namespaced_deployment.return_value = current
        config = rollout.Endpoint.model_construct(namespace="production", deployment="iris")
        self.enterContext(patch.object(rollout, "endpoint", return_value=config))
        self.enterContext(patch.object(rollout.kubernetes_client, "api_client"))
        self.enterContext(patch.object(rollout, "AppsV1Api", return_value=api))
        self.enterContext(patch.object(rollout, "render", return_value=template(3)))
        request = {"target": "iris", "digest": candidate.digest}
        return api, current, request

    def test_rollout_rejects_importer_even_as_admin(self):
        # Arrange
        api, _, request = self.arrange_rollout()
        self.uid = 1
        self.session.get(type(entry(3)), ("iris", request["digest"])).actor_id = 1
        self.session.commit()

        # Act
        response = self.api.post("/api/models/review", json=request)

        # Assert
        self.assertEqual(response.status_code, 403)
        api.patch_namespaced_deployment.assert_not_called()

    def test_rollout_rejects_missing_intermediate_release(self):
        # Arrange
        api, _, request = self.arrange_rollout()

        # Act
        result = self.api.post("/api/models/review", json={**request, "digest": entry(5).digest})

        # Assert
        self.assertEqual(result.status_code, 409)
        api.patch_namespaced_deployment.assert_not_called()

    def arrange_approval(self):
        api, current, request = self.arrange_rollout()
        result = self.api.post("/api/models/review", json=request)
        result.raise_for_status()
        return api, current, {**request, "approve": True, "review": result.json()["review"]}

    def test_only_another_member_of_the_group_can_review_and_approve(self):
        # Arrange
        api, _, approval = self.arrange_approval()
        request = {key: approval[key] for key in ("target", "digest")}
        for self.uid in (1, 2, 3):
            for action, payload in (("review", request), ("approve", approval)):
                with self.subTest(uid=self.uid, action=action):
                    # Act
                    result = self.api.post("/api/models/" + action, json=payload)

                    # Assert
                    self.assertEqual(result.status_code, 403)
                    api.patch_namespaced_deployment.assert_not_called()

    def test_revoked_member_cannot_approve_with_a_previous_review(self):
        # Arrange
        api, _, approval = self.arrange_approval()
        self.uid = 1
        self.api.put("/api/access-groups/" + self.group["id"], json={**self.group, "user_ids": [2]}).raise_for_status()
        self.uid = 4

        # Act
        result = self.api.post("/api/models/approve", json={**approval, "accept_breaking_change": True})

        # Assert
        self.assertEqual(result.status_code, 403)
        api.patch_namespaced_deployment.assert_not_called()

    def test_rollout_requires_break_consent(self):
        # Arrange
        api, _, approval = self.arrange_approval()

        # Act
        result = self.api.post("/api/models/approve", json=approval)

        # Assert
        self.assertEqual(result.status_code, 409)
        api.patch_namespaced_deployment.assert_not_called()

    def test_rollout_rejects_stale_review(self):
        # Arrange
        api, current, approval = self.arrange_approval()
        current.metadata.generation = current.status.observed_generation = 2

        # Act
        result = self.api.post("/api/models/approve", json={**approval, "accept_breaking_change": True})

        # Assert
        self.assertEqual(result.status_code, 409)
        api.patch_namespaced_deployment.assert_not_called()

    def test_rollout_accepts_independent_approval(self):
        # Arrange
        api, _, approval = self.arrange_approval()

        # Act
        result = self.api.post("/api/models/approve", json={**approval, "accept_breaking_change": True})

        # Assert
        self.assertEqual(result.status_code, 200, result.text)
        api.patch_namespaced_deployment.assert_called_once()

    def test_rollout_reports_denied_patch(self):
        # Arrange
        api, _, approval = self.arrange_approval()
        api.patch_namespaced_deployment.side_effect = rollout.ApiException(status=403)

        # Act
        with self.assertLogs(rollout.logger, level="WARNING") as logs:
            result = self.api.post("/api/models/approve", json={**approval, "accept_breaking_change": True})

        # Assert
        self.assertEqual(result.status_code, 403)
        detail = result.json()["detail"]
        self.assertIn("RBAC", detail)
        self.assertIn(detail.split("Reference ")[1].rstrip("."), logs.output[0])

    def shared_files(self):
        self.create_use_case("production")
        self.save(self.binding)
        files = {**self.binding, "name": "files", "bucket": "model-bucket", "storage_only": True, "users": []}
        self.uid = 2
        self.save(files)
        self.uid = 4
        return files

    def _share_group_profiles(self):
        self.create_use_case()
        shared = {**self.binding, "target": "iris", "share_target": True, "users": []}
        self.save(shared)
        self.save({**shared, "name": "git", "provider": "git", "bucket": "",
                   "endpoint": "https://git.example.org/team/models.git"})
        self.save({**shared, "name": "private", "share_target": False})

    def test_group_member_sees_shared_git_and_s3_profiles(self):
        # Arrange
        self._share_group_profiles()
        self.uid = 2

        # Act
        catalog = self.api.get("/api/models")
        self.assertEqual(catalog.status_code, 200, catalog.text)
        # Assert
        self.assertCountEqual([row["provider"] for row in catalog.json()["bindings"]], ["git", "s3"])
        self.assertNotIn("secret-token", catalog.text)

    def _profiles_with_legacy_user(self):
        self.create_use_case("production")
        self.save(self.binding)
        self.uid = 2
        self.save({**self.binding, "name": "git", "provider": "git", "bucket": "",
                   "endpoint": "https://git.example.org/team/models.git"})
        row = self.session.get(ImportBindingEntity, ("production", "releases"))
        row.scope = {**row.scope, "users": [2]}
        self.session.commit()

    def test_new_git_and_s3_profiles_follow_membership_not_legacy_users(self):
        # Arrange
        self._profiles_with_legacy_user()
        self.uid = 4

        # Act
        profiles = self.api.get("/api/models").json()["bindings"]

        # Assert
        self.assertCountEqual([p["provider"] for p in profiles], ["git", "s3"])
        self.assertFalse(any(p["editable"] for p in profiles))

    def test_legacy_user_cannot_browse_after_removal(self):
        # Arrange
        self._profiles_with_legacy_user()
        self.uid = 1
        self.api.put(f"/api/access-groups/{self.group['id']}", json={**self.group, "user_ids": [4]}).raise_for_status()
        self.uid = 2

        # Act
        bindings = self.api.get("/api/models").json()["bindings"]
        browse = self.api.post("/api/models/browse", json=SOURCE)

        # Assert
        self.assertEqual(bindings, [])
        self.assertEqual(browse.status_code, 403)

    def test_admin_cannot_share_profiles_with_individuals(self):
        # Arrange
        self.create_use_case("production")

        # Act
        response = self.api.put("/api/models/bindings", json={**self.binding, "users": [4]})

        # Assert
        self.assertEqual(response.status_code, 400)

    def _restricted_profile(self):
        self.create_use_case("production")
        self.save({**self.binding, "share_target": False})
        return {k: v for k, v in self.binding.items() if k not in {"username", "password"}}

    def test_edit_preserves_restricted_credentials(self):
        # Arrange
        edit = self._restricted_profile()

        # Act
        self.save({**edit, "revision": 1})
        self.uid = 2
        profiles = self.api.get("/api/models").json()["bindings"]

        # Assert
        self.assertEqual(profiles, [])

    def test_only_explicit_group_sharing_publishes_existing_restricted_credentials(self):
        # Arrange
        edit = self._restricted_profile()
        self.save({**edit, "revision": 1})

        # Act
        self.save({**edit, "revision": 2, "share_target": True})
        self.uid = 2
        profiles = self.api.get("/api/models").json()["bindings"]
        self.uid = 3
        viewer_profiles = self.api.get("/api/models").json()["bindings"]

        # Assert
        self.assertEqual([p["name"] for p in profiles], ["releases"])
        self.assertFalse(profiles[0]["editable"])
        self.assertEqual(viewer_profiles, [])

    def test_removed_group_member_loses_shared_profiles(self):
        # Arrange
        self._share_group_profiles()

        # Act
        update = self.api.put(f"/api/access-groups/{self.group['id']}", json={**self.group, "user_ids": [4]})
        # Assert
        self.assertEqual(update.status_code, 200, update.text)
        self.uid = 2
        self.assertEqual(self.api.get("/api/models").json()["bindings"], [])

    def test_member_profiles_follow_target_grants(self):
        # Arrange
        self.shared_files()

        # Act
        catalog = self.api.get("/api/models")
        shared = next(p for p in catalog.json()["bindings"] if p["name"] == "files")

        # Assert
        self.assertTrue(shared["share_target"])
        self.assertFalse(shared["editable"])
        self.assertNotIn("secret-token", catalog.text)
        self.assertNotIn("owner", shared)

    def test_member_cannot_edit_another_members_profile(self):
        # Arrange
        files = self.shared_files()

        # Act
        result = self.api.put("/api/models/bindings", json={**files, "revision": 1})

        # Assert
        self.assertEqual(result.status_code, 403)

    def test_member_cannot_create_profile_outside_grant(self):
        # Arrange
        files = self.shared_files()

        # Act
        result = self.api.put("/api/models/bindings", json={**files, "target": "other"})

        # Assert
        self.assertEqual(result.status_code, 403)

    def revoke_access(self):
        files = self.shared_files()
        self.uid = 1
        response = self.api.put(f"/api/access-groups/{self.group['id']}", json={**self.group, "user_ids": []})
        response.raise_for_status()
        return files

    def test_revocation_hides_shared_profiles_even_from_creator(self):
        # Arrange
        self.revoke_access()
        for self.uid in (2, 4):
            with self.subTest(user=self.uid):
                # Act
                catalog = self.api.get("/api/models")

                # Assert
                self.assertEqual(catalog.json()["bindings"], [])

    def test_revocation_blocks_new_profiles(self):
        # Arrange
        files = self.revoke_access()
        for self.uid in (2, 4):
            with self.subTest(user=self.uid):
                # Act
                result = self.api.put("/api/models/bindings", json={**files, "name": "new"})

                # Assert
                self.assertEqual(result.status_code, 403)

    def separate_storage(self):
        publication = test_publication.PublicationTest()
        self.addCleanup(publication.doCleanups)
        publication.setUp()
        publication.run_publish()
        client = publication.client
        for obj in client.list_objects_v2(Bucket=publication.destination, Prefix="metadata/")["Contents"]:
            client.copy_object(Bucket=publication.source, Key=obj["Key"],
                               CopySource={"Bucket": publication.destination, "Key": obj["Key"]})
        profile = {**self.binding, "endpoint": ENDPOINT, "bucket": publication.source,
                   "ca": Path(os.environ["AWS_CA_BUNDLE"]).read_text() if os.getenv("AWS_CA_BUNDLE") else "",
                   "username": "candidate_test", "password": "candidate_test_password"}
        self.create_use_case("production")
        self.save(profile)
        request = {**SOURCE, "link": LINK.replace("release-bucket", publication.source)}
        self.enterContext(patch("app.services.model_import.verify_image"))
        self.uid = 2
        return request, {**profile, "name": "files", "storage_only": True, "users": [],
                         "bucket": publication.destination}

    @unittest.skipUnless(ENDPOINT.startswith("https://"), "requires disposable private TLS S3")
    def test_browse_and_preview_s3_metadata_without_git(self):
        # Arrange
        request, _ = self.separate_storage()

        # Act
        listing = self.api.post("/api/models/browse", json=SOURCE)
        link, = listing.json()
        preview = self.api.post("/api/models/test?auto_profiles=true", json={**SOURCE, "link": link})

        # Assert
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertEqual(link, request["link"])
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertTrue(preview.json()["entry"]["object"]["version_id"])
        self.assertEqual(preview.json()["needs"], ["storage"])

    @unittest.skipUnless(ENDPOINT.startswith("https://"), "requires disposable private TLS S3")
    def test_auto_profiles_require_access_to_the_storage_bucket(self):
        # Arrange
        request, _ = self.separate_storage()

        # Act
        missing = self.api.post("/api/models/test?auto_profiles=true", json=request)

        # Assert
        self.assertEqual(missing.status_code, 200, missing.text)
        self.assertEqual(missing.json()["needs"], ["storage"])

    @unittest.skipUnless(ENDPOINT.startswith("https://"), "requires disposable private TLS S3")
    def test_auto_profiles_distinguish_buckets_at_one_endpoint(self):
        # Arrange
        request, storage = self.separate_storage()
        self.save(storage)
        self.uid = 4

        # Act
        ready = self.api.post("/api/models/test?auto_profiles=true", json=request)

        # Assert
        self.assertEqual(ready.status_code, 200, ready.text)
        self.assertEqual(ready.json()["errors"], {})
        self.assertEqual(ready.json()["entry"]["storage"], "files")

    def test_secrets_are_encrypted_and_redacted(self):
        # Arrange
        self.save(self.binding)
        row = self.session.get(ImportBindingEntity, ("production", "releases"))

        # Act
        response = self.api.get("/api/models")

        # Assert
        self.assertNotIn("secret-token", row.secret_enc)
        self.assertNotIn("secret-token", response.text)

    def test_only_admins_can_overwrite_grants(self):
        # Arrange
        self.save(self.binding)
        for self.uid in (2, 3, 4):
            with self.subTest(user=self.uid):
                # Act
                result = self.api.put("/api/models/bindings", json=self.binding)

                # Assert
                self.assertEqual(result.status_code, 403)

    def test_import_requires_target_access_and_role(self):
        # Arrange
        self.save(self.binding)
        for self.uid in (2, 3, 4):
            for path in ("test", "import"):
                with self.subTest(user=self.uid, path=path):
                    request = {**SOURCE, "target": "other" if self.uid == 2 else "production",
                               "link": LINK, "expected_hash": "sha256:" + "a" * 64}

                    # Act
                    response = self.api.post("/api/models/" + path, json=request)

                    # Assert
                    self.assertEqual(response.status_code, 403)

    def test_rotation_revokes_browse_access(self):
        # Arrange
        self.create_use_case("production")
        self.save(self.binding)
        self.save({**self.binding, "revision": 1, "password": "replacement", "share_target": False})
        self.uid = 2

        # Act
        response = self.api.post("/api/models/browse", json=SOURCE)

        # Assert
        self.assertEqual(response.status_code, 403)

    def test_development_cannot_read_production_catalog(self):
        # Arrange
        self.uid = 2
        with patch.object(installation_policy, "mode", return_value="development"):
            # Act
            response = self.api.get("/api/models")

        # Assert
        self.assertEqual(response.status_code, 403)

    def test_credential_in_url_is_rejected(self):
        # Arrange
        invalid = {**self.binding, "endpoint": "https://secret-token@s3.example.org"}

        # Act
        response = self.api.put("/api/models/bindings", json=invalid)

        # Assert
        self.assertEqual(response.status_code, 422)
        self.assertNotIn("secret-token", response.text)

    def test_invalid_ca_is_rejected(self):
        # Arrange
        invalid = {**self.binding, "ca": "invalid certificate"}

        # Act
        result = self.api.put("/api/models/bindings", json=invalid)

        # Assert
        self.assertEqual(result.status_code, 400)

    def test_out_of_scope_link_is_rejected(self):
        # Arrange
        self.save({**self.binding, "prefix": "allowed"})

        # Act
        response = self.api.post("/api/models/test", json={**SOURCE, "link": LINK})

        # Assert
        self.assertEqual(response.status_code, 403)

    def registry_fixture(self, ca=""):
        manifest = b'{"schemaVersion":2}'
        image = "registry.example.org/org/iris@sha256:" + hashlib.sha256(manifest).hexdigest()
        self.save(dict(name="pull", provider="registry", endpoint="https://registry.example.org",
                       prefix="org", ca=ca, target="production", username="reader", password="token"))
        binding = resolve(self.session.get(ImportBindingEntity, ("production", "pull")))
        factory = self.enterContext(patch("app.services.model_import.httpx.Client"))
        self.registry_client = factory
        return image, binding, manifest, factory.return_value.__enter__.return_value.get

    def test_registry_uses_configured_ca_without_environment_proxies(self):
        # Arrange
        cert = ssl.create_default_context().get_ca_certs(binary_form=True)[0]
        image, binding, manifest, get = self.registry_fixture(ssl.DER_cert_to_PEM_cert(cert))
        request = httpx.Request("GET", "https://registry.example.org/")
        get.return_value = httpx.Response(200, content=manifest, request=request)

        # Act
        verify_image(image, binding)

        # Assert
        options = self.registry_client.call_args.kwargs
        self.assertFalse(options["trust_env"])
        self.assertIn(cert, options["verify"].get_ca_certs(binary_form=True))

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

    def test_storage_only_grant_cannot_read_metadata(self):
        # Arrange
        self.create_use_case("production")
        self.save({**self.binding, "storage_only": True})
        self.uid = 2
        for path, body in (("browse", SOURCE), ("test", {**SOURCE, "link": LINK})):
            with self.subTest(path=path):
                # Act
                response = self.api.post("/api/models/" + path, json=body)

                # Assert
                self.assertEqual(response.status_code, 403)

    @unittest.skipUnless(ENDPOINT.startswith("https://"), "requires disposable private TLS S3")
    def test_changed_validation_artifact_blocks_preview_even_with_intact_archive(self):
        # Arrange
        publication = test_publication.PublicationTest()
        self.addCleanup(publication.doCleanups)
        publication.setUp()
        publication.run_publish()
        self.create_use_case("production")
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

    def untested_release(self):
        publication = test_publication.PublicationTest()
        self.addCleanup(publication.doCleanups)
        publication.setUp()
        release = json.loads((publication.root / "release.json").read_bytes())
        release["spec"]["validation"] = {"status": "not_tested"}
        publication.write("release", release)
        publication.point_target()
        publish(publication.root, publication.store, publication.client, publication.destination, "published",
                test_publication.LIMITS, None, allow_untested=True)
        self.create_use_case("production")
        self.save({**self.binding, "endpoint": ENDPOINT, "bucket": publication.destination,
                   "ca": Path(os.environ["AWS_CA_BUNDLE"]).read_text() if os.getenv("AWS_CA_BUNDLE") else "",
                   "username": "candidate_test", "password": "candidate_test_password"})
        self.uid = 2
        request = {**SOURCE, "link": LINK.replace("release-bucket", publication.destination)}
        return publication, request

    @unittest.skipUnless(ENDPOINT.startswith("https://"), "requires disposable private TLS S3")
    def test_preview_identifies_untested_release(self):
        # Arrange
        _, request = self.untested_release()

        # Act
        preview = self.api.post("/api/models/test", json=request)

        # Assert
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(preview.json()["entry"]["validation"], "not_tested")
        self.assertEqual(set(preview.json()["errors"]), {"registry"})

    def changed_model(self):
        publication, request = self.untested_release()
        preview = self.api.post("/api/models/test", json=request)
        contents = publication.client.list_objects_v2(Bucket=publication.destination, Prefix="published/")
        key = contents["Contents"][0]["Key"]
        publication.client.put_object(Bucket=publication.destination, Key=key, Body=b"changed")
        return request, preview.json()["entry"]["object"]["content_hash"]

    @unittest.skipUnless(ENDPOINT.startswith("https://"), "requires disposable private TLS S3")
    def test_preview_detects_changed_model(self):
        # Arrange
        request, _ = self.changed_model()

        # Act
        retry = self.api.post("/api/models/test", json=request)

        # Assert
        self.assertIn("hash", retry.json()["errors"]["storage"])

    @unittest.skipUnless(ENDPOINT.startswith("https://"), "requires disposable private TLS S3")
    def test_changed_model_cannot_be_imported(self):
        # Arrange
        request, expected_hash = self.changed_model()

        # Act
        result = self.api.post("/api/models/import", json={**request, "expected_hash": expected_hash})

        # Assert
        self.assertEqual(result.status_code, 409)
        self.assertEqual(self.api.get("/api/models").json()["entries"], [])

    def private_sources(self):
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
        self.create_use_case("production")
        self.save({**self.binding, "endpoint": ENDPOINT, "bucket": publication.destination,
                   "ca": Path(os.environ["AWS_CA_BUNDLE"]).read_text() if os.getenv("AWS_CA_BUNDLE") else "",
                   "username": "candidate_test", "password": "candidate_test_password"})
        self.save(dict(name="git", target="production", provider="git", endpoint=git.binding.scope["repository"] + "/",
                       username="fixture", password="reader-token"))
        self.save(dict(name="pull", target="production", provider="registry",
                       endpoint="https://registry.example.invalid", prefix="synthetic", username="reader",
                       password="pull-token"))
        self.uid = 2
        return self.enterContext(patch("app.services.model_import.verify_image"))

    def private_request(self, name):
        source = {**SOURCE, "metadata": name}
        listing = self.api.post("/api/models/browse", json=source)
        self.assertEqual(listing.status_code, 200, listing.text)
        link = next(url for url in listing.json() if url.endswith("/release-toy.r1.json"))
        request = {**source, "link": link, "registry": "pull"}
        if name == "git":
            request["storage"] = "releases"
        return request

    def pinned_request(self, name):
        request = self.private_request(name)
        entry = self.api.post("/api/models/test", json=request).json()["entry"]
        return {**request, "link": entry["link"], "expected_hash": entry["object"]["content_hash"]}

    @unittest.skipUnless(ENDPOINT.startswith("https://"), "requires disposable private TLS S3")
    def test_private_preview_pins_the_source(self):
        # Arrange
        image = self.private_sources()
        for name in ("git", "releases"):
            with self.subTest(source=name):
                request = self.private_request(name)

                # Act
                result = self.api.post("/api/models/test", json=request)

                # Assert
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(result.json()["errors"], {})
                self.assertEqual(image.call_args.args[1].password.get_secret_value(), "pull-token")
                entry = result.json()["entry"]
                self.assertEqual(entry["validation"], "passed")
                if name == "git":
                    self.assertIn("/metadata/blob/", request["link"])
                    self.assertTrue(entry["commit"])
                else:
                    self.assertTrue(entry["object"]["version_id"])

    @unittest.skipUnless(ENDPOINT.startswith("https://"), "requires disposable private TLS S3")
    def test_stale_private_source_hash_is_rejected(self):
        # Arrange
        self.private_sources()
        for name in ("git", "releases"):
            with self.subTest(source=name):
                request = {**self.pinned_request(name), "expected_hash": "sha256:" + "0" * 64}

                # Act
                response = self.api.post("/api/models/import", json=request)

                # Assert
                self.assertEqual(response.status_code, 409)

    def imported_git(self):
        self.private_sources()
        result = self.api.post("/api/models/import", json=self.pinned_request("git"))
        self.assertEqual(result.status_code, 200, result.text)
        self.assertFalse(result.json()["reused"])

    @unittest.skipUnless(ENDPOINT.startswith("https://"), "requires disposable private TLS S3")
    def test_s3_import_reuses_same_release_from_git(self):
        # Arrange
        self.imported_git()
        request = self.pinned_request("releases")

        # Act
        response = self.api.post("/api/models/import", json=request)

        # Assert
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["reused"])

    @unittest.skipUnless(ENDPOINT.startswith("https://"), "requires disposable private TLS S3")
    def test_imported_release_visibility_follows_use_case_membership(self):
        # Arrange
        self.imported_git()

        # Act
        self.uid = 3
        viewer = self.api.get("/api/models")
        self.uid = 4
        member = self.api.get("/api/models")
        self.uid = 1
        update = self.api.put(f"/api/access-groups/{self.group['id']}", json={**self.group, "user_ids": [2]})
        self.uid = 4
        removed = self.api.get("/api/models")

        # Assert
        for response in (viewer, member, update, removed):
            self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(viewer.json()["entries"], [])
        self.assertEqual([row["target"] for row in member.json()["entries"]], ["production"])
        self.assertEqual(removed.json()["entries"], [])
