"""Shared JSON contracts and validation helpers.

The project deliberately uses the Python standard library only.  Keeping the
normalisation here means serial input, HTTP input, simulation, and tests all
enter the deterministic pipeline through the same contract.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


READING_FIELDS = (
    "soil_raw",
    "soil_pct",
    "temperature_c",
    "humidity_pct",
    "light_raw",
    "light_pct",
    "mq2_raw",
    "ir_state",
    "movement_detected",
    "solar_voltage",
)

NUMERIC_FIELDS = {
    "soil_raw",
    "soil_pct",
    "temperature_c",
    "humidity_pct",
    "light_raw",
    "light_pct",
    "mq2_raw",
    "solar_voltage",
}

ALIASES = {
    "moisture_pct": "soil_pct",
    "ldr_raw": "light_raw",
}


class ContractError(ValueError):
    """Raised when an API payload does not satisfy a shared contract."""


def iso_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_timestamp(value: Any) -> str:
    if value in (None, ""):
        return iso_now()
    if not isinstance(value, str):
        raise ContractError("timestamp must be an ISO-8601 string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ContractError("timestamp must be valid ISO-8601") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def timestamp_seconds(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def _number(value: Any, field: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ContractError(f"{field} must be numeric or null")
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ContractError(f"{field} must be numeric or null") from exc
    if result != result or result in (float("inf"), float("-inf")):
        raise ContractError(f"{field} must be a finite number")
    return result


def _boolean(value: Any, field: str) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if value in (0, 1, "0", "1"):
        return bool(int(value))
    raise ContractError(f"{field} must be boolean or null")


def normalise_reading(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ContractError("request body must be a JSON object")
    nested = payload.get("readings", payload.get("current_readings", payload))
    if not isinstance(nested, dict):
        raise ContractError("readings must be a JSON object")

    source = payload.get("source", "api")
    if not isinstance(source, str) or not source.strip():
        raise ContractError("source must be a non-empty string")

    values: dict[str, Any] = {field: None for field in READING_FIELDS}
    for input_name, raw_value in nested.items():
        field = ALIASES.get(input_name, input_name)
        if field not in values:
            continue
        if field in NUMERIC_FIELDS:
            values[field] = _number(raw_value, field)
        else:
            values[field] = _boolean(raw_value, field)

    if all(values[field] is None for field in READING_FIELDS):
        raise ContractError("at least one recognised sensor reading is required")

    for pct_field in ("soil_pct", "humidity_pct", "light_pct"):
        value = values[pct_field]
        if value is not None and not 0 <= value <= 100:
            raise ContractError(f"{pct_field} must be between 0 and 100")
    if values["solar_voltage"] is not None and values["solar_voltage"] < 0:
        raise ContractError("solar_voltage cannot be negative")

    return {
        "timestamp": parse_timestamp(payload.get("timestamp")),
        "source": source.strip()[:80],
        **values,
    }


def normalise_weather(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ContractError("request body must be a JSON object")
    fields = {
        "current_temperature_c": _number(payload.get("current_temperature_c"), "current_temperature_c"),
        "humidity_pct": _number(payload.get("humidity_pct"), "humidity_pct"),
        "rain_probability_pct": _number(payload.get("rain_probability_pct"), "rain_probability_pct"),
        "cloud_cover_pct": _number(payload.get("cloud_cover_pct"), "cloud_cover_pct"),
        "forecast_max_temperature_c": _number(
            payload.get("forecast_max_temperature_c"), "forecast_max_temperature_c"
        ),
    }
    if all(value is None for value in fields.values()):
        raise ContractError("at least one weather value is required")
    for field in ("humidity_pct", "rain_probability_pct", "cloud_cover_pct"):
        if fields[field] is not None and not 0 <= fields[field] <= 100:
            raise ContractError(f"{field} must be between 0 and 100")
    return {"timestamp": parse_timestamp(payload.get("timestamp")), **fields}


def normalise_camera_analysis(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ContractError("request body must be a JSON object")
    probable = payload.get("probable_plants", [])
    symptoms = payload.get("visual_symptoms", [])
    if not isinstance(probable, list) or not all(isinstance(item, str) for item in probable):
        raise ContractError("probable_plants must be a list of strings")
    if not isinstance(symptoms, list) or not all(isinstance(item, str) for item in symptoms):
        raise ContractError("visual_symptoms must be a list of strings")
    count = payload.get("estimated_plant_count")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 0):
        raise ContractError("estimated_plant_count must be a non-negative integer or null")
    confidence = _number(payload.get("confidence"), "confidence")
    if confidence is not None and not 0 <= confidence <= 1:
        raise ContractError("confidence must be between 0 and 1")
    return {
        "image_timestamp": parse_timestamp(payload.get("image_timestamp", payload.get("timestamp"))),
        "estimated_plant_count": count,
        "probable_plants": probable,
        "visual_symptoms": symptoms,
        "confidence": confidence,
    }


def normalise_event(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ContractError("request body must be a JSON object")
    event_type = payload.get("event_type")
    if event_type not in {"watering", "moved", "pruned", "fertilised", "note"}:
        raise ContractError("event_type must be watering, moved, pruned, fertilised, or note")
    plant_id = payload.get("plant_id", "plant-1")
    if not isinstance(plant_id, str) or not plant_id.strip():
        raise ContractError("plant_id must be a non-empty string")
    details = payload.get("details", {})
    if not isinstance(details, dict):
        raise ContractError("details must be a JSON object")
    return {
        "timestamp": parse_timestamp(payload.get("timestamp")),
        "event_type": event_type,
        "plant_id": plant_id.strip()[:80],
        "details": details,
    }


def validate_question(payload: dict[str, Any]) -> tuple[str, str | None]:
    if not isinstance(payload, dict):
        raise ContractError("request body must be a JSON object")
    question = payload.get("question")
    if not isinstance(question, str) or not question.strip():
        raise ContractError("question must be a non-empty string")
    if len(question) > 500:
        raise ContractError("question must be 500 characters or fewer")
    plant_id = payload.get("plant_id")
    if plant_id is not None and (not isinstance(plant_id, str) or not plant_id.strip()):
        raise ContractError("plant_id must be a non-empty string or null")
    return question.strip(), plant_id.strip() if isinstance(plant_id, str) else None
