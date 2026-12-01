"""Destination acceptance through the HTTP boundary and runner-side provider contracts."""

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
from app.schemas.publish_destinations import PublishCredentials, StorageFolder, WriterConnection
from app.services.publication import connections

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
