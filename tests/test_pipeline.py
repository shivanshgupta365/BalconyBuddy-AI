from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))

from balcony_buddy.analysis import build_garden_state
from balcony_buddy.contracts import normalise_camera_analysis, normalise_event, normalise_reading, normalise_weather
from balcony_buddy.rules import answer_question
from balcony_buddy.storage import Storage


def iso(at: datetime) -> str:
    return at.isoformat().replace("+00:00", "Z")


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.storage = Storage(Path(self.temp.name) / "test.sqlite")
        self.now = datetime.now(timezone.utc).replace(microsecond=0)

    def tearDown(self):
        self.temp.cleanup()

    def add_reading(self, at: datetime, **readings):
        self.storage.save_reading(normalise_reading({"timestamp": iso(at), "source": "test", "readings": readings}))

    def test_dry_heat_and_falling_moisture_produce_high_priority(self):
        for index in range(12):
            self.add_reading(
                self.now - timedelta(minutes=(11 - index) * 20),
                soil_pct=36 - index * 1.5,
                soil_raw=662 + index * 15,
                temperature_c=33 + index * 0.25,
                humidity_pct=43 - index,
                light_pct=70,
            )
        state = build_garden_state(self.storage, now=self.now)
        response = answer_question("What should I do today?", state)
        self.assertEqual(response["priority_actions"][0]["priority"], "HIGH")
        self.assertIn("measured drink", response["priority_actions"][0]["action"])
        self.assertGreaterEqual(len(response["priority_actions"][0]["evidence"]), 4)

    def test_recent_watering_without_response_checks_probe(self):
        event_at = self.now - timedelta(minutes=40)
        for index in range(10):
            self.add_reading(self.now - timedelta(minutes=(9 - index) * 10), soil_pct=24, soil_raw=782)
        self.storage.save_event(
            normalise_event({"timestamp": iso(event_at), "event_type": "watering", "plant_id": "plant-1"})
        )
        state = build_garden_state(self.storage, now=self.now)
        response = answer_question("Does this need water?", state)
        self.assertEqual(state["derived_features"]["last_watering_response"], "unchanged_check_sensor")
        self.assertIn("Do not add more water", response["answer_to_question"])
        self.assertIn("soil_did_not_respond_to_watering", response["possible_sensor_faults"])

    def test_wet_soil_and_probable_wilting_are_explicitly_contradictory(self):
        for index in range(8):
            self.add_reading(self.now - timedelta(minutes=(7 - index) * 10), soil_pct=90, soil_raw=120, temperature_c=34, humidity_pct=64)
        self.storage.save_camera_analysis(
            normalise_camera_analysis(
                {"image_timestamp": iso(self.now), "visual_symptoms": ["wilting"], "confidence": 0.65}
            )
        )
        state = build_garden_state(self.storage, now=self.now)
        response = answer_question("Why is it unhealthy?", state)
        self.assertTrue(state["contradictions"])
        self.assertIn("roots", response["priority_actions"][0]["action"].lower())
        self.assertLessEqual(response["priority_actions"][0]["confidence"], 0.65)

    def test_rain_forecast_does_not_count_as_balcony_watering(self):
        for index in range(8):
            self.add_reading(self.now - timedelta(minutes=(7 - index) * 20), soil_pct=28, soil_raw=742, temperature_c=31, humidity_pct=45)
        self.storage.save_weather(normalise_weather({"timestamp": iso(self.now), "rain_probability_pct": 85}))
        state = build_garden_state(self.storage, now=self.now)
        response = answer_question("Should I water?", state)
        self.assertTrue(any("balcony exposure" in item.lower() for item in response["contradictions"]))
        self.assertTrue(any("rain_probability_pct=85.0" in item for item in response["priority_actions"][0]["evidence"]))

    def test_no_data_is_not_reported_as_normal(self):
        state = build_garden_state(self.storage, now=self.now)
        response = answer_question("Does this need water?", state)
        self.assertEqual(state["derived_features"]["soil_state"], "unknown")
        self.assertIn("calibrated soil moisture", response["missing_information"])
        self.assertIn("cannot tell", response["answer_to_question"].lower())


if __name__ == "__main__":
    unittest.main()
