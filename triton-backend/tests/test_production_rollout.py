"""Release paths are scoped to one target and one verified chain."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.exceptions import ConflictError
from app.services.production_rollout import image_allowed, lineage_path, live_releases, retain_scheduling
from tests.rollout_fixtures import entry, template


class ProductionRolloutTests(unittest.TestCase):
    def test_fix_after_rollback_crosses_skipped_break(self):
        # Arrange
        live, skipped, fix = entry(2), entry(3), entry(4)

        # Act
        rollback, breaking, path = lineage_path(live, fix, [skipped])

        # Assert
        self.assertFalse(rollback)
        self.assertTrue(breaking)
        self.assertEqual(path, [fix.digest, skipped.digest])

    def test_rollback_to_older_ancestor_includes_intermediate_break(self):
        # Arrange
        live, previous = entry(4), entry(1)

        # Act
        rollback, breaking, path = lineage_path(live, previous, [entry(2), entry(3)])

        # Assert
        self.assertTrue(rollback)
        self.assertTrue(breaking)
        self.assertEqual(len(path), 3)

    def test_repeated_rollback_does_not_depend_on_previous_annotation(self):
        # Arrange
        live, older = entry(2), entry(1)

        # Act
        rollback, breaking, _ = lineage_path(live, older, [entry(3)])

        # Assert
        self.assertTrue(rollback)
        self.assertFalse(breaking)

    def test_other_target_cannot_bridge_missing_release(self):
        # Arrange
        skipped = entry(3)
        skipped.target = "different"

        # Act
        with self.assertRaises(ConflictError) as error:
            lineage_path(entry(2), entry(4), [skipped])

        # Assert
        self.assertIn("complete release path", error.exception.detail)

    def test_cycle_is_rejected(self):
        # Arrange
        live, proposed = entry(2), entry(3)
        live.snapshot["lineage"]["replaces_release"] = proposed.snapshot["lineage"]["origin"]

        # Act
        with self.assertRaises(ConflictError) as error:
            lineage_path(live, proposed, [])

        # Assert
        self.assertIn("cyclic", error.exception.detail)

    def test_duplicate_origin_is_rejected(self):
        # Arrange
        conflicting = entry(3)
        conflicting.digest = "sha256:" + "a" * 64

        # Act
        with self.assertRaises(ConflictError) as error:
            lineage_path(entry(2), entry(4), [entry(3), conflicting])

        # Assert
        self.assertIn("Ambiguous", error.exception.detail)

    def test_repository_scope_accepts_pinned_image(self):
        # Arrange
        repository = "registry.host/team/triton"

        # Act
        accepted = image_allowed(repository + "@sha256:" + "a" * 64, repository)

        # Assert
        self.assertTrue(accepted)

    def test_repository_scope_rejects_similar_name(self):
        # Arrange
        repository = "registry.host/team/triton"

        # Act
        accepted = image_allowed(repository + "-other@sha256:" + "a" * 64, repository)

        # Assert
        self.assertFalse(accepted)

    def test_gpu_scheduling_survives_without_copying_containers(self):
        # Arrange
        settings = {"runtimeClassName": "nvidia", "tolerations": [{"key": "gpu", "operator": "Exists"}],
                    "affinity": {"nodeAffinity": {}}, "priorityClassName": "production",
                    "nodeSelector": {"pool": "accelerators"}}
        pod = SimpleNamespace(spec={**settings, "containers": [{"name": "old"}]})
        live = SimpleNamespace(spec=SimpleNamespace(template=pod))
        proposed = template(3)

        # Act
        retain_scheduling(proposed, live)

        # Assert
        for key, value in settings.items():
            self.assertEqual(proposed["spec"][key], value)
        self.assertEqual(proposed["spec"]["containers"][0]["name"], "triton")

    def test_catalog_reads_only_enrolled_target(self):
        # Arrange
        self.enterContext(patch.dict("os.environ", TRITON_ROLLOUT_TARGETS_FILE="fixture"))
        self.enterContext(patch("app.services.production_rollout.endpoint"))
        self.enterContext(patch("app.services.production_rollout.kubernetes_client.api_client"))
        api = self.enterContext(patch("app.services.production_rollout.AppsV1Api")).return_value
        deployment = api.read_namespaced_deployment.return_value
        deployment.metadata.annotations = {"triton-control/production-target": "iris",
                                           "triton-control/release-digest": entry(2).digest}

        # Act
        result = live_releases({"iris", "other"})

        # Assert
        self.assertEqual(set(result), {"iris"})
        self.assertEqual(result["iris"]["digest"], entry(2).digest)
