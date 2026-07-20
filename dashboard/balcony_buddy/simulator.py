"""Deterministic simulated-data mode used before every sensor is connected."""

from __future__ import annotations

import math
import random
import threading
from datetime import datetime, timedelta, timezone

from .contracts import iso_now, normalise_reading, normalise_weather


SCENARIOS = {"normal", "drying", "heatwave", "sensor_fault"}


def simulated_values(at: datetime, scenario: str = "normal", seed: int | None = None) -> dict:
    rng = random.Random(seed if seed is not None else int(at.timestamp() // 120))
    hour = at.hour + at.minute / 60
    daylight = max(0.0, math.sin(math.pi * (hour - 6) / 12))
    temperature = 23 + 8 * daylight + rng.uniform(-0.5, 0.5)
    humidity = 70 - 22 * daylight + rng.uniform(-1.5, 1.5)
    age_hours = (at.timestamp() / 3600) % 24
    soil = 61 - age_hours * 0.55 + rng.uniform(-0.8, 0.8)
    mq2 = 122 + rng.uniform(-4, 4)

    if scenario == "drying":
        soil -= 28
        temperature += 3
        humidity -= 9
    elif scenario == "heatwave":
        soil -= 18
        temperature += 10
        humidity -= 16
    elif scenario == "sensor_fault":
        soil = 42

    soil = max(0, min(100, soil))
    return normalise_reading(
        {
            "timestamp": at.isoformat().replace("+00:00", "Z"),
            "source": f"simulator:{scenario}",
            "readings": {
                "soil_raw": round(1023 - (soil / 100) * 1003),
                "soil_pct": round(soil, 1),
                "temperature_c": round(temperature, 1),
                "humidity_pct": round(max(10, min(100, humidity)), 1),
                "light_raw": round(daylight * 900 + rng.uniform(0, 20)),
                "light_pct": round(daylight * 92, 1),
                "mq2_raw": round(mq2, 1),
                "ir_state": False,
                "movement_detected": rng.random() < 0.015,
                "solar_voltage": round(daylight * 5.4, 2),
            },
        }
    )


def seed_history(storage, hours: int = 30, scenario: str = "normal") -> None:
    now = datetime.now(timezone.utc)
    for minutes_ago in range(hours * 60, 0, -15):
        at = now - timedelta(minutes=minutes_ago)
        storage.save_reading(simulated_values(at, scenario, seed=minutes_ago))
    storage.save_weather(
        normalise_weather(
            {
                "timestamp": iso_now(),
                "current_temperature_c": 29,
                "humidity_pct": 55,
                "rain_probability_pct": 24,
                "cloud_cover_pct": 31,
                "forecast_max_temperature_c": 33,
            }
        )
    )


class SimulationController:
    def __init__(self, storage, interval_seconds: float = 10.0):
        self.storage = storage
        self.interval_seconds = interval_seconds
        self.enabled = False
        self.scenario = "normal"
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self, enabled: bool = True, scenario: str = "normal") -> None:
        self.enabled = enabled
        self.set_scenario(scenario)
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, daemon=True, name="balcony-simulator")
            self._thread.start()

    def stop(self) -> None:
        self.enabled = False
        self._stop.set()

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)

    def set_scenario(self, scenario: str) -> None:
        if scenario not in SCENARIOS:
            raise ValueError(f"scenario must be one of: {', '.join(sorted(SCENARIOS))}")
        self.scenario = scenario

    def status(self) -> dict:
        return {"enabled": self.enabled, "scenario": self.scenario, "interval_seconds": self.interval_seconds}

    def _run(self) -> None:
        while not self._stop.wait(self.interval_seconds):
            if self.enabled:
                self.storage.save_reading(simulated_values(datetime.now(timezone.utc), self.scenario))
