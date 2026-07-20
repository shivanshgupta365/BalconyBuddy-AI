# Balcony Buddy local contracts

All endpoints return JSON except `/` and `/camera.mjpg`. Unknown or missing sensor values are represented as `null`, never as a normal reading.

## Ingest readings

`POST /api/readings`

```json
{
  "timestamp": "2026-07-19T10:00:00Z",
  "source": "arduino",
  "readings": {
    "soil_raw": 720,
    "soil_pct": 31,
    "temperature_c": 34.2,
    "humidity_pct": 42,
    "light_raw": 880,
    "light_pct": null,
    "mq2_raw": null,
    "ir_state": null,
    "movement_detected": false,
    "solar_voltage": null
  }
}
```

The body may instead use `current_readings` from the original brief. `moisture_pct` and `ldr_raw` are accepted aliases.

## Context inputs

- `POST /api/weather` stores current weather and forecast context.
- `POST /api/camera-analysis` stores probable plants and visible symptoms. Confidence is `0..1`.
- `POST /api/events` records a `watering`, `moved`, `pruned`, `fertilised`, or `note` action.
- `GET|PUT /api/profiles` reads or updates local location, spot, and plant profiles.

## Compact state

`GET /api/garden-state` returns the original brief's compact JSON contract plus `spots`, `contradictions`, `missing_information`, rolling statistics, and system metadata.

`GET /api/history?hours=24&limit=500` returns timestamped chart points without passing them to an AI model.

## Questions

`POST /api/questions`

```json
{ "question": "What should I do today?", "plant_id": "plant-1" }
```

The response always follows the required `summary`, `priority_actions`, `answer_to_question`, `contradictions`, `missing_information`, `possible_sensor_faults`, `next_measurement`, and `next_check_minutes` contract. `engine` states whether the answer used deterministic fallback or a configured AI endpoint.

## Simulation

`GET /api/simulation` reads status. `POST /api/simulation` accepts:

```json
{ "enabled": true, "scenario": "normal" }
```

Available scenarios are `normal`, `drying`, `heatwave`, and `sensor_fault`.
