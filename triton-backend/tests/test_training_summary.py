import unittest
from unittest.mock import patch

from pydantic import ValidationError

from app.db.entities import UserEntity
from app.exceptions import ConflictError
from app.schemas.control_lineage import ControlLineage
from app.schemas.lineage import ReleaseSource
from app.services.mlflow.training_summary import capture


class TrainingTests(unittest.TestCase):
    def setUp(self):
        self.api = self.enterContext(patch("app.services.mlflow.training_summary.api"))
        self.actor = UserEntity(name="Dana", email="d@example.org")
        self.lineage = ControlLineage.model_validate({"origin": {
            "installation_id": "dev", "record_id": "models:/m-123",
        }})
        self.model = {"model": {"info": {"model_id": "m-123", "source_run_id": "abc"}}}
        self.run = {"run": {
            "info": {"run_id": "abc", "experiment_id": "4"},
            "data": {"tags": [{"key": "mlflow.user", "value": "d@example.org"}],
                     "metrics": [{"key": "holdout_accuracy", "value": 0.9}]},
        }}

    def test_capture_only_pinned_source_and_public_summary(self):
        self.api.side_effect = [self.model, self.run]
        result = capture(None, self.lineage, self.actor)
        self.assertEqual(result.model_dump(), {
            "experiment_id": "4", "run_id": "abc", "metric": "holdout_accuracy",
            "accuracy": "0.9", "trained_by": "Dana",
        })

    def test_unknown_run_or_unavailable_server_is_optional(self):
        self.api.side_effect = [self.model, ConflictError("unavailable"), {}]
        self.assertIsNone(capture(None, self.lineage, self.actor))
        self.assertIsNone(capture(None, self.lineage, self.actor))

    def test_missing_accuracy_and_unknown_author_stay_unknown(self):
        self.run["run"]["data"] = {"metrics": [{"key": "accuracy", "value": 200}]}
        self.api.side_effect = [self.model, self.run]
        result = capture(None, self.lineage, self.actor)
        self.assertIsNone(result.accuracy)
        self.assertIsNone(result.trained_by)

    def test_external_links_cannot_include_credentials_scripts_or_query_strings(self):
        for url in ("javascript:alert(1)", "https://user:pass@host/path", "https://host/foo?token=key"):
            with self.assertRaises(ValidationError):
                ReleaseSource(model_page=url)
        self.assertTrue(ReleaseSource(model_page="https://huggingface.co/team/model").model_page)
