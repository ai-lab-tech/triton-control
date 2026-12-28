"""Standard evaluator logic without an SDK container or GPU."""

import json
import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.services.candidate_validation import perf_runner as runner


class EvaluatorTests(unittest.TestCase):
    def test_joint_test_requires_each_model_to_pass(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        models = [{"name": "fraud", "versions": ["1"]}, {"name": "churn", "versions": ["3"]}]
        manifest = {"startup": {"models": models}, "criteria": [{"operator": "gte"}]}
        (directory / "dataset").write_text(json.dumps({"models": {"fraud": {"data": [1]}, "churn": {"data": [2]}}}))
        (directory / "expected").write_text(json.dumps({"validation_data": [1]}))
        with patch.object(runner, "model_accuracy", side_effect=[Decimal("1"), Decimal(".7")]) as check:
            self.assertEqual(runner.accuracy(manifest, directory, directory), Decimal(".7"))
            self.assertEqual([call.args[:3] for call in check.call_args_list],
                             [("fraud", "1", {"data": [1]}), ("churn", "3", {"data": [2]})])

    def test_cases_pair_each_example_with_its_expected_output(self):
        # Arrange
        inputs, expected = {"data": ["one", "two"]}, {"validation_data": [1, 2]}

        # Act
        result = runner.cases(inputs, expected)

        # Assert
        self.assertEqual(result, [("one", 1), ("two", 2)])

    def test_cases_reject_missing_expected_output(self):
        # Arrange
        inputs = {"data": ["one"]}
        expected: dict[str, list[int]] = {"validation_data": []}

        # Act
        with self.assertRaises(ValueError) as error:
            runner.cases(inputs, expected)

        # Assert
        self.assertIn("matching expected output", str(error.exception))

    def test_validate_expected_rejects_invalid_tolerances(self):
        for tolerance in (float("nan"), -1, True):
            with self.subTest(tolerance=tolerance):
                # Arrange
                rule = {"values": [2], "absoluteTolerance": tolerance}

                # Act
                with self.assertRaises(ValueError) as error:
                    runner.validate_expected(rule)

                # Assert
                self.assertIn("absoluteTolerance", str(error.exception))

    def test_matches_values_enforces_absolute_tolerance(self):
        for value, expected in ((2.1, True), (2.10001, False), (float("nan"), False)):
            with self.subTest(value=value):
                # Arrange
                rule = {"values": [2], "absoluteTolerance": 0.1}

                # Act
                result = runner.matches_values([value], rule)

                # Assert
                self.assertEqual(result, expected)

    def test_responses_match_streamed_answers_with_final_notification(self):
        # Arrange
        trace = Path(self.enterContext(TemporaryDirectory())) / "trace.json"
        responses = [{"text": "tri"}, {"text": "ton"}, {"text": ""}]
        trace.write_text(json.dumps({"experiments": [{"requests": [{"response_outputs": responses}]}]}))

        # Act
        result = runner.responses_match(trace, {"text": ["triton"]}, streaming=True)

        # Assert
        self.assertTrue(result)

    def test_evaluate_applies_the_criterion_to_measured_accuracy(self):
        # Arrange
        directory = Path(self.enterContext(TemporaryDirectory()))
        criterion = {"metric": "accuracy", "category": "correctness", "unit": "ratio", "threshold": ".8",
                     "operator": "gte"}
        manifest = {"apiVersion": "validation/v1", "image": "triton@digest", "evaluator": {},
                    "repository": {"inventoryDigest": "source", "preparedInventoryDigest": "prepared",
                                   "materializerImage": "init@materializer"}, "criteria": [criterion],
                    "supportedTargets": [{"gpuCount": 0}], "expectedOutputs": {"uri": "expected.json"}}
        self.enterContext(patch.object(runner, "target", return_value={"gpuCount": 0}))
        self.enterContext(patch.object(runner, "accuracy", return_value=Decimal(".75")))

        # Act
        report = runner.evaluate(manifest, "manifest", directory, directory)

        # Assert
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["metrics"], [{"criterion": criterion, "value": "0.75", "passed": False}])
