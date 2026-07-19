# BalconyBuddy

BalconyBuddy is a local plant-monitoring project built with an Arduino UNO Q, a soil-moisture probe, an LDR light sensor, a DHT11 temperature and humidity sensor, and a Logitech C270 webcam.

The Arduino sketch publishes live readings over serial and shows soil-moisture percentage on the UNO Q LED matrix. The dashboard reads that serial stream, serves a responsive local web interface, and adds a live MJPEG camera view for inspecting the plant.

## Project structure

```text
arduino/BalconyBuddy/BalconyBuddy.ino  Arduino firmware
dashboard/dashboard_server.py         Local sensor and camera server
dashboard/index.html                  Live dashboard UI
docs/circuit-diagram.svg              UNO Q sensor wiring diagram
```

## Hardware

- Arduino UNO Q
- Analog soil-moisture sensor
- Analog LDR light sensor
- DHT11 temperature and humidity sensor
- Logitech C270 webcam (optional for the live camera view)

### Wiring

| Sensor | Sensor pin | Arduino pin |
| --- | --- | --- |
| Soil moisture | AO | A0 |
| LDR module | AO | A1 |
| DHT11 | DATA / S | D2 |
| All sensors | VCC | 3.3V |
| All sensors | GND | GND |

### Circuit diagram

![BalconyBuddy Arduino UNO Q circuit diagram](docs/circuit-diagram.svg)

Use one common ground for all three modules. Connect each module to `3.3V`, and use the analog `AO` output—not `DO`—for the soil-moisture and LDR modules.

## Arduino setup

1. Install [Arduino CLI](https://arduino.github.io/arduino-cli/latest/installation/) or use the Arduino IDE.
2. Install the DHT sensor library and the board package that supplies `Arduino_LED_Matrix.h`.
3. Open `arduino/BalconyBuddy/BalconyBuddy.ino`.
4. Select the connected UNO Q and upload the sketch.
5. Calibrate `WET_RAW`, `DRY_RAW`, and `DRY_THRESHOLD` for your probe and soil.

The sketch uses a serial baud rate of `115200` and emits one sensor record every two seconds.

## Dashboard setup

The dashboard uses only Python's standard library. Camera streaming requires [FFmpeg](https://ffmpeg.org/), and sensor monitoring requires `arduino-cli`.

1. In `dashboard/dashboard_server.py`, set `SERIAL_PORT` to the connected Arduino port.
2. Set `CAMERA_INDEX` for the desired AVFoundation camera. The current default is `1`, which was used for a Logitech C270 on macOS.
3. Start the dashboard:

```bash
python3 dashboard/dashboard_server.py
```

4. Open [http://127.0.0.1:8765](http://127.0.0.1:8765).

The server and camera feed bind to `127.0.0.1`, so they remain local to the machine by default.

## Notes

- A low soil raw value is treated as wetter soil; a high value is treated as drier soil.
- The built-in Arduino LED turns on when the configured dry threshold is exceeded.
- The UNO Q LED matrix displays soil-moisture percentage from 0 to 100.
- DHT11 read errors are reported in the serial record and dashboard hardware status.

## Repository visibility

This repository is public. Review hardware-specific serial ports and camera settings before running the dashboard on another machine.
