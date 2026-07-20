"""Evidence-first recommendations and no-network question answering."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .contracts import timestamp_seconds


PRIORITY_ORDER = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}


def _fmt(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:.1f}"
    if value is None:
        return "missing"
    return str(value).lower() if isinstance(value, bool) else str(value)


def _evidence(key: str, value: Any) -> str:
    return f"{key}={_fmt(value)}"


def _action(priority: str, plant_id: str, action: str, reason: str, evidence: list[str], confidence: float, verify_by: str) -> dict:
    return {
        "priority": priority,
        "plant_id": plant_id,
        "action": action,
        "reason": reason,
        "evidence": evidence,
        "confidence": round(max(0, min(1, confidence)), 2),
        "verify_by": verify_by,
    }


def _recently_watered(state: dict, hours: int = 2) -> bool:
    timestamp = state.get("system", {}).get("last_watering_at")
    if not timestamp:
        return False
    return datetime.now(timezone.utc).timestamp() - timestamp_seconds(timestamp) < hours * 3600


def evaluate_garden(state: dict) -> dict:
    readings = state["current_readings"]
    derived = state["derived_features"]
    weather = state["weather"]
    camera = state["camera_analysis"]
    plants = state.get("plants") or [{"plant_id": "plant-1", "light_requirement": "unknown"}]
    plant = plants[0]
    plant_id = plant.get("plant_id", "plant-1")
    actions: list[dict] = []

    gas_change = derived.get("gas_change_from_baseline_pct")
    if gas_change is not None and gas_change >= 75:
        actions.append(
            _action(
                "CRITICAL", "all", "Step away from the source, ventilate the balcony, and check for smoke or gas.",
                "The MQ2 reading has risen sharply relative to its own baseline; it is a safety signal, not an exact concentration.",
                [_evidence("gas_change_from_baseline_pct", gas_change), _evidence("mq2_raw", readings.get("mq2_raw"))],
                0.9, "Confirm with smell or visible smoke only from a safe position, then retest the MQ2 in clean air.",
            )
        )

    soil = readings.get("soil_pct")
    temperature = readings.get("temperature_c")
    humidity = readings.get("humidity_pct")
    dry_state = derived.get("soil_state") in {"dry", "very_dry"}
    falling = derived.get("soil_trend_6h") == "falling"
    heat = derived.get("temperature_state") in {"warm", "hot"}
    dry_air = derived.get("humidity_state") in {"dry", "very_dry"}
    recent_water = _recently_watered(state)
    watering_response = derived.get("last_watering_response")

    if dry_state:
        supporting = sum((falling, heat, dry_air))
        evidence = [
            _evidence("soil_pct", soil),
            _evidence("soil_state", derived.get("soil_state")),
            _evidence("soil_trend_6h", derived.get("soil_trend_6h")),
            _evidence("temperature_c", temperature),
            _evidence("humidity_pct", humidity),
        ]
        if recent_water and watering_response in {"waiting_for_post_watering_data", "unchanged_check_sensor", "small_change"}:
            actions.append(
                _action(
                    "MEDIUM", plant_id, "Do not add more water yet; check probe contact and measure again.",
                    "The pot reads dry despite a recent watering event, so sensor placement or delayed absorption must be ruled out first.",
                    evidence + [_evidence("last_watering_response", watering_response)], 0.78,
                    "Push the probe into representative soil, wait 20 minutes, and confirm whether moisture rises.",
                )
            )
        else:
            priority = "HIGH" if (soil is not None and soil < 20) or supporting >= 2 else "MEDIUM"
            confidence = 0.9 if supporting >= 2 else 0.66
            rain = weather.get("rain_probability_pct")
            reason = "Dry soil is supported by the recent trend and balcony stress signals." if supporting >= 2 else (
                "The calibrated soil reading is dry, but there is limited supporting context, so use a measured amount and verify."
            )
            if rain is not None and rain >= 60:
                reason += " Rain is forecast, but balcony exposure is unknown."
                evidence.append(_evidence("rain_probability_pct", rain))
            actions.append(
                _action(
                    priority, plant_id, "Give the pot a measured drink, then log the watering event.", reason, evidence,
                    confidence, "Check that soil moisture rises by at least 5 percentage points within 20–60 minutes.",
                )
            )

    if derived.get("temperature_state") == "hot":
        if not any(action["priority"] == "HIGH" and action["plant_id"] == plant_id for action in actions):
            actions.append(
                _action(
                    "HIGH" if dry_air else "MEDIUM", plant_id,
                    "Give the plant temporary afternoon shade and check leaf temperature.",
                    "Balcony heat is high" + (" and the air is dry." if dry_air else "."),
                    [_evidence("temperature_c", temperature), _evidence("humidity_pct", humidity), _evidence("soil_pct", soil)],
                    0.84 if dry_air else 0.68,
                    "Recheck for curling or drooping after 30 minutes in filtered light.",
                )
            )

    symptoms = {symptom.lower() for symptom in camera.get("visual_symptoms", [])}
    if symptoms.intersection({"wilting", "wilted"}) and derived.get("soil_state") in {"moist", "very_wet"}:
        actions.append(
            _action(
                "MEDIUM", plant_id, "Inspect roots, drainage, and heat exposure before watering.",
                "Probable wilting and wet soil conflict, which can indicate heat/root stress, overwatering, or an uncertain image result.",
                [_evidence("camera_symptoms", ",".join(sorted(symptoms))), _evidence("soil_state", derived.get("soil_state")),
                 _evidence("camera_confidence", camera.get("confidence"))],
                min(0.75, camera.get("confidence") or 0.5),
                "Confirm wilting in person and check whether the pot drains freely and the stem base is firm.",
            )
        )
    elif symptoms.intersection({"yellowing", "yellow leaves", "spots", "damage"}):
        actions.append(
            _action(
                "MEDIUM", plant_id, "Inspect both sides of affected leaves and isolate the likely cause before treatment.",
                "The camera analysis reports a probable visible symptom, but image-based diagnosis is not certain.",
                [_evidence("camera_symptoms", ",".join(sorted(symptoms))), _evidence("camera_confidence", camera.get("confidence"))],
                min(0.7, camera.get("confidence") or 0.45),
                "Check in daylight for pests, spreading spots, or uniform yellowing and capture a closer image.",
            )
        )

    if derived.get("soil_state") == "very_wet" and not symptoms.intersection({"wilting", "wilted"}):
        actions.append(
            _action(
                "MEDIUM", plant_id, "Pause watering and verify that the pot drains freely.",
                "The calibrated soil reading is very wet, so more water could reduce root aeration.",
                [_evidence("soil_pct", soil), _evidence("soil_trend_6h", derived.get("soil_trend_6h"))],
                0.82, "Check the drainage hole and confirm the reading falls gradually over the next 6–12 hours.",
            )
        )

    light = derived.get("light_exposure_today")
    requirement = str(plant.get("light_requirement", "unknown")).lower()
    if light == "low" and requirement in {"bright", "full_sun", "high", "bright_indirect"}:
        actions.append(
            _action(
                "MEDIUM", plant_id, "Test a brighter balcony spot before permanently moving the pot.",
                "Accumulated daily light is low for the plant profile; this conclusion does not rely on one LDR reading.",
                [_evidence("light_exposure_today", light), _evidence("light_requirement", requirement),
                 _evidence("light_samples_today", state["rolling_statistics_6h"].get("light_samples_today"))],
                0.76, "Compare three days of accumulated light at the new and current spots, then check leaf response.",
            )
        )

    if readings.get("movement_detected"):
        actions.append(
            _action(
                "LOW", plant_id, "Check that the pot is stable and has not been knocked or tilted.",
                "The movement channel recorded recent disturbance.", [_evidence("movement_detected", True)], 0.7,
                "Inspect the pot position and confirm the next movement reading returns to false.",
            )
        )

    for fault in derived.get("suspected_sensor_faults", []):
        actions.append(
            _action(
                "LOW", plant_id, "Inspect and retest the relevant sensor before acting on that channel alone.",
                f"The deterministic fault check flagged {fault.replace('_', ' ')}.", [_evidence("suspected_sensor_fault", fault)],
                0.8, "Compare against a manual observation or a second sensor after reseating the connection.",
            )
        )

    # De-duplicate repeated sensor-fault actions while retaining their evidence.
    unique: list[dict] = []
    for action in actions:
        duplicate = next((item for item in unique if item["action"] == action["action"]), None)
        if duplicate:
            duplicate["evidence"].extend(item for item in action["evidence"] if item not in duplicate["evidence"])
        else:
            unique.append(action)
    unique.sort(key=lambda action: PRIORITY_ORDER[action["priority"]])

    top = unique[0] if unique else None
    if top:
        summary = f"{top['priority'].title()} priority: {top['action']}"
    elif readings.get("soil_pct") is None:
        summary = "Garden status is waiting for enough sensor data."
    else:
        summary = "No immediate action is indicated; keep monitoring the trend."
    return {
        "summary": summary,
        "priority_actions": unique,
        "contradictions": state.get("contradictions", []),
        "missing_information": state.get("missing_information", []),
        "possible_sensor_faults": derived.get("suspected_sensor_faults", []),
    }


def _answer_text(question: str, state: dict, evaluation: dict) -> str:
    query = question.lower()
    readings = state["current_readings"]
    derived = state["derived_features"]
    actions = evaluation["priority_actions"]
    top = actions[0] if actions else None
    if "attention first" in query or "which plant" in query:
        return f"Start with {top['plant_id']}: {top['action']}" if top else "No plant currently stands out as needing urgent attention."
    if "water" in query:
        watering = next((action for action in actions if "water" in action["action"].lower() or "drink" in action["action"].lower()), None)
        if watering:
            return f"{watering['action']} {watering['reason']}"
        if readings.get("soil_pct") is None:
            return "I cannot tell yet because calibrated soil moisture is missing. Check the soil manually and collect a probe reading."
        return f"Do not water automatically now; soil is {derived['soil_state']} at {_fmt(readings['soil_pct'])}%."
    if "light" in query or "move" in query or "location" in query:
        light_action = next((action for action in actions if "spot" in action["action"].lower() or "shade" in action["action"].lower()), None)
        if light_action:
            return f"{light_action['action']} {light_action['reason']}"
        return f"Today's accumulated light is {derived['light_exposure_today']}. Do not move the pot based on one instantaneous LDR value."
    if "unhealthy" in query or "yellow" in query or "wilt" in query or "spot" in query:
        symptoms = state["camera_analysis"].get("visual_symptoms", [])
        if symptoms:
            return "The camera suggests " + ", ".join(symptoms) + ", but this is probable rather than certain. " + (
                top["reason"] if top else "Inspect the leaves and compare with moisture and heat readings."
            )
        return "No camera symptom is available, so the cause cannot be narrowed down yet. Add a clear leaf image and inspect for pests or drainage issues."
    if "hot" in query or "dry" in query:
        return (
            f"Balcony air is {derived['temperature_state']} and humidity is {derived['humidity_state']}; "
            f"soil is {derived['soil_state']} with a {derived['soil_trend_6h']} six-hour trend."
        )
    if "watering improve" in query or "after watering" in query:
        response = derived["last_watering_response"]
        delta = state["rolling_statistics_6h"].get("watering_response_delta_pct")
        return f"The last watering response is {response}" + (f", with a {delta:+.1f} point soil-moisture change." if delta is not None else ".")
    if "fault" in query or "abnormal" in query or "sensor" in query:
        faults = evaluation["possible_sensor_faults"]
        return "Possible sensor faults: " + ", ".join(faults) + "." if faults else "No deterministic sensor fault is currently flagged."
    if "yesterday" in query or "what changed" in query:
        changes = state["rolling_statistics_6h"].get("changes_since_yesterday", {})
        known = [f"{key.replace('_', ' ')} {value:+.1f}" for key, value in changes.items() if value is not None]
        return "Compared with roughly this time yesterday: " + ", ".join(known) + "." if known else "There is not enough data from roughly this time yesterday to compare yet."
    return top["action"] + " " + top["reason"] if top else "No action is required now; continue monitoring and collect the missing inputs listed below."


def answer_question(question: str, state: dict) -> dict:
    evaluation = evaluate_garden(state)
    top_priority = evaluation["priority_actions"][0]["priority"] if evaluation["priority_actions"] else "NONE"
    next_check = {"CRITICAL": 5, "HIGH": 20, "MEDIUM": 30, "LOW": 120, "NONE": 240}[top_priority]
    if state["current_readings"].get("soil_pct") is None:
        next_measurement = "Collect a calibrated soil-moisture reading from the instrumented pot."
    elif state["camera_analysis"].get("image_timestamp") is None:
        next_measurement = "Capture a well-lit plant image for probable symptom analysis."
    elif state["weather"].get("forecast_max_temperature_c") is None:
        next_measurement = "Add current weather and today's forecast maximum temperature."
    else:
        next_measurement = "Collect the next scheduled sensor reading and compare the trend."
    return {
        "summary": evaluation["summary"],
        "priority_actions": evaluation["priority_actions"],
        "answer_to_question": _answer_text(question, state, evaluation),
        "contradictions": evaluation["contradictions"],
        "missing_information": evaluation["missing_information"],
        "possible_sensor_faults": evaluation["possible_sensor_faults"],
        "next_measurement": next_measurement,
        "next_check_minutes": next_check,
        "engine": "deterministic",
    }
