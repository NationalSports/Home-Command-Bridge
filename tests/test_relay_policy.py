"""Tests for what the bridge sends with each state update."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

BRIDGE_DIRECTORY = Path(__file__).resolve().parents[1] / "home_command_bridge"
sys.path.insert(0, str(BRIDGE_DIRECTORY))

from relay_policy import exposure_for_snapshot  # noqa: E402


class ExposureForSnapshotTests(unittest.TestCase):
    def test_drops_entities_missing_from_the_update(self) -> None:
        exposure = {
            "available": True,
            "entities": {
                "light.porch": {"cloud.alexa": True},
                "light.renamed_away": {"cloud.alexa": True},
            },
        }
        entities = [{"entity_id": "light.porch", "state": "on", "attributes": {}}]
        self.assertEqual(
            exposure_for_snapshot(exposure, entities),
            {"available": True, "entities": {"light.porch": {"cloud.alexa": True}}},
        )

    def test_handles_unavailable_exposure(self) -> None:
        self.assertEqual(
            exposure_for_snapshot({"available": False, "entities": {}}, []),
            {"available": False, "entities": {}},
        )
        self.assertEqual(
            exposure_for_snapshot({}, []),
            {"available": False, "entities": {}},
        )


if __name__ == "__main__":
    unittest.main()
