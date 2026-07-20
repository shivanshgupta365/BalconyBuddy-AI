# Balcony Buddy

Balcony Buddy is a local sensor-fusion and garden-question system for Arduino UNO Q. It stores timestamped readings in SQLite, derives trends and contradictions locally, and produces evidence-backed actions without sending raw sensor history to an AI model.

The complete dashboard works before hardware is attached: simulation supplies moisture, DHT11, light, MQ2, movement, solar, and weather context. When UNO Q serial readings arrive, the server automatically switches away from simulation.

## What is included

- Live sensor ingestion for soil, DHT11, and MQ2, with API support for light, IR, movement, and solar channels
- Local SQLite history and rolling 6-hour statistics
- Moisture, temperature, humidity, accumulated-light, and gas-baseline trends
- Watering-response detection, contradiction checks, and possible sensor-fault flags
- Compact garden-state JSON instead of raw-history model input
- Evidence-backed priorities with confidence and a verification step
- Natural-language garden questions with a complete no-network fallback
- Optional Ollama or OpenAI-compatible explanation layer that cannot replace deterministic evidence
- Responsive dashboard with actions, sensors, trends, plants/spots, warnings, camera, simulation controls, and decision logs
- Existing UNO Q LED-matrix firmware and local Logitech C270 / UNO Q camera streaming

## Product shots

### 1. Evidence-backed priority and action

![Balcony Buddy dashboard showing an evidence-backed watering priority and today's action](assets/product-shots/01-dashboard-priority.png)

### 2. Live conditions and 24-hour garden rhythm

![Balcony Buddy live sensor conditions and 24-hour garden rhythm](assets/product-shots/02-live-conditions.png)

### 3. Plant camera, watch list, and health score

![Balcony Buddy plant camera beside its watch list and plant health score](assets/product-shots/03-plant-camera-and-health.png)

### 4. Plant profile, data source, and decision log

![Balcony Buddy plant profile, data-source controls, and evidence decision log](assets/product-shots/04-plant-profile-and-decision-log.png)

### 5. Instrumented garden prototype

![Balcony Buddy instrumented garden prototype with sensors and camera](assets/product-shots/05-hardware-prototype.jpg)

### 6. Arduino UNO Q controller

![Arduino UNO Q controller wired for the Balcony Buddy prototype](assets/product-shots/06-arduino-uno-q.jpg)

## Architecture

```text
Arduino / HTTP / simulator
          │
          ▼
shared contract → SQLite readings + context
          │
          ▼
local features → contradictions → fault checks → deterministic priorities
          │                                      │
          └──────── compact garden state ─────────┤
                                                 ▼
                                  question answer / optional AI prose
                                                 │
                                                 ▼
                                  evidence log + local dashboard
```

Project files:

```text
arduino/BalconyBuddy/BalconyBuddy.ino  UNO Q firmware
dashboard/balcony_buddy/contracts.py   Input contracts and validation
dashboard/balcony_buddy/storage.py     SQLite persistence
dashboard/balcony_buddy/analysis.py    Rolling features and sensor fusion
dashboard/balcony_buddy/rules.py       Evidence-first priorities and fallback answers
dashboard/balcony_buddy/ai.py          Optional grounded AI prose adapter
dashboard/balcony_buddy/simulator.py   Full simulated-data mode
dashboard/dashboard_server.py          Serial bridge, local API, camera, and web server
dashboard/index.html                   Garden intelligence dashboard
docs/API.md                            HTTP contracts
tests/                                 Deterministic unit and pipeline tests
```

## Run locally

Python 3.10 or newer is the only dashboard requirement. FFmpeg is optional for the camera, and `arduino-cli` is optional until the UNO Q is connected.

```bash
python3 dashboard/dashboard_server.py
```

Open [http://127.0.0.1:8765](http://127.0.0.1:8765). On a new database, `auto` simulation seeds 30 hours of history and continues generating readings. Use the dashboard control to switch among normal, drying, heatwave, and stuck-sensor scenarios.

Run all tests with:

```bash
python3 -m unittest discover -s tests -v
```

## Hardware

| Sensor | Sensor pin | Arduino pin |
| --- | --- | --- |
| Soil moisture | AO | A0 |
| MQ2 module | AO through a 3.3 V-safe interface | A1 |
| DHT11 | DATA / S | D2 |
| All sensors | VCC | 3.3V |
| All sensors | GND | GND |

![BalconyBuddy Arduino UNO Q circuit diagram](docs/circuit-diagram.svg)

The current sketch emits one record every two seconds at `115200` baud and displays calibrated soil-moisture percentage on the UNO Q LED matrix. Calibrate `WET_RAW`, `DRY_RAW`, and `DRY_THRESHOLD` for the actual pot. Extra channels can be sent through `POST /api/readings` until they are added to the sketch.

The UNO Q A1 ADC is 3.3 V-only and is not 5 V tolerant. Many MQ2 modules use a 5 V heater and can expose up to 5 V on `AO`; use a suitable voltage divider or level-safe module so A1 never exceeds 3.3 V. MQ2 readings are treated as relative changes from a warmed-up baseline, not as calibrated gas concentration.

## Data and API

Runtime data is saved to `dashboard/data/balcony_buddy.sqlite` and ignored by Git. Important endpoints:

- `POST /api/readings`
- `POST /api/weather`
- `POST /api/camera-analysis`
- `POST /api/events`
- `GET /api/garden-state`
- `GET /api/history`
- `GET /api/recommendations`
- `POST /api/questions`
- `GET|PUT /api/profiles`
- `GET|POST /api/simulation`
- `GET /api/logs`

See [docs/API.md](docs/API.md) for request and response examples.

## Optional AI explanation

Deterministic mode is complete and is always the fallback. To let a configured JSON-capable model rewrite only the summary and direct answer, copy `.env.example` values into your shell environment and set:

- `BALCONY_BUDDY_AI_URL`
- `BALCONY_BUDDY_AI_MODEL`
- `BALCONY_BUDDY_AI_API_KEY` when the provider requires it

Actions, priorities, evidence, contradictions, missing inputs, and sensor faults always remain deterministic. Model prose containing unsupported numbers is discarded.

## Safety and uncertainty

- MQ2 is treated only as a change from its local baseline, never an exact concentration instrument.
- Rain probability does not imply that covered balcony pots receive water.
- Camera plant labels and symptoms are always probable, not diagnoses.
- Missing data remains missing and is never presented as normal.
- Important watering and heat recommendations use more than one signal when available and always include a way to verify the result.
