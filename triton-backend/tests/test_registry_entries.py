import json
import unittest
from unittest.mock import patch

from sqlmodel import Session, SQLModel, create_engine

from app.exceptions import BadRequestError, ForbiddenError
from app.repositories import registry_config
from app.schemas.registry import RegistryUpdate
from app.services import registry_settings


class RegistryEntriesTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", REGISTRY_SECRET_ENCRYPTION_KEY="test-key"))
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        SQLModel.metadata.create_all(engine)
        self.session = self.enterContext(Session(engine))

    def change(self, entries, address=None, role="admin"):
        value = json.dumps({"auths": entries}) if entries else ""
        return registry_settings.change_registry(
            RegistryUpdate(dockerconfigjson=value), address, self.session, {"role": role}
        )

    def test_rotation_cannot_replace_a_repository_scope(self):
        # Arrange
        self.change({"ghcr.io/team": {"auth": "old"}})

        # Act
        with self.assertRaises(BadRequestError):
            self.change({"ghcr.io/other": {"auth": "new"}}, "ghcr.io")

        # Assert
        encrypted = registry_config.get(self.session).dockerconfigjson_enc
        config = json.loads(registry_settings.decrypt_registry_secret(encrypted))
        self.assertEqual(config["auths"], {"ghcr.io/team": {"auth": "old"}})

    def test_merge_replace_remove_preserves_other_credentials_and_scoped_keys(self):
        self.change({"https://index.docker.io/v1/": {"auth": "old"}})
        self.change({"ghcr.io": {"auth": "other"}})
        result = self.change({"index.docker.io": {"auth": "updated"}}, "index.docker.io")
        self.assertEqual(result.registry_addresses, ["ghcr.io", "index.docker.io"])
        self.assertNotIn("updated", result.model_dump_json())
        encrypted = registry_config.get(self.session).dockerconfigjson_enc
        self.assertEqual(json.loads(registry_settings.decrypt_registry_secret(encrypted))["auths"], {
            "https://index.docker.io/v1/": {"auth": "updated"}, "ghcr.io": {"auth": "other"},
        })
        self.assertEqual(self.change({}, "ghcr.io").registry_addresses, ["index.docker.io"])
        self.assertFalse(self.change({}, "index.docker.io").configured)

    def test_duplicate_address_mismatch_and_non_admin_are_rejected(self):
        entries = {"ghcr.io": {"auth": "old"}}
        self.change(entries)
        with self.assertRaises(BadRequestError):
            self.change(entries)
        with self.assertRaises(BadRequestError):
            self.change({"other.io": {"auth": "bad"}}, "ghcr.io")
        with self.assertRaises(ForbiddenError):
            self.change({}, "ghcr.io", "member")

    def test_in_use_pull_credentials_are_protected(self):
        from app.repositories import build_config

        self.change({"ghcr.io": {"auth": "old"}})
        build_config.save_destination(self.session, "builds", ("ghcr.io/org/image",), None, None, True)
        with self.assertRaises(BadRequestError):
            self.change({}, "ghcr.io")
