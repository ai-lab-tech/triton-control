import unittest
from unittest.mock import patch

from pydantic import ValidationError

from app.db.entities import UserEntity
from app.exceptions import ConflictError
from app.schemas.control_lineage import ControlLineage, MlflowReference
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
        # Arrange
        self.api.side_effect = [self.model, self.run]

        # Act
        result = capture(None, self.lineage, self.actor)

        # Assert
        self.assertEqual(result.model_dump(), {
            "experiment_id": "4", "run_id": "abc", "metric": "holdout_accuracy",
            "accuracy": "0.9", "trained_by": "Dana",
        })

    def test_unavailable_server_is_optional(self):
        # Arrange
        self.api.side_effect = [self.model, ConflictError("unavailable")]

        # Act
        result = capture(None, self.lineage, self.actor)

        # Assert
        self.assertIsNone(result)

    def test_unknown_model_is_optional(self):
        # Arrange
        self.api.return_value = {}

        # Act
        result = capture(None, self.lineage, self.actor)

        # Assert
        self.assertIsNone(result)

    def test_model_without_source_run_has_no_training_summary(self):
        # Arrange
        del self.model["model"]["info"]["source_run_id"]
        self.api.return_value = self.model

        # Act
        result = capture(None, self.lineage, self.actor)

        # Assert
        self.assertIsNone(result)
        self.api.assert_called_once()

    def test_run_artifact_resolves_the_pinned_run_directly(self):
        # Arrange
        lineage = ControlLineage.model_validate({"origin": {
            "installation_id": "dev", "record_id": "runs:/abc/model",
        }})
        self.api.return_value = self.run

        # Act
        result = capture(None, lineage, self.actor)

        # Assert
        self.api.assert_called_once_with(None, "runs/get", run_id="abc")
        self.assertEqual(result.run_id, "abc")

    def test_contradictory_training_id_is_rejected(self):
        # Arrange
        source = MlflowReference(installation_id="dev", requested_uri="models:/m-123",
                                 model_uri="models:/m-123", training_run_id="other")
        lineage = self.lineage.model_copy(update={"source": source})
        self.api.return_value = self.model

        # Act
        result = capture(None, lineage, self.actor)

        # Assert
        self.assertIsNone(result)
        self.api.assert_called_once()

    def test_holdout_takes_precedence_over_accuracy(self):
        # Arrange
        self.run["run"]["data"]["metrics"].insert(0, {"key": "accuracy", "value": 1})
        self.api.side_effect = [self.model, self.run]

        # Act
        result = capture(None, self.lineage, self.actor)

        # Assert
        self.assertEqual((result.metric, result.accuracy), ("holdout_accuracy", "0.9"))

    def test_signed_zero_preserves_the_training_summary(self):
        # Arrange
        self.run["run"]["data"]["metrics"] = [{"key": "accuracy", "value": -0.0}]
        self.api.side_effect = [self.model, self.run]

        # Act
        result = capture(None, self.lineage, self.actor)

        # Assert
        self.assertEqual(result.accuracy, "0.0")
        self.assertEqual(result.trained_by, "Dana")

    def test_invalid_metrics_and_unknown_author_stay_unknown(self):
        for value in (True, False, 200):
            with self.subTest(value=value):
                # Arrange
                self.run["run"]["data"] = {"metrics": [{"key": "accuracy", "value": value}]}
                self.api.side_effect = [self.model, self.run]

                # Act
                result = capture(None, self.lineage, self.actor)

                # Assert
                self.assertIsNone(result.accuracy)
                self.assertIsNone(result.trained_by)

    def test_external_links_cannot_include_credentials_scripts_or_query_strings(self):
        # Arrange
        urls = ("javascript:alert(1)", "https://user:pass@host/path", "https://host/foo?token=key")

        # Act / Assert
        for url in urls:
            with self.subTest(url=url), self.assertRaises(ValidationError):
                ReleaseSource(model_page=url)

    def test_public_model_page_is_accepted(self):
        # Arrange
        url = "https://huggingface.co/team/model"

        # Act
        source = ReleaseSource(model_page=url)

        # Assert
        self.assertEqual(source.model_page, url)
