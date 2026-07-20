from __future__ import annotations

import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))

from balcony_buddy.contracts import ContractError, normalise_camera_analysis, normalise_reading


class ContractTests(unittest.TestCase):
    def test_aliases_and_missing_values_are_normalised(self):
        reading = normalise_reading(
            {"source": "test", "current_readings": {"moisture_pct": 42, "ldr_raw": 500, "mq2_raw": None}}
        )
        self.assertEqual(reading["soil_pct"], 42)
        self.assertEqual(reading["light_raw"], 500)
        self.assertIsNone(reading["temperature_c"])

    def test_percentages_are_bounded(self):
        with self.assertRaisesRegex(ContractError, "between 0 and 100"):
            normalise_reading({"readings": {"soil_pct": 140}})

    def test_empty_sensor_payload_is_rejected(self):
        with self.assertRaisesRegex(ContractError, "at least one"):
            normalise_reading({"readings": {"soil_pct": None}})

    def test_camera_labels_remain_probable_with_confidence(self):
        camera = normalise_camera_analysis(
            {"estimated_plant_count": 2, "probable_plants": ["basil"], "visual_symptoms": ["yellowing"], "confidence": 0.72}
        )
        self.assertEqual(camera["probable_plants"], ["basil"])
        self.assertEqual(camera["confidence"], 0.72)


if __name__ == "__main__":
    unittest.main()
