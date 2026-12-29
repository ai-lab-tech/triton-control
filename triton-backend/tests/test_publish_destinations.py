"""Destination acceptance through the HTTP boundary and runner-side provider contracts."""

import sys
from io import BytesIO
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine, select

from app.core.security import get_claims
from app.db.database import get_session
from app.db.entities import (
    PreparationTaskEntity,
    PublishConnectionEntity,
    S3ProfileEntity,
    TeamEntity,
    UserEntity,
    UserTeamEntity,
)
from app.db.schema import create_tables
from app.main import app
from app.schemas.publish_destinations import PublicationPlan, PublishCredentials, StorageFolder, WriterConnection
from app.services.publication import cli, connections

API = "/api/publish-destinations"
PASSWORD = "secret-used-only-by-publication"
ADMIN = {"email": "operator@example.test", "role": "admin"}
MEMBER = {"email": "engineer@example.test", "role": "member"}


class DestinationTests(TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        self.addCleanup(engine.dispose)
        create_tables(engine)
        self.engine = engine
        self.claims = ADMIN
        self.team = uuid4()
        self.task = uuid4()
        with Session(engine) as session:
            admin = UserEntity(email=ADMIN["email"], name="Operator", role="Admin")
            member = UserEntity(email=MEMBER["email"], name="Engineer", role="member")
            session.add_all([admin, member, TeamEntity(id=self.team, name="serving")])
            session.flush()
            session.add(UserTeamEntity(team_id=self.team, user_id=member.id))
            session.add(
                PreparationTaskEntity(
                    id=self.task,
                    assigned_team_id=self.team,
                    title="Publish",
                    submitter_user_id=admin.id,
                    state="claimed",
                    assignee_user_id=member.id,
                )
            )
            session.commit()

        def db():
            with Session(engine) as session:
                yield session

        self.addCleanup(app.dependency_overrides.clear)
        app.dependency_overrides[get_session] = db
        app.dependency_overrides[get_claims] = lambda: self.claims
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        encryption = patch.dict("os.environ", {"S3_SECRET_ENCRYPTION_KEY": "destination-test-key"})
        encryption.start()
        self.addCleanup(encryption.stop)

    def register(self, kind="s3"):
        response = self.client.post(
            API + "/connections",
            json={
                "name": kind,
                "kind": kind,
                "endpoint": "https://s3.example" if kind == "s3" else "https://git.example/group/repo",
                "credentials": {"access_key": "publisher", "secret": PASSWORD},
            },
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["id"]

    def payload(self, model, metadata=None):
        return {
            "team_id": str(self.team),
            "name": "Production",
            "model_connection": model,
            "metadata_connection": metadata or model,
            "models": {"bucket": "models", "prefix": "serving"},
            "metadata": None if metadata else {"bucket": "metadata", "prefix": "releases"},
        }

    def test_private_key_cannot_be_stored_in_a_public_ca_field(self):
        # Arrange
        data = {
            "name": "repo",
            "kind": "gitlab",
            "endpoint": "https://git.example/group/repo",
            "ca_pem": "-----BEGIN PRIVATE KEY-----" + PASSWORD,
            "credentials": {"secret": PASSWORD},
        }
        # Act
        response = self.client.post(API + "/connections", json=data)
        # Assert
        self.assertEqual(response.status_code, 422)
        self.assertNotIn(PASSWORD, response.text)

    def publication_profile(self):
        profile = self.client.post("/api/s3-profiles", json={
            "name": "Shared storage", "publication_only": True, "endpoint": "https://s3.example",
            "bucket": "models", "access_key": "publisher", "secret_key": PASSWORD, "prefix": "releases",
        })
        profile.raise_for_status()
        return profile.json()["id"]

    def test_use_saved_s3_profile_for_both_destination_locations(self):
        # Arrange
        profile = self.publication_profile()
        # Act
        with patch.object(connections, "check_s3") as check:
            created = self.client.post(API, json=self.payload(profile))
        # Assert
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(created.json()["metadata_connection"], profile)
        self.assertEqual(created.json()["model_connection"], profile)
        config, keys, _, _ = check.call_args.args
        self.assertEqual(config.addressing, "path")
        self.assertEqual(keys.secret.get_secret_value(), PASSWORD)
        self.assertNotIn(PASSWORD, created.text)
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(PublishConnectionEntity)).one().credential_enc, "")

    def test_in_use_s3_profile_rejects_deletion(self):
        # Arrange
        profile = self.publication_profile()
        with patch.object(connections, "check_s3"):
            self.client.post(API, json=self.payload(profile)).raise_for_status()
        # Act
        result = self.client.delete(f"/api/s3-profiles/{profile}")
        # Assert
        self.assertEqual(result.status_code, 409)

    def test_publication_plan_uses_selected_destination_without_writer_secrets(self):
        model = self.publication_profile()
        metadata = self.register()
        data = self.payload(model)
        data["metadata_connection"] = metadata
        url = f"{API}/tasks/{self.task}"
        with patch.object(connections, "check_s3"):
            created = self.client.post(API, json=data)
        created.raise_for_status()
        self.claims = MEMBER
        self.assertEqual(self.client.get(url + "/publication-plan").status_code, 400)
        self.client.put(url + "/selection", json={"destination_id": created.json()["id"]}).raise_for_status()
        result = self.client.get(url + "/publication-plan")
        result.raise_for_status()
        self.assertEqual(result.json()["destination"], created.json())
        self.assertEqual(result.json()["metadata_writer"]["endpoint"], "https://s3.example")
        self.assertNotIn(PASSWORD, result.text)

        plan = PublicationPlan.model_validate(result.json())
        model_client, metadata_client = MagicMock(), MagicMock()
        args = ["triton-publish-release", "frozen", "--limits", "budgets.json", "task", str(self.task)]
        with (
            patch.object(sys, "argv", args),
            patch.object(cli, "read_document"),
            patch.object(cli, "configured_limits"),
            patch.object(cli, "load_task_plan", return_value=plan) as load,
            patch.object(cli, "writer_client", side_effect=[model_client, metadata_client]),
            patch.object(cli, "require_versioning") as versioning,
            patch.object(cli, "publish", return_value="sha256:example") as publish,
        ):
            self.assertEqual(cli.main(), 0)
        load.assert_called_once_with(self.task)
        versioning.assert_called_once_with(metadata_client, "metadata")
        _, store, client, bucket, prefix, *_ = publish.call_args.args
        self.assertIs(store.client, metadata_client)
        self.assertIs(client, model_client)
        self.assertEqual((bucket, prefix), ("models", "serving"))

    def saved_check_fixture(self):
        profile = self.publication_profile()
        with patch.object(connections, "check_s3"):
            saved = self.client.post(API, json=self.payload(profile)).json()
        return profile, f"{API}/{saved['id']}/test"

    def test_failed_probe_is_redacted_and_persisted(self):
        # Arrange
        _, url = self.saved_check_fixture()

        # Act
        with patch.object(connections, "check_s3", side_effect=RuntimeError(PASSWORD)):
            failed = self.client.post(url).json()

        # Assert
        self.assertFalse(failed["ok"])
        self.assertNotIn(PASSWORD, str(failed))
        self.assertEqual(self.client.get(API).json()["checks"], [failed])

    def test_draft_probe_does_not_replace_saved_result(self):
        # Arrange
        profile, url = self.saved_check_fixture()
        with patch.object(connections, "check_s3", side_effect=RuntimeError(PASSWORD)):
            failed = self.client.post(url).json()

        # Act
        with patch.object(connections, "check_s3"):
            self.client.post(API + "/test", json=self.payload(profile)).raise_for_status()

        # Assert
        self.assertEqual(self.client.get(API).json()["checks"], [failed])

    def test_saved_check_can_recover_after_failure(self):
        # Arrange
        _, url = self.saved_check_fixture()
        with patch.object(connections, "check_s3", side_effect=RuntimeError(PASSWORD)):
            self.client.post(url).raise_for_status()

        # Act
        with patch.object(connections, "check_s3"):
            result = self.client.post(url).json()

        # Assert
        self.assertTrue(result["ok"])
        self.assertEqual(self.client.get(API).json()["checks"], [result])

    def test_saved_checks_expire_on_profile_change(self):
        # Arrange
        profile, _ = self.saved_check_fixture()
        self.assertTrue(self.client.get(API).json()["checks"][0]["ok"])

        # Act
        self.client.put(f"/api/s3-profiles/{profile}", json={"secret_key": "rotated-key"}).raise_for_status()

        # Assert
        self.assertEqual(self.client.get(API).json()["checks"], [])

    def test_member_cannot_probe_saved_destination(self):
        # Arrange
        _, url = self.saved_check_fixture()
        self.claims = MEMBER

        # Act
        result = self.client.post(url)

        # Assert
        self.assertEqual(result.status_code, 403)

    def test_git_rotation_invalidates_only_linked_checks(self):
        profile = self.publication_profile()
        git = self.register("github")
        with patch.object(connections, "check_s3"), patch.object(connections, "check_git", return_value="main"):
            self.client.post(API, json=self.payload(profile, git)).raise_for_status()
            other = self.client.post(API, json={**self.payload(profile), "name": "Other"}).json()
        self.assertEqual(len(self.client.get(API).json()["checks"]), 2)
        self.client.put(f"{API}/connections/{git}/credentials", json={"secret": "rotated-key"}).raise_for_status()
        remaining = self.client.get(API).json()["checks"]
        self.assertEqual([item["destination_id"] for item in remaining], [other["id"]])

    def test_next_probe_uses_rotated_publisher_key(self):
        # Arrange
        profile = self.publication_profile()
        self.client.put(f"/api/s3-profiles/{profile}", json={"secret_key": "rotated-key"}).raise_for_status()
        # Act
        with patch.object(connections, "check_s3") as check:
            tested = self.client.post(API + "/test", json=self.payload(profile))
        # Assert
        self.assertEqual(tested.status_code, 200, tested.text)
        self.assertEqual(check.call_args.args[1].secret.get_secret_value(), "rotated-key")

    def test_inline_git_save_checks_branch_before_persisting_repository_and_token(self):
        # Arrange
        model = self.register()
        for kind in ("github", "gitlab"):
            with self.subTest(kind=kind):
                data = self.payload(model, {
                    "kind": kind, "name": "team/repo", "endpoint": "https://git.example/team/repo",
                    "credentials": {"secret": PASSWORD},
                })
                data["name"] = kind
                before = self.client.get(API + "/connections").json()
                # Act
                with (patch.object(connections, "check_s3"),
                      patch.object(connections, "check_git", side_effect=RuntimeError)):
                    rejected = self.client.post(API, json=data)
                # Assert
                self.assertEqual(rejected.status_code, 400)
                self.assertEqual(self.client.get(API + "/connections").json(), before)
                with patch.object(connections, "check_s3"), patch.object(connections, "check_git", return_value="main"):
                    tested = self.client.post(API + "/test", json=data)
                    self.assertEqual(tested.status_code, 200, tested.text)
                    self.assertEqual(tested.json(), {"branch": "main"})
                    self.assertNotIn(PASSWORD, tested.text)
                    self.assertEqual(self.client.get(API + "/connections").json(), before)
                    saved = self.client.post(API, json=data)
                self.assertEqual(saved.status_code, 201, saved.text)
                self.assertEqual(saved.json()["branch"], "main")
                self.assertNotIn(PASSWORD, saved.text)

    def test_usage_labels_follow_reassigned_destination(self):
        # Arrange
        profile = self.client.post("/api/s3-profiles", json={
            "name": "Model storage", "publication_only": True, "endpoint": "https://s3.example", "bucket": "models",
            "access_key": "publisher", "secret_key": PASSWORD,
        }).json()["id"]
        git = self.register("github")
        replacement = self.register()
        # Act
        with patch.object(connections, "check_s3"), patch.object(connections, "check_git", return_value="main"):
            saved = self.client.post(API, json=self.payload(profile, git))
            # Assert
            self.assertEqual(saved.status_code, 201, saved.text)
            used = self.client.get("/api/s3-profiles?include_publication=true").json()[0]
            self.assertTrue(used["used_by_publish_destination"])
            self.assertEqual(used["publish_destinations"], ["Production"])
            def git_usage():
                rows = self.client.get(API + "/connections").json()["connections"]
                return next(c["publish_destinations"] for c in rows if c["id"] == git)
            self.assertEqual(git_usage(), ["Production"])
            self.claims = MEMBER
            self.assertEqual(self.client.get("/api/s3-profiles").json(), [])
            self.assertEqual(self.client.get("/api/s3-profiles?include_publication=true").status_code, 403)
            self.claims = ADMIN
            updated = self.client.put(API + "/" + saved.json()["id"], json=self.payload(replacement))
            self.assertEqual(updated.status_code, 200, updated.text)
            updated_profile = self.client.get("/api/s3-profiles?include_publication=true").json()[0]
            self.assertFalse(updated_profile["used_by_publish_destination"])
            self.assertEqual(git_usage(), [])

    def test_member_cannot_link_publisher_into_workflow(self):
        # Arrange
        profile = self.client.post("/api/s3-profiles", json={
            "name": "Publisher", "publication_only": True, "endpoint": "https://s3.example",
            "bucket": "models", "access_key": "publisher", "secret_key": PASSWORD,
        }).json()
        self.claims = MEMBER
        # Act
        response = self.client.post("/api/workflows/s3-credentials",
                                    json={"name": "workflow", "s3_profile_id": profile["id"]})
        # Assert
        self.assertEqual(response.status_code, 404, response.text)

    def test_workspace_profile_cannot_be_promoted_by_selecting_it(self):
        # Arrange
        profile = self.client.post("/api/s3-profiles", json={
            "name": "Workspace", "endpoint": "https://s3.example", "bucket": "models",
            "access_key": "workspace", "secret_key": PASSWORD,
        }).json()
        # Act
        result = self.client.post(API + "/test", json=self.payload(profile["id"]))
        # Assert
        self.assertEqual(result.status_code, 400, result.text)

    def test_git_profile_can_be_renamed_without_replacing_its_token(self):
        # Arrange
        key = self.register("github")
        # Act
        result = self.client.put(f"{API}/connections/{key}", json={"name": "Renamed", "ca_pem": ""})
        # Assert
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["id"], key)
        self.assertEqual(result.json()["name"], "Renamed")
        self.assertNotIn(PASSWORD, result.text)

    def test_renaming_endpoint_preserves_original_publication_pointer(self):
        # Arrange
        self.enterContext(patch.object(connections, "check_s3"))
        data = {**self.payload(self.register()), "target_name": "iris-prod"}
        key = self.client.post(API, json=data).json()["id"]
        for name in ("renamed", "renamed-again"):
            self.client.put(f"{API}/{key}", json={**data, "target_name": name}).raise_for_status()

        # Act
        preview = self.client.put(f"{API}/tasks/{self.task}/selection", json={"destination_id": key}).json()

        # Assert
        self.assertEqual(preview["target"], "renamed-again")
        self.assertTrue(preview["metadata_location"].endswith("/target-iris-prod.json"))

    def test_task_runner_receives_original_pointer_after_rename(self):
        # Arrange
        self.enterContext(patch.object(connections, "check_s3"))
        data = {**self.payload(self.register()), "target_name": "original"}
        key = self.client.post(API, json=data).json()["id"]
        self.client.put(f"{API}/{key}", json={**data, "target_name": "renamed"}).raise_for_status()
        url = f"{API}/tasks/{self.task}"
        self.client.put(url + "/selection", json={"destination_id": key}).raise_for_status()

        # Act
        result = self.client.get(url + "/publication-plan")
        plan = PublicationPlan.model_validate_json(result.content)

        # Assert
        self.assertEqual(plan.destination.target_name, "renamed")
        self.assertEqual(plan.destination.publication_target, "original")

    def test_adding_endpoint_name_preserves_task_pointer(self):
        # Arrange
        self.enterContext(patch.object(connections, "check_s3"))
        data = self.payload(self.register())
        key = self.client.post(API, json=data).json()["id"]
        self.client.put(f"{API}/{key}", json={**data, "target_name": "iris-prod"}).raise_for_status()

        # Act
        preview = self.client.put(f"{API}/tasks/{self.task}/selection", json={"destination_id": key}).json()

        # Assert
        self.assertEqual(preview["target"], "iris-prod")
        self.assertTrue(preview["metadata_location"].endswith(f"/target-task-{self.task.hex}.json"))

    def test_release_target_survives_task_changes_and_cancelled_tasks_release_the_destination(self):
        # Arrange
        data = {**self.payload(self.register()), "target_name": "iris-prod"}
        with patch.object(connections, "check_s3"):
            saved = self.client.post(API, json=data)
        self.assertEqual(saved.status_code, 201, saved.text)
        destination = saved.json()["id"]
        second = uuid4()
        with Session(self.engine) as session:
            first = session.get(PreparationTaskEntity, self.task)
            session.add(PreparationTaskEntity(**{**first.model_dump(), "id": second}))
            session.commit()
        # Act
        for task in (self.task, second):
            response = self.client.put(f"{API}/tasks/{task}/selection", json={"destination_id": destination})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(response.json()["metadata_location"].endswith("/target-iris-prod.json"))
            overview = self.client.get(f"/api/preparation-tasks/{task}/overview")
            self.assertEqual(overview.json()["publish_destination"], saved.json()["name"])
        for task in (self.task, second):
            self.assertEqual(self.client.delete(f"{API}/{destination}").status_code, 409)
            cancelled = self.client.post(f"/api/preparation-tasks/{task}/cancel",
                                         json={"expected_revision": 1, "reason": "Superseded"})
            self.assertEqual(cancelled.status_code, 200, cancelled.text)
        removed = self.client.delete(f"{API}/{destination}")
        # Assert
        self.assertEqual(removed.status_code, 204, removed.text)

    def test_used_git_profile_cannot_be_deleted(self):
        # Arrange
        git = self.register("github")
        with patch.object(connections, "check_s3"), patch.object(connections, "check_git", return_value="main"):
            self.client.post(API, json=self.payload(self.register(), git)).raise_for_status()
        # Act
        response = self.client.delete(f"{API}/connections/{git}")
        # Assert
        self.assertEqual(response.status_code, 409)

    def test_deleting_unused_destination_releases_profile(self):
        # Arrange
        git = self.register("github")
        with patch.object(connections, "check_s3"), patch.object(connections, "check_git", return_value="main"):
            dest = self.client.post(API, json=self.payload(self.register(), git)).json()
        # Act
        removed = self.client.delete(f"{API}/{dest['id']}")
        # Assert
        self.assertEqual(removed.status_code, 204, removed.text)
        self.assertEqual(self.client.delete(f"{API}/connections/{git}").status_code, 204)

    def test_proxy_html_fails_closed_with_understandable_error(self):
        # Arrange
        http = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(403, text="<html/>")),
                            base_url="https://git.example")
        self.addCleanup(http.close)
        # Act / Assert
        with self.assertRaisesRegex(connections.ProbeRejected, "Could not verify branch rules"):
            connections.github_branch_writable(http, "/repo", "main", False)

    def test_writer_is_encrypted_and_absent_from_workspace_profiles(self):
        # Arrange
        self.register()
        # Act
        response = self.client.get(API + "/connections")
        # Assert
        self.assertNotIn(PASSWORD, response.text)
        self.assertNotIn("publisher", response.text)
        with Session(self.engine) as session:
            self.assertNotIn(PASSWORD, session.exec(select(PublishConnectionEntity)).one().credential_enc)
            self.assertEqual(session.exec(select(S3ProfileEntity)).all(), [])

    def test_second_engineer_reuses_team_destination_and_receives_safe_preview(self):
        # Arrange
        model, git = self.register(), self.register("gitlab")
        with patch.object(connections, "check_s3"), patch.object(connections, "check_git", return_value="trunk"):
            created = self.client.post(API, json=self.payload(model, git))
        self.assertEqual(created.status_code, 201, created.text)
        self.claims = MEMBER
        # Act
        choice = self.client.get(f"{API}/tasks/{self.task}/choices").json()
        response = self.client.put(
            f"{API}/tasks/{self.task}/selection", json={"destination_id": choice["destinations"][0]["id"]}
        )
        # Assert
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["ref"], "refs/heads/trunk")
        self.assertIn("--exit-on-error=true", response.json()["startup_args"])
        self.assertFalse(choice["can_manage"])
        self.assertNotIn(PASSWORD, response.text)
        self.assertEqual(self.client.get(f"{API}/tasks/{self.task}/choices").json()["selected"], created.json()["id"])

    def test_probe_failure_names_connection_and_does_not_save_or_echo_secret(self):
        # Arrange
        payload = self.payload(self.register())
        # Act
        with patch.object(connections, "check_s3", side_effect=RuntimeError(PASSWORD)):
            response = self.client.post(API, json=payload)
        # Assert
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("s3", response.json()["detail"])
        self.assertNotIn(PASSWORD, response.text)
        self.assertEqual(self.client.get(API).json()["destinations"], [])

    def test_workspace_credential_cannot_read_writer_or_select_outside_its_task(self):
        # Arrange
        writer = self.register()
        self.claims = {**ADMIN, "build_task_id": str(uuid4())}
        # Act
        responses = [
            self.client.get(API + "/connections"),
            self.client.put(f"{API}/connections/{writer}/credentials", json={"secret": "replacement"}),
            self.client.get(f"{API}/tasks/{self.task}/choices"),
            self.client.put(f"{API}/tasks/{self.task}/selection", json={"destination_id": str(uuid4())}),
        ]
        # Assert
        self.assertEqual([r.status_code for r in responses], [403] * 4)

    def test_member_cannot_change_another_assignees_destination(self):
        # Arrange
        writer = self.register()
        with patch.object(connections, "check_s3"):
            destination = self.client.post(API, json=self.payload(writer)).json()["id"]
        with Session(self.engine) as session:
            task = session.exec(select(PreparationTaskEntity)).one()
            task.assignee_user_id = task.submitter_user_id
            session.add(task)
            session.commit()
        self.claims = MEMBER
        # Act
        response = self.client.put(f"{API}/tasks/{self.task}/selection", json={"destination_id": destination})
        # Assert
        self.assertEqual(response.status_code, 403)

    def test_cancelled_task_cannot_be_changed_by_admin(self):
        # Arrange
        writer = self.register()
        with patch.object(connections, "check_s3"):
            destination = self.client.post(API, json=self.payload(writer)).json()["id"]
        with Session(self.engine) as session:
            task = session.exec(select(PreparationTaskEntity)).one()
            task.state = "cancelled"
            session.add(task)
            session.commit()
        # Act
        response = self.client.put(f"{API}/tasks/{self.task}/selection", json={"destination_id": destination})
        # Assert
        self.assertEqual(response.status_code, 403)

    def test_foreign_workspace_is_rejected_before_task_lookup(self):
        # Arrange
        self.claims = {**MEMBER, "build_task_id": str(uuid4())}
        # Act
        with patch("app.services.publish_destinations.authorize_task_access") as lookup:
            response = self.client.put(f"{API}/tasks/{self.task}/selection", json={"destination_id": str(uuid4())})
        # Assert
        self.assertEqual(response.status_code, 403)
        lookup.assert_not_called()

    def test_assigned_workspace_selects_team_destination(self):
        # Arrange
        writer = self.register()
        with patch.object(connections, "check_s3"):
            destination = self.client.post(API, json=self.payload(writer)).json()["id"]
        self.claims = {**MEMBER, "build_task_id": str(self.task)}
        # Act
        response = self.client.put(f"{API}/tasks/{self.task}/selection", json={"destination_id": destination})
        # Assert
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("s3://models/serving/models", response.json()["model_location"])

    def test_rotation_retains_connection_identity_and_redacts_response(self):
        # Arrange
        writer = self.register()
        # Act
        response = self.client.put(
            f"{API}/connections/{writer}/credentials", json={"access_key": "rotated", "secret": "replacement"}
        )
        # Assert
        self.assertEqual(response.json()["id"], writer)
        self.assertNotIn("replacement", response.text)

    def test_revoked_membership_cannot_reuse_a_previously_selected_destination(self):
        # Arrange
        writer = self.register()
        with patch.object(connections, "check_s3"):
            saved = self.client.post(API, json=self.payload(writer)).json()
        self.claims = MEMBER
        selection = f"{API}/tasks/{self.task}/selection"
        self.client.put(selection, json={"destination_id": saved["id"]}).raise_for_status()
        with Session(self.engine) as session:
            membership = session.exec(select(UserTeamEntity)).one()
            membership.is_active = False
            session.add(membership)
            session.commit()
        # Act
        response = self.client.put(selection, json={"destination_id": saved["id"]})
        # Assert
        self.assertEqual(response.status_code, 403)


class ProviderTests(TestCase):
    keys = PublishCredentials(access_key="publisher", secret=PASSWORD)

    def test_metadata_probe_reads_latest_and_removes_both_versions(self):
        s3 = MagicMock()
        s3.get_bucket_versioning.return_value = {"Status": "Enabled"}
        s3.put_object.side_effect = [{"VersionId": "first"}, {"VersionId": "second"}]
        s3.get_object.side_effect = lambda **_: {
            "Body": BytesIO(s3.put_object.call_args.kwargs["Body"]), "ETag": '"etag"',
        }
        config = WriterConnection(name="production", kind="s3", endpoint="https://s3.example")
        with patch.object(connections.boto3, "client", return_value=s3):
            connections.check_s3(config, self.keys, StorageFolder(bucket="metadata"), "", verify_update=True)
        self.assertNotIn("VersionId", s3.get_object.call_args_list[0].kwargs)
        self.assertEqual(s3.put_object.call_args.kwargs["IfMatch"], '"etag"')
        self.assertEqual([call.kwargs["VersionId"] for call in s3.delete_object.call_args_list], ["second", "first"])

    def test_s3_probe_checks_versioned_bytes_at_requested_prefix_and_removes_only_its_version(self):
        # Arrange
        s3 = MagicMock()
        s3.get_bucket_versioning.return_value = {"Status": "Enabled"}
        s3.put_object.return_value = {"VersionId": "probe-version"}
        s3.get_object.side_effect = lambda **_: {"Body": BytesIO(s3.put_object.call_args.kwargs["Body"])}
        config = WriterConnection(name="production", kind="s3", endpoint="https://s3.example")
        # Act
        with patch.object(connections.boto3, "client", return_value=s3):
            connections.check_s3(config, self.keys, StorageFolder(bucket="models", prefix="prod"), "models")
        # Assert
        key = s3.put_object.call_args.kwargs["Key"]
        self.assertTrue(key.startswith("prod/models/.connection-test-"))
        s3.delete_object.assert_called_once_with(Bucket="models", Key=key, VersionId="probe-version")

    def test_private_gitlab_default_branch_checks_can_push_and_never_updates_the_live_ref(self):
        # Arrange
        calls = []

        def respond(req):
            calls.append(req)
            if req.method == "POST":
                return httpx.Response(201, json={})
            if req.method == "DELETE":
                return httpx.Response(204)
            if req.url.path.endswith("/trunk"):
                return httpx.Response(200, json={"can_push": True, "commit": {"id": "ab"}})
            return httpx.Response(200, json={"archived": False, "default_branch": "trunk"})

        client = httpx.Client(
            transport=httpx.MockTransport(respond),
            base_url="https://git.example/api/v4",
            headers={"Authorization": "Bearer " + PASSWORD},
        )
        config = WriterConnection(name="repo", kind="gitlab", endpoint="https://git.example/group/repo.git")
        # Act
        with patch.object(connections.httpx, "Client", return_value=client):
            branch = connections.check_git(config, self.keys, None)
        # Assert
        self.assertEqual(branch, "trunk")
        self.assertTrue(all(PASSWORD not in str(r.url) for r in calls))
        self.assertIn(b"triton-connection-test-", calls[-2].content)
        self.assertIn("triton-connection-test-", str(calls[-1].url))

    def test_github_discovery_offers_staging_without_checking_protected_main(self):
        # Arrange
        def respond(req):
            if req.url.path.endswith("/branches"):
                return httpx.Response(200, json=[{"name": "main", "protected": True},
                                                 {"name": "staging", "protected": False}])
            if req.url.path.endswith("/team/release"):
                return httpx.Response(200, json={"archived": False, "permissions": {"push": True},
                                                 "default_branch": "main"})
            return httpx.Response(403, text="<html>Forbidden</html>")

        http = httpx.Client(transport=httpx.MockTransport(respond), base_url="https://api.github.com")
        config = WriterConnection(name="release", kind="github", endpoint="https://github.com/team/release")
        # Act
        with patch.object(connections.httpx, "Client", return_value=http):
            names = connections.branch_choices(config, self.keys)
        # Assert
        self.assertEqual(names, ["staging"])

    def test_github_protected_branch_fails_before_creating_a_probe_ref(self):
        # Arrange
        requests = []

        def respond(req):
            requests.append(req)
            if "/rules/branches/" in req.url.path:
                return httpx.Response(200, json=[{"type": "pull_request"}])
            if "/branches/" in req.url.path:
                return httpx.Response(200, json={"protected": True})
            return httpx.Response(
                200, json={"default_branch": "main", "permissions": {"push": True}, "archived": False}
            )

        http = httpx.Client(transport=httpx.MockTransport(respond), base_url="https://api.github.com")
        config = WriterConnection(name="release repo", kind="github", endpoint="https://github.com/team/releases")
        # Act
        with patch.object(connections.httpx, "Client", return_value=http), self.assertRaises(ValueError) as error:
            connections.check_git(config, self.keys, None)
        # Assert
        self.assertIn("protected", str(error.exception))
        self.assertEqual([r.method for r in requests], ["GET", "GET", "GET"])

    def test_github_allows_fast_forward_and_cleans_up_only_the_disposable_ref(self):
        # Arrange
        requests = []

        def respond(req):
            requests.append(req)
            if req.method in {"POST", "DELETE"}:
                return httpx.Response(201 if req.method == "POST" else 204)
            if req.url.path.endswith("/protection"):
                return httpx.Response(404, json={"message": "Branch not protected"})
            if "/rules/branches/" in req.url.path:
                return httpx.Response(200, json=[{"type": "non_fast_forward"}])
            if "/branches/" in req.url.path:
                return httpx.Response(200, json={"protected": True, "commit": {"sha": "abc"}})
            return httpx.Response(
                200, json={"default_branch": "main", "permissions": {"push": True}, "archived": False}
            )

        http = httpx.Client(transport=httpx.MockTransport(respond), base_url="https://api.github.com")
        config = WriterConnection(name="release", kind="github", endpoint="https://github.com/team/releases")
        # Act
        with patch.object(connections.httpx, "Client", return_value=http):
            branch = connections.check_git(config, self.keys, None)
        # Assert
        self.assertEqual(branch, "main")
        self.assertEqual([r.method for r in requests[-2:]], ["POST", "DELETE"])
        self.assertIn(requests[-1].url.path.split("/")[-1].encode(), requests[-2].content)

    def test_unavailable_rules_require_positive_evidence(self):
        for status, message, expected in [
            (403, "Upgrade to GitHub Pro or make this repository public", True),
            (403, "Resource not accessible", False),
            (404, "Not Found", False),
        ]:
            with self.subTest(status=status, message=message):
                # Arrange
                http = httpx.Client(
                    transport=httpx.MockTransport(lambda req: httpx.Response(status, json={"message": message})),
                    base_url="https://api.github.com",
                )
                self.addCleanup(http.close)
                # Act and assert
                if expected:
                    self.assertTrue(connections.github_branch_writable(http, "/repos/team/releases", "main", False))
                else:
                    with self.assertRaisesRegex(connections.ProbeRejected, "Could not verify"):
                        connections.github_branch_writable(http, "/repos/team/releases", "main", False)

    def test_gitlab_discovery_paginates_and_places_the_permitted_default_first(self):
        # Arrange
        pages = []

        def respond(req):
            if req.url.path.endswith("/branches"):
                page = req.url.params["page"]
                pages.append(page)
                if page == "1":
                    return httpx.Response(
                        200, json=[{"name": "dev", "can_push": True}] + [{"name": "blocked", "can_push": False}] * 99
                    )
                return httpx.Response(200, json=[{"name": "trunk", "can_push": True}])
            return httpx.Response(200, json={"archived": False, "default_branch": "trunk"})

        http = httpx.Client(transport=httpx.MockTransport(respond), base_url="https://git.example/api/v4")
        config = WriterConnection(name="release", kind="gitlab", endpoint="https://git.example/group/repo")
        # Act
        with patch.object(connections.httpx, "Client", return_value=http):
            names = connections.branch_choices(config, self.keys)
        # Assert
        self.assertEqual(pages, ["1", "2"])
        self.assertEqual(names, ["trunk", "dev"])

    def test_workload_identity_exchanges_the_configured_token_for_temporary_credentials(self):
        # Arrange
        config = WriterConnection(name="models", kind="s3", endpoint="https://s3.example", workload_identity=True)
        sts = MagicMock()
        sts.assume_role_with_web_identity.return_value = {
            "Credentials": {"AccessKeyId": "temporary", "SecretAccessKey": "secret", "SessionToken": "session"}
        }
        identity = {
            "PUBLISH_ROLE_ARN": "publication-role",
            "PUBLISH_WEB_IDENTITY_TOKEN_FILE": "/projected/token",
            "PUBLISH_IDENTITY_S3_ENDPOINT": config.endpoint,
        }
        # Act
        with (
            patch.dict("os.environ", identity),
            patch.object(connections.Path, "read_text", return_value="token"),
            patch.object(connections.boto3, "client", return_value=sts),
        ):
            keys = connections.s3_credentials(config, PublishCredentials())
        # Assert
        sts.assume_role_with_web_identity.assert_called_once_with(
            RoleArn="publication-role", RoleSessionName="triton-publication", WebIdentityToken="token"
        )
        self.assertEqual(keys["aws_session_token"], "session")

    def test_unversioned_s3_fails_before_writing(self):
        # Arrange
        client = MagicMock()
        client.get_bucket_versioning.return_value = {"Status": "Suspended"}
        config = WriterConnection(name="models", kind="s3", endpoint="https://s3.example")
        # Act
        with patch.object(connections.boto3, "client", return_value=client), self.assertRaises(ValueError) as error:
            connections.check_s3(config, self.keys, StorageFolder(bucket="models"), "models")
        # Assert
        self.assertIn("versioning", str(error.exception))
        client.put_object.assert_not_called()
