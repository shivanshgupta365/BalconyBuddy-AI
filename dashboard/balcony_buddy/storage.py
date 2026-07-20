"""SQLite persistence for readings, context, events, and evidence logs."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from .profiles import default_profiles


SCHEMA = """
CREATE TABLE IF NOT EXISTS readings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    source TEXT NOT NULL,
    soil_raw REAL,
    soil_pct REAL,
    temperature_c REAL,
    humidity_pct REAL,
    light_raw REAL,
    light_pct REAL,
    mq2_raw REAL,
    ir_state INTEGER,
    movement_detected INTEGER,
    solar_voltage REAL,
    raw_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS readings_timestamp_idx ON readings(timestamp);

CREATE TABLE IF NOT EXISTS weather (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    current_temperature_c REAL,
    humidity_pct REAL,
    rain_probability_pct REAL,
    cloud_cover_pct REAL,
    forecast_max_temperature_c REAL,
    raw_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS weather_timestamp_idx ON weather(timestamp);

CREATE TABLE IF NOT EXISTS camera_analyses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    image_timestamp TEXT NOT NULL,
    estimated_plant_count INTEGER,
    probable_plants_json TEXT NOT NULL,
    visual_symptoms_json TEXT NOT NULL,
    confidence REAL,
    raw_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS camera_timestamp_idx ON camera_analyses(image_timestamp);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    event_type TEXT NOT NULL,
    plant_id TEXT NOT NULL,
    details_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_timestamp_idx ON events(timestamp);

CREATE TABLE IF NOT EXISTS profiles (
    profile_key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS recommendation_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    question TEXT,
    engine TEXT NOT NULL,
    summary TEXT NOT NULL,
    response_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS recommendations_timestamp_idx ON recommendation_logs(timestamp);
"""


class Storage:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialise()

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def initialise(self) -> None:
        with self.connect() as connection:
            connection.executescript(SCHEMA)
            existing = connection.execute("SELECT COUNT(*) FROM profiles").fetchone()[0]
            if existing == 0:
                for key, value in default_profiles().items():
                    connection.execute(
                        "INSERT INTO profiles(profile_key, value_json) VALUES (?, ?)",
                        (key, json.dumps(value)),
                    )

    def save_reading(self, reading: dict[str, Any]) -> int:
        fields = (
            "timestamp", "source", "soil_raw", "soil_pct", "temperature_c", "humidity_pct",
            "light_raw", "light_pct", "mq2_raw", "ir_state", "movement_detected", "solar_voltage",
        )
        values = [reading.get(field) for field in fields]
        with self.connect() as connection:
            cursor = connection.execute(
                f"INSERT INTO readings({', '.join(fields)}, raw_json) VALUES ({', '.join('?' for _ in fields)}, ?)",
                (*values, json.dumps(reading)),
            )
            return int(cursor.lastrowid)

    def save_weather(self, weather: dict[str, Any]) -> int:
        fields = (
            "timestamp", "current_temperature_c", "humidity_pct", "rain_probability_pct",
            "cloud_cover_pct", "forecast_max_temperature_c",
        )
        with self.connect() as connection:
            cursor = connection.execute(
                f"INSERT INTO weather({', '.join(fields)}, raw_json) VALUES ({', '.join('?' for _ in fields)}, ?)",
                (*(weather.get(field) for field in fields), json.dumps(weather)),
            )
            return int(cursor.lastrowid)

    def save_camera_analysis(self, camera: dict[str, Any]) -> int:
        with self.connect() as connection:
            cursor = connection.execute(
                """INSERT INTO camera_analyses(
                    image_timestamp, estimated_plant_count, probable_plants_json,
                    visual_symptoms_json, confidence, raw_json
                ) VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    camera["image_timestamp"], camera.get("estimated_plant_count"),
                    json.dumps(camera.get("probable_plants", [])),
                    json.dumps(camera.get("visual_symptoms", [])), camera.get("confidence"),
                    json.dumps(camera),
                ),
            )
            return int(cursor.lastrowid)

    def save_event(self, event: dict[str, Any]) -> int:
        with self.connect() as connection:
            cursor = connection.execute(
                "INSERT INTO events(timestamp, event_type, plant_id, details_json) VALUES (?, ?, ?, ?)",
                (event["timestamp"], event["event_type"], event["plant_id"], json.dumps(event.get("details", {}))),
            )
            return int(cursor.lastrowid)

    def latest_reading(self) -> dict[str, Any] | None:
        return self._one("SELECT * FROM readings ORDER BY timestamp DESC, id DESC LIMIT 1")

    def latest_weather(self) -> dict[str, Any] | None:
        return self._one("SELECT * FROM weather ORDER BY timestamp DESC, id DESC LIMIT 1")

    def latest_camera_analysis(self) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM camera_analyses ORDER BY image_timestamp DESC, id DESC LIMIT 1")
        if not row:
            return None
        return {
            "image_timestamp": row["image_timestamp"],
            "estimated_plant_count": row["estimated_plant_count"],
            "probable_plants": json.loads(row["probable_plants_json"]),
            "visual_symptoms": json.loads(row["visual_symptoms_json"]),
            "confidence": row["confidence"],
        }

    def readings_between(self, start: str, end: str, limit: int = 5000) -> list[dict[str, Any]]:
        return self._many(
            "SELECT * FROM readings WHERE timestamp >= ? AND timestamp <= ? ORDER BY timestamp ASC LIMIT ?",
            (start, end, limit),
        )

    def events_between(self, start: str, end: str, limit: int = 500) -> list[dict[str, Any]]:
        rows = self._many(
            "SELECT * FROM events WHERE timestamp >= ? AND timestamp <= ? ORDER BY timestamp ASC LIMIT ?",
            (start, end, limit),
        )
        for row in rows:
            row["details"] = json.loads(row.pop("details_json"))
        return rows

    def count_readings(self) -> int:
        with self.connect() as connection:
            return int(connection.execute("SELECT COUNT(*) FROM readings").fetchone()[0])

    def get_profiles(self) -> dict[str, Any]:
        with self.connect() as connection:
            rows = connection.execute("SELECT profile_key, value_json FROM profiles").fetchall()
        return {row["profile_key"]: json.loads(row["value_json"]) for row in rows}

    def save_profiles(self, profiles: dict[str, Any]) -> None:
        allowed = {"location", "spots", "plants"}
        with self.connect() as connection:
            for key, value in profiles.items():
                if key not in allowed:
                    continue
                connection.execute(
                    """INSERT INTO profiles(profile_key, value_json, updated_at)
                    VALUES (?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(profile_key) DO UPDATE SET value_json=excluded.value_json, updated_at=CURRENT_TIMESTAMP""",
                    (key, json.dumps(value)),
                )

    def save_recommendation_log(
        self, timestamp: str, question: str | None, engine: str, response: dict[str, Any]
    ) -> int:
        with self.connect() as connection:
            cursor = connection.execute(
                """INSERT INTO recommendation_logs(timestamp, question, engine, summary, response_json)
                VALUES (?, ?, ?, ?, ?)""",
                (timestamp, question, engine, response.get("summary", ""), json.dumps(response)),
            )
            return int(cursor.lastrowid)

    def recommendation_logs(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._many(
            "SELECT id, timestamp, question, engine, summary, response_json FROM recommendation_logs ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        for row in rows:
            row["response"] = json.loads(row.pop("response_json"))
        return rows

    def _one(self, sql: str, parameters: tuple = ()) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute(sql, parameters).fetchone()
        return dict(row) if row else None

    def _many(self, sql: str, parameters: tuple = ()) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(sql, parameters).fetchall()
        return [dict(row) for row in rows]
