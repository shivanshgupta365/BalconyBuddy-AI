"""Deterministic sensor fusion and compact garden-state generation."""

from __future__ import annotations

import statistics
from datetime import datetime, timedelta, timezone
from typing import Any

from .contracts import READING_FIELDS, iso_now, timestamp_seconds


IST = timezone(timedelta(hours=5, minutes=30))


def _iso(at: datetime) -> str:
    return at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _values(rows: list[dict], field: str) -> list[float]:
    return [float(row[field]) for row in rows if row.get(field) is not None]


def _round(value: float | None, digits: int = 1) -> float | None:
    return round(value, digits) if value is not None else None


def _state(value: float | None, bands: list[tuple[float, str]], fallback: str) -> str:
    if value is None:
        return "unknown"
    for upper, label in bands:
        if value < upper:
            return label
    return fallback


def _trend(rows: list[dict], field: str, minimum_delta: float) -> tuple[str, float | None]:
    values = _values(rows, field)
    if len(values) < 4:
        return "unknown", None
    window = max(2, len(values) // 3)
    delta = statistics.fmean(values[-window:]) - statistics.fmean(values[:window])
    if delta > minimum_delta:
        return "rising", round(delta, 1)
    if delta < -minimum_delta:
        return "falling", round(delta, 1)
    return "stable", round(delta, 1)


def _rolling_stats(rows: list[dict]) -> dict[str, dict[str, float | int | None]]:
    result: dict[str, dict[str, float | int | None]] = {}
    for field in READING_FIELDS:
        if field in {"ir_state", "movement_detected"}:
            continue
        values = _values(rows, field)
        if not values:
            result[field] = {"average": None, "minimum": None, "maximum": None, "samples": 0}
            continue
        result[field] = {
            "average": round(statistics.fmean(values), 2),
            "minimum": round(min(values), 2),
            "maximum": round(max(values), 2),
            "samples": len(values),
        }
    return result


def _light_exposure(rows: list[dict], now: datetime) -> tuple[str, float | None, int]:
    local_now = now.astimezone(IST)
    local_midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    points: list[tuple[float, float]] = []
    for row in rows:
        timestamp = timestamp_seconds(row["timestamp"])
        if timestamp < local_midnight.timestamp():
            continue
        value = row.get("light_pct")
        if value is None and row.get("light_raw") is not None:
            value = max(0.0, min(100.0, float(row["light_raw"]) / 1023 * 100))
        if value is not None:
            points.append((timestamp, float(value)))
    if len(points) < 4:
        return "unknown", None, len(points)
    exposure = 0.0
    for previous, current in zip(points, points[1:]):
        elapsed_hours = min((current[0] - previous[0]) / 3600, 0.5)
        if elapsed_hours > 0:
            exposure += ((previous[1] + current[1]) / 2) * elapsed_hours
    if local_now.hour < 9:
        label = "building"
    elif exposure < 220:
        label = "low"
    elif exposure < 500:
        label = "moderate"
    else:
        label = "high"
    return label, round(exposure, 1), len(points)


def _gas_baseline(rows: list[dict], current: float | None) -> tuple[float | None, float | None]:
    values = _values(rows[:-3] if len(rows) > 3 else [], "mq2_raw")
    if current is None or len(values) < 8:
        return None, None
    baseline = statistics.median(values)
    if baseline <= 0:
        return round(baseline, 1), None
    return round(baseline, 1), round((current - baseline) / baseline * 100, 1)


def _watering_response(rows: list[dict], events: list[dict]) -> tuple[str, float | None, str | None]:
    watering = next((event for event in reversed(events) if event["event_type"] == "watering"), None)
    if not watering:
        return "unknown", None, None
    event_seconds = timestamp_seconds(watering["timestamp"])
    pre = [
        float(row["soil_pct"])
        for row in rows
        if row.get("soil_pct") is not None and event_seconds - 3600 <= timestamp_seconds(row["timestamp"]) <= event_seconds
    ]
    post = [
        float(row["soil_pct"])
        for row in rows
        if row.get("soil_pct") is not None and event_seconds + 300 <= timestamp_seconds(row["timestamp"]) <= event_seconds + 5400
    ]
    if not pre or not post:
        return "waiting_for_post_watering_data", None, watering["timestamp"]
    delta = statistics.fmean(post[-3:]) - statistics.fmean(pre[-3:])
    if delta >= 5:
        state = "improved"
    elif delta <= -3:
        state = "decreased_after_watering"
    elif abs(delta) < 2:
        state = "unchanged_check_sensor"
    else:
        state = "small_change"
    return state, round(delta, 1), watering["timestamp"]


def _faults(current: dict, rows_6h: list[dict], watering_response: str) -> list[str]:
    faults: list[str] = []
    if current.get("temperature_c") is not None and not -10 <= current["temperature_c"] <= 60:
        faults.append("temperature_out_of_physical_range")
    if current.get("soil_raw") is not None and not 0 <= current["soil_raw"] <= 1100:
        faults.append("soil_raw_out_of_range")
    if current.get("light_raw") is not None and not 0 <= current["light_raw"] <= 1100:
        faults.append("light_raw_out_of_range")
    soil_values = _values(rows_6h, "soil_pct")
    if len(soil_values) >= 8 and max(soil_values) - min(soil_values) < 0.3:
        faults.append("soil_sensor_may_be_stuck")
    if current.get("soil_raw") is not None and current.get("soil_pct") is not None:
        expected = 100 * (1023 - current["soil_raw"]) / 1003
        if abs(expected - current["soil_pct"]) > 25:
            faults.append("soil_calibration_mismatch")
    if watering_response == "unchanged_check_sensor":
        faults.append("soil_did_not_respond_to_watering")
    return list(dict.fromkeys(faults))


def _missing(current: dict, weather: dict, camera: dict) -> list[str]:
    labels = {
        "soil_pct": "calibrated soil moisture",
        "temperature_c": "air temperature",
        "humidity_pct": "air humidity",
        "light_raw": "light reading",
        "mq2_raw": "MQ2 relative gas reading",
        "ir_state": "IR presence or water-level reading",
        "movement_detected": "movement reading",
        "solar_voltage": "solar voltage",
    }
    missing = [label for field, label in labels.items() if current.get(field) is None]
    if weather.get("current_temperature_c") is None:
        missing.append("external weather")
    if camera.get("image_timestamp") is None:
        missing.append("camera analysis")
    return missing


def _contradictions(current: dict, weather: dict, camera: dict, derived: dict) -> list[str]:
    contradictions: list[str] = []
    symptoms = {symptom.lower() for symptom in camera.get("visual_symptoms", [])}
    if symptoms.intersection({"wilting", "wilted"}) and derived["soil_state"] in {"moist", "very_wet"}:
        contradictions.append(
            "Probable visual wilting conflicts with wet soil; consider heat/root stress, overwatering, or image uncertainty."
        )
    inside = current.get("temperature_c")
    outside = weather.get("current_temperature_c")
    if inside is not None and outside is not None and abs(inside - outside) >= 10:
        contradictions.append(
            "Balcony and weather temperatures differ by at least 10°C; this may be a real microclimate or a sensor issue."
        )
    if current.get("soil_pct") is not None and current.get("soil_raw") is not None:
        expected = 100 * (1023 - current["soil_raw"]) / 1003
        if abs(expected - current["soil_pct"]) > 25:
            contradictions.append("Raw and calibrated soil readings do not agree with the configured calibration range.")
    if weather.get("rain_probability_pct") is not None and weather["rain_probability_pct"] >= 60:
        contradictions.append("Rain is forecast, but balcony exposure is unknown, so rainfall cannot be counted as watering.")
    return contradictions


def _changes_since_yesterday(rows: list[dict], now: datetime, current: dict) -> dict[str, float | None]:
    target = now.timestamp() - 24 * 3600
    comparison = [row for row in rows if abs(timestamp_seconds(row["timestamp"]) - target) <= 90 * 60]
    result: dict[str, float | None] = {}
    for field in ("soil_pct", "temperature_c", "humidity_pct", "light_pct", "mq2_raw"):
        current_value = current.get(field)
        prior = _values(comparison, field)
        result[field] = _round(current_value - statistics.fmean(prior), 1) if current_value is not None and prior else None
    return result


def build_garden_state(storage, now: datetime | None = None, user_question: str = "What should I do today?") -> dict:
    now = now or datetime.now(timezone.utc)
    latest = storage.latest_reading() or {}
    start_30h = _iso(now - timedelta(hours=30))
    end = _iso(now + timedelta(minutes=1))
    rows = storage.readings_between(start_30h, end)
    rows_6h = [row for row in rows if timestamp_seconds(row["timestamp"]) >= now.timestamp() - 6 * 3600]
    events = storage.events_between(_iso(now - timedelta(days=7)), end)
    profiles = storage.get_profiles()

    current = {field: latest.get(field) for field in READING_FIELDS}
    for boolean_field in ("ir_state", "movement_detected"):
        if current[boolean_field] is not None:
            current[boolean_field] = bool(current[boolean_field])
    weather_row = storage.latest_weather() or {}
    weather = {
        "current_temperature_c": weather_row.get("current_temperature_c"),
        "humidity_pct": weather_row.get("humidity_pct"),
        "rain_probability_pct": weather_row.get("rain_probability_pct"),
        "cloud_cover_pct": weather_row.get("cloud_cover_pct"),
        "forecast_max_temperature_c": weather_row.get("forecast_max_temperature_c"),
    }
    camera = storage.latest_camera_analysis() or {
        "image_timestamp": None,
        "estimated_plant_count": None,
        "probable_plants": [],
        "visual_symptoms": [],
        "confidence": None,
    }

    soil_trend, soil_delta = _trend(rows_6h, "soil_pct", 3)
    temperature_trend, temperature_delta = _trend(rows_6h, "temperature_c", 1.5)
    humidity_trend, humidity_delta = _trend(rows_6h, "humidity_pct", 4)
    light_state, light_units, light_samples = _light_exposure(rows, now)
    # Never compare a newly connected physical MQ2 against simulated data (or
    # against another source). Each source must establish its own relative
    # baseline before change detection becomes available.
    current_source = latest.get("source")
    gas_rows = [row for row in rows if row.get("source") == current_source]
    gas_baseline, gas_change = _gas_baseline(gas_rows, current.get("mq2_raw"))
    watering_response, watering_delta, last_watered_at = _watering_response(rows, events)

    derived = {
        "soil_state": _state(
            current.get("soil_pct"),
            [(20, "very_dry"), (35, "dry"), (70, "adequate"), (85, "moist")],
            "very_wet",
        ),
        "soil_trend_6h": soil_trend,
        "temperature_state": _state(
            current.get("temperature_c"), [(12, "cold"), (30, "comfortable"), (35, "warm")], "hot"
        ),
        "humidity_state": _state(
            current.get("humidity_pct"), [(30, "very_dry"), (45, "dry"), (75, "comfortable"), (85, "humid")], "very_humid"
        ),
        "light_exposure_today": light_state,
        "gas_change_from_baseline_pct": gas_change,
        "last_watering_response": watering_response,
        "suspected_sensor_faults": [],
    }
    derived["suspected_sensor_faults"] = _faults(current, rows_6h, watering_response)

    plants = profiles.get("plants", [])
    for plant in plants:
        plant_events = [event for event in events if event["plant_id"] == plant["plant_id"]]
        last_plant_watering = next(
            (event["timestamp"] for event in reversed(plant_events) if event["event_type"] == "watering"), None
        )
        plant["last_watered_at"] = last_plant_watering or plant.get("last_watered_at")
        plant["recent_actions"] = [
            {"timestamp": event["timestamp"], "event_type": event["event_type"], "details": event["details"]}
            for event in plant_events[-5:]
        ]

    rolling = _rolling_stats(rows_6h)
    rolling.update(
        {
            "soil_change_6h_pct": soil_delta,
            "temperature_change_6h_c": temperature_delta,
            "humidity_change_6h_pct": humidity_delta,
            "temperature_trend_6h": temperature_trend,
            "humidity_trend_6h": humidity_trend,
            "light_exposure_relative_pct_hours": light_units,
            "light_samples_today": light_samples,
            "mq2_baseline_raw": gas_baseline,
            "watering_response_delta_pct": watering_delta,
            "changes_since_yesterday": _changes_since_yesterday(rows, now, current),
        }
    )

    source = latest.get("source")
    state = {
        "timestamp": _iso(now),
        "location": profiles.get("location", {}),
        "current_readings": current,
        "derived_features": derived,
        "weather": weather,
        "camera_analysis": camera,
        "plants": plants,
        "spots": profiles.get("spots", []),
        "user_question": user_question,
        "contradictions": [],
        "missing_information": [],
        "rolling_statistics_6h": rolling,
        "system": {
            "data_mode": "simulated" if source and source.startswith("simulator:") else ("live" if source else "waiting"),
            "latest_source": source,
            "latest_reading_at": latest.get("timestamp"),
            "last_watering_at": last_watered_at,
            "readings_30h": len(rows),
        },
    }
    state["contradictions"] = _contradictions(current, weather, camera, derived)
    state["missing_information"] = _missing(current, weather, camera)
    return state
