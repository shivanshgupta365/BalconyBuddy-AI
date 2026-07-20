#!/usr/bin/env python3
"""Local Balcony Buddy sensor-fusion API, dashboard, and hardware bridge."""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import numpy as np
from PIL import Image

from balcony_buddy.ai import AIReasoner
from balcony_buddy.analysis import build_garden_state
from balcony_buddy.contracts import (
    ContractError,
    iso_now,
    normalise_camera_analysis,
    normalise_event,
    normalise_reading,
    normalise_weather,
    validate_question,
)
from balcony_buddy.rules import answer_question
from balcony_buddy.simulator import SCENARIOS, SimulationController, seed_history, simulated_values
from balcony_buddy.storage import Storage


ROOT = Path(__file__).resolve().parent
SERIAL_PORT = os.getenv("BALCONY_BUDDY_SERIAL_PORT", "/dev/cu.usbmodem27384409632")
ADB_BIN = os.getenv(
    "BALCONY_BUDDY_ADB_BIN", "/Users/ssg/Library/Arduino15/packages/arduino/tools/adb/32.0.0/adb"
)
MAC_CAMERA_INDEX = int(os.getenv("BALCONY_BUDDY_CAMERA_INDEX", "1"))
HOST = os.getenv("BALCONY_BUDDY_HOST", "127.0.0.1")
PORT = int(os.getenv("BALCONY_BUDDY_PORT", "8765"))
DATABASE_PATH = Path(os.getenv("BALCONY_BUDDY_DB", str(ROOT / "data" / "balcony_buddy.sqlite")))
RECORDINGS_DIR = ROOT / "recordings"
VISION_INTERVAL_SECONDS = 5

storage = Storage(DATABASE_PATH)
simulation = SimulationController(storage)
ai_reasoner = AIReasoner()
hardware_lock = threading.Lock()
hardware_state = {
    "connected": False,
    "serial_port": SERIAL_PORT,
    "soil_raw": None,
    "moisture_pct": None,
    "soil_state": "WAITING",
    "mq2_raw": None,
    "temperature_c": None,
    "humidity_pct": None,
    "dht_status": "WAITING",
    "last_update": None,
}
camera_cache: dict[str, dict] = {}
camera_lock = threading.Lock()
vision_lock = threading.Lock()
vision_state = {
    "updated_at": None,
    "health": "WAITING FOR IMAGE",
    "summary": "Point the Logitech C270 at a leaf for a local vision scan.",
    "recommendation": "Waiting for a camera frame.",
    "signals": [],
    "confidence_pct": None,
    "source": None,
    "recording": False,
    "snapshot_count": 0,
    "last_snapshot": None,
}
last_vision_recorded_at = 0.0


def number_from_line(pattern: str, line: str):
    match = re.search(pattern, line)
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def reading_from_serial(line: str) -> dict | None:
    if "soil_raw=" not in line:
        return None
    soil_raw = number_from_line(r"soil_raw=(-?\d+)", line)
    moisture = number_from_line(r"moisture_pct=(-?\d+)", line)
    mq2 = number_from_line(r"mq2_raw=(-?\d+)", line)
    temperature = number_from_line(r"temperature_c=([-+]?\d+(?:\.\d+)?)", line)
    humidity = number_from_line(r"humidity_pct=([-+]?\d+(?:\.\d+)?)", line)
    return normalise_reading(
        {
            "timestamp": iso_now(),
            "source": "arduino:serial",
            "readings": {
                "soil_raw": soil_raw,
                "soil_pct": moisture,
                "mq2_raw": mq2,
                "temperature_c": temperature,
                "humidity_pct": humidity,
            },
        }
    )


def sensor_reader() -> None:
    """Keep SQLite and the legacy live state updated from UNO Q serial."""
    while True:
        process = None
        try:
            process = subprocess.Popen(
                ["arduino-cli", "monitor", "--port", SERIAL_PORT, "--config", "baudrate=115200"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
            assert process.stdout is not None
            for raw_line in process.stdout:
                line = raw_line.strip()
                reading = reading_from_serial(line)
                if not reading:
                    continue
                storage.save_reading(reading)
                simulation.set_enabled(False)
                soil_state = re.search(r"soil_state=([^ |]+)", line)
                dht_status = re.search(r"dht_status=([^ |]+)", line)
                with hardware_lock:
                    hardware_state.update(
                        {
                            "connected": True,
                            "soil_raw": int(reading["soil_raw"]) if reading["soil_raw"] is not None else None,
                            "moisture_pct": int(reading["soil_pct"]) if reading["soil_pct"] is not None else None,
                            "soil_state": soil_state.group(1) if soil_state else "UNKNOWN",
                            "mq2_raw": int(reading["mq2_raw"]) if reading["mq2_raw"] is not None else None,
                            "temperature_c": reading["temperature_c"],
                            "humidity_pct": reading["humidity_pct"],
                            "dht_status": dht_status.group(1) if dht_status else "UNKNOWN",
                            "last_update": time.time(),
                        }
                    )
        except (OSError, ContractError):
            with hardware_lock:
                hardware_state["connected"] = False
        finally:
            if process is not None:
                try:
                    process.terminate()
                    process.wait(timeout=1)
                except (OSError, subprocess.TimeoutExpired):
                    process.kill()
        time.sleep(2)


def board_camera_device():
    """Return (adb_serial, /dev/videoX) for a board-hosted UVC camera."""
    adb = Path(ADB_BIN)
    if not adb.exists():
        return None
    try:
        devices = subprocess.check_output([ADB_BIN, "devices"], text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return None
    for line in devices.splitlines():
        parts = line.split()
        if len(parts) < 2 or parts[1] != "device":
            continue
        serial = parts[0]
        command = (
            "for dev in /dev/video*; do [ -e \"$dev\" ] || continue; "
            "name=$(basename \"$dev\"); driver=$(readlink -f /sys/class/video4linux/$name/device/driver 2>/dev/null); "
            "case \"$driver\" in *uvcvideo*) echo \"$dev\";; esac; done"
        )
        try:
            output = subprocess.check_output(
                [ADB_BIN, "-s", serial, "shell", "sh", "-c", command],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=4,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        device = next((value.strip() for value in output.splitlines() if value.strip()), None)
        if device:
            return serial, device
    return None


def mac_camera_devices() -> str:
    try:
        output = subprocess.run(
            ["ffmpeg", "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return output.stdout + output.stderr


def mac_usb_camera_available() -> bool:
    return "C270 HD WEBCAM" in mac_camera_devices()


def mac_builtin_camera_available() -> bool:
    return "FaceTime HD Camera" in mac_camera_devices()


def sensor_context() -> dict:
    with hardware_lock:
        return {
            "moisture_pct": hardware_state["moisture_pct"],
            "temperature_c": hardware_state["temperature_c"],
            "humidity_pct": hardware_state["humidity_pct"],
            "mq2_raw": hardware_state["mq2_raw"],
            "dht_status": hardware_state["dht_status"],
            "last_update": hardware_state["last_update"],
        }


def analyse_image(frame: bytes, status: dict) -> dict:
    """Create a transparent local image-health estimate; no image leaves this laptop."""
    image = Image.open(BytesIO(frame)).convert("RGB")
    pixels = np.asarray(image, dtype=np.float32)
    red, green, blue = pixels[:, :, 0], pixels[:, :, 1], pixels[:, :, 2]
    brightness = float((0.299 * red + 0.587 * green + 0.114 * blue).mean())
    green_mask = (green > red * 1.10) & (green > blue * 1.08) & (green > 42)
    yellow_mask = (red > 90) & (green > 70) & (blue < green * 0.82) & (red > blue * 1.25)
    brown_mask = (red > 45) & (red > green * 1.16) & (green > blue * 1.12) & (red < 190)
    green_pct = float(green_mask.mean() * 100)
    yellow_pct = float(yellow_mask.mean() * 100)
    brown_pct = float(brown_mask.mean() * 100)
    sensors = sensor_context()
    signals = [
        f"green pixels {green_pct:.0f}%",
        f"yellow/brown pixels {(yellow_pct + brown_pct):.0f}%",
        f"scene brightness {brightness:.0f}/255",
    ]
    if brightness < 35:
        health = "IMAGE TOO DARK"
        summary = "The leaf view is too dark for a reliable health estimate."
        visual_recommendation = "Add light or move the C270 closer before judging leaf colour."
        confidence = 35
    elif green_pct >= 12 and yellow_pct + brown_pct < 18:
        health = "VISUALLY GREEN"
        summary = "The frame contains a healthy-looking green signal with limited yellow/brown area."
        visual_recommendation = "No obvious colour stress detected; keep monitoring the trend."
        confidence = 72
    elif yellow_pct + brown_pct >= 18:
        health = "CHECK LEAF COLOUR"
        summary = "A notable yellow/brown colour signal is visible in the camera frame."
        visual_recommendation = "Inspect the leaf closely for dryness, age, sun scorch, or nutrient stress."
        confidence = 62
    elif green_pct < 5:
        health = "PLANT NOT CLEAR"
        summary = "The frame has too little plant-green signal for a reliable leaf assessment."
        visual_recommendation = "Aim the C270 directly at one leaf and improve the lighting."
        confidence = 28
    else:
        health = "MONITOR LEAF"
        summary = "The camera sees a mixed plant scene without a strong colour warning."
        visual_recommendation = "Keep the camera steady on one leaf for the next scan."
        confidence = 48

    moisture = sensors["moisture_pct"]
    temperature = sensors["temperature_c"]
    humidity = sensors["humidity_pct"]
    if moisture is not None and moisture < 30:
        visual_recommendation += " Soil is dry, so water a measured amount and rescan."
    elif moisture is not None and moisture > 85 and humidity is not None and humidity > 80:
        visual_recommendation += " Soil and air are very wet; do not water and improve airflow."
    elif temperature is not None and temperature > 32:
        visual_recommendation += " Air is hot; consider moving the plant into bright shade."
    return {
        "updated_at": time.time(),
        "health": health,
        "summary": summary,
        "recommendation": visual_recommendation,
        "signals": signals,
        "confidence_pct": confidence,
        "source": status["device"],
        "recording": True,
    }


def record_and_analyse(frame: bytes, status: dict) -> None:
    global last_vision_recorded_at
    now = time.time()
    if now - last_vision_recorded_at < VISION_INTERVAL_SECONDS:
        return
    last_vision_recorded_at = now
    try:
        RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        filename = f"c270_{datetime.now().strftime('%Y%m%d_%H%M%S')}.jpg"
        (RECORDINGS_DIR / filename).write_bytes(frame)
        analysis = analyse_image(frame, status)
        with vision_lock:
            vision_state.update(
                {
                    **analysis,
                    "snapshot_count": vision_state["snapshot_count"] + 1,
                    "last_snapshot": f"recordings/{filename}",
                }
            )
    except (OSError, ValueError, TypeError) as exc:
        with vision_lock:
            vision_state.update(
                {
                    "updated_at": time.time(),
                    "health": "VISION UNAVAILABLE",
                    "summary": f"Local image scan failed: {exc}",
                    "recommendation": "Keep the raw camera feed running and aim it at the leaf.",
                    "recording": False,
                }
            )


def plant_health_stats() -> dict:
    sensors = sensor_context()
    with vision_lock:
        vision = dict(vision_state)
        vision["signals"] = list(vision_state["signals"])

    components = []

    def add_component(key: str, label: str, value, score: int | None, reason: str, weight: int) -> None:
        components.append({"key": key, "label": label, "value": value, "score": score, "reason": reason, "weight": weight})

    moisture = sensors["moisture_pct"]
    if moisture is None:
        add_component("soil", "Soil moisture", None, None, "Waiting for the soil probe.", 35)
    elif moisture < 30:
        add_component("soil", "Soil moisture", moisture, 20, "Soil is dry; watering is the first priority.", 35)
    elif moisture < 40:
        add_component("soil", "Soil moisture", moisture, 65, "Soil is drying; prepare a measured watering check.", 35)
    elif moisture <= 80:
        add_component("soil", "Soil moisture", moisture, 100, "Moisture is in the useful working range.", 35)
    elif moisture <= 90:
        add_component("soil", "Soil moisture", moisture, 70, "Soil is wet; avoid routine watering.", 35)
    else:
        add_component("soil", "Soil moisture", moisture, 35, "Soil is very wet; protect root aeration.", 35)

    temperature = sensors["temperature_c"]
    if temperature is None:
        add_component("temperature", "Temperature", None, None, "Waiting for the DHT11 temperature value.", 20)
    elif 18 <= temperature <= 30:
        add_component("temperature", "Temperature", temperature, 100, "Temperature is comfortable for a typical balcony plant.", 20)
    elif 14 <= temperature < 18 or 30 < temperature <= 33:
        add_component("temperature", "Temperature", temperature, 70, "Temperature is outside the comfortable band; watch the leaf response.", 20)
    else:
        add_component("temperature", "Temperature", temperature, 35, "Temperature may create cold or heat stress.", 20)

    humidity = sensors["humidity_pct"]
    if humidity is None:
        add_component("humidity", "Humidity", None, None, "Waiting for the DHT11 humidity value.", 15)
    elif 40 <= humidity <= 75:
        add_component("humidity", "Humidity", humidity, 100, "Humidity is in a generally comfortable range.", 15)
    elif 30 <= humidity < 40 or 75 < humidity <= 85:
        add_component("humidity", "Humidity", humidity, 70, "Humidity is worth monitoring alongside the soil trend.", 15)
    else:
        add_component("humidity", "Humidity", humidity, 40, "Very dry or very humid air can stress leaves.", 15)

    mq2 = sensors["mq2_raw"]
    if mq2 is None:
        add_component("mq2", "MQ2 relative signal", None, None, "Waiting for the MQ2 value.", 0)
    else:
        add_component(
            "mq2", "MQ2 relative signal", mq2, None,
            "Raw relative signal received; safety decisions use change from its warmed-up baseline.", 0
        )

    image_health = vision.get("health")
    image_scores = {"VISUALLY GREEN": 90, "MONITOR LEAF": 65, "CHECK LEAF COLOUR": 50, "IMAGE TOO DARK": 35, "PLANT NOT CLEAR": 35}
    if image_health in image_scores:
        add_component("image", "Leaf image", image_health, image_scores[image_health], vision.get("summary", ""), 15)
    else:
        add_component("image", "Leaf image", None, None, "Waiting for a live camera scan.", 15)

    weighted = [(item["score"], item["weight"]) for item in components if item["score"] is not None]
    total_weight = sum(weight for _score, weight in weighted)
    score = round(sum(score * weight for score, weight in weighted) / total_weight) if total_weight else None
    if score is None:
        grade = "WAITING FOR DATA"
    elif score >= 80:
        grade = "HEALTHY RANGE"
    elif score >= 60:
        grade = "WATCH CLOSELY"
    else:
        grade = "ACTION NEEDED"

    if moisture is not None and moisture > 85 and humidity is not None and humidity > 85:
        recommendation = "Do not water now. Soil and air are very wet; improve drainage and airflow."
    elif moisture is not None and moisture < 30:
        recommendation = "Water a measured amount, then verify that the soil reading rises."
    elif temperature is not None and temperature > 33:
        recommendation = "Move the plant into bright shade and check for heat stress."
    elif image_health == "CHECK LEAF COLOUR":
        recommendation = "Inspect the leaf for yellowing, dryness, age, or sun scorch before changing watering."
    elif image_health in {"IMAGE TOO DARK", "PLANT NOT CLEAR"}:
        recommendation = "Aim the C270 at one leaf with better light for a more reliable plant-health scan."
    else:
        recommendation = "No urgent action detected; keep monitoring the sensor trend and leaf image."

    return {
        "updated_at": time.time(),
        "score": score,
        "grade": grade,
        "recommendation": recommendation,
        "components": components,
        "vision_health": image_health,
        "sensor_connected": bool(sensors["last_update"] and time.time() - sensors["last_update"] <= 8),
        "engine": "local sensor-fusion + local vision estimate",
    }


def camera_status(force: bool = False, requested_source: str = "auto") -> dict:
    source_key = requested_source if requested_source in {"auto", "c270", "mac"} else "auto"
    with camera_lock:
        cached = camera_cache.get(source_key)
        if not force and cached and time.time() - cached["at"] < 12:
            return dict(cached["value"])

    result = None
    if source_key in {"auto", "c270"} and mac_usb_camera_available():
        result = {
            "connected": True, "source": "mac_usb_c270", "device": "C270 HD WEBCAM", "serial": None,
            "camera_index": 1, "message": "USB Logitech C270",
        }
    elif source_key == "mac" and mac_builtin_camera_available():
        result = {
            "connected": True, "source": "mac_builtin", "device": "FaceTime HD Camera", "serial": None,
            "camera_index": 0, "message": "Built-in Mac camera",
        }
    elif source_key == "auto":
        board_camera = board_camera_device()
        if board_camera:
            serial, device = board_camera
            result = {
                "connected": True, "source": "uno_q", "device": device, "serial": serial,
                "camera_index": None, "message": "UNO Q USB camera",
            }
    if result is None:
        label = "USB C270" if source_key == "c270" else "Mac camera" if source_key == "mac" else "USB camera"
        result = {
            "connected": False, "source": None, "device": None, "serial": None,
            "camera_index": None, "message": f"{label} not detected",
        }
    with camera_lock:
        camera_cache[source_key] = {"at": time.time(), "value": result}
    return dict(result)


def jpeg_parts(stream, status):
    buffer = b""
    while True:
        chunk = stream.read(8192)
        if not chunk:
            break
        buffer += chunk
        while True:
            start = buffer.find(b"\xff\xd8")
            if start < 0:
                buffer = buffer[-1:]
                break
            end = buffer.find(b"\xff\xd9", start + 2)
            if end < 0:
                buffer = buffer[start:]
                break
            frame = buffer[start : end + 2]
            buffer = buffer[end + 2 :]
            record_and_analyse(frame, status)
            yield (
                b"--frame\r\nContent-Type: image/jpeg\r\n"
                + f"Content-Length: {len(frame)}\r\n\r\n".encode()
                + frame
                + b"\r\n"
            )


def camera_frames(status):
    if status["source"] == "uno_q":
        command = [
            ADB_BIN, "-s", status["serial"], "exec-out", "v4l2-ctl", "-d", status["device"],
            "--set-fmt-video=width=640,height=480,pixelformat=MJPG", "--stream-mmap=3", "--stream-poll",
            "--stream-to=-",
        ]
    else:
        command = [
            "ffmpeg", "-loglevel", "error", "-f", "avfoundation", "-framerate", "30", "-video_size",
            "640x480", "-pixel_format", "uyvy422", "-i", f"{status.get('camera_index', MAC_CAMERA_INDEX)}:none", "-an", "-f", "mjpeg",
            "-q:v", "5", "pipe:1",
        ]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        assert process.stdout is not None
        yield from jpeg_parts(process.stdout, status)
    finally:
        try:
            process.terminate()
            process.wait(timeout=1)
        except (OSError, subprocess.TimeoutExpired):
            process.kill()


def history_payload(hours: float, limit: int) -> dict:
    now = datetime.now(timezone.utc)
    start = (now - timedelta(hours=hours)).isoformat().replace("+00:00", "Z")
    end = (now + timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
    rows = storage.readings_between(start, end, limit=max(1, min(limit, 5000)))
    points = [
        {
            "timestamp": row["timestamp"],
            "source": row["source"],
            "soil_pct": row["soil_pct"],
            "temperature_c": row["temperature_c"],
            "humidity_pct": row["humidity_pct"],
            "light_pct": row["light_pct"],
            "light_raw": row["light_raw"],
            "mq2_raw": row["mq2_raw"],
            "solar_voltage": row["solar_voltage"],
        }
        for row in rows
    ]
    return {"hours": hours, "count": len(points), "points": points}


class DashboardHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, _format, *_args):
        return

    def send_bytes(self, content_type: str, payload: bytes, status: int = 200, cache_control: str = "no-store"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("Connection", "close")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(payload)

    def send_json(self, payload: dict | list, status: int = 200):
        self.send_bytes("application/json; charset=utf-8", json.dumps(payload, separators=(",", ":")).encode(), status)

    def read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ContractError("invalid Content-Length") from exc
        if length <= 0:
            raise ContractError("request body is required")
        if length > 1_000_000:
            raise ContractError("request body is too large")
        try:
            payload = json.loads(self.rfile.read(length))
        except json.JSONDecodeError as exc:
            raise ContractError("request body must be valid JSON") from exc
        if not isinstance(payload, dict):
            raise ContractError("request body must be a JSON object")
        return payload

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Allow", "GET, POST, PUT, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        route = parsed.path
        query = parse_qs(parsed.query)
        if route in ("/", "/index.html"):
            self.send_bytes("text/html; charset=utf-8", (ROOT / "index.html").read_bytes())
            return
        if route == "/api/health":
            with hardware_lock:
                connected = hardware_state["connected"] and hardware_state["last_update"] and time.time() - hardware_state["last_update"] <= 8
            self.send_json(
                {
                    "ok": True,
                    "database": str(DATABASE_PATH),
                    "reading_count": storage.count_readings(),
                    "arduino_connected": bool(connected),
                    "simulation": simulation.status(),
                    "ai": ai_reasoner.status(),
                }
            )
            return
        if route == "/api/state":
            with hardware_lock:
                snapshot = dict(hardware_state)
            if snapshot["last_update"] is None or time.time() - snapshot["last_update"] > 8:
                snapshot["connected"] = False
            latest = storage.latest_reading()
            if latest and not snapshot["connected"]:
                snapshot.update(
                    {
                        "soil_raw": latest["soil_raw"], "moisture_pct": latest["soil_pct"],
                        "mq2_raw": latest["mq2_raw"], "temperature_c": latest["temperature_c"],
                        "humidity_pct": latest["humidity_pct"], "last_update": latest["timestamp"],
                        "mode": "simulated" if latest["source"].startswith("simulator:") else "stored",
                    }
                )
            self.send_json(snapshot)
            return
        if route == "/api/garden-state":
            self.send_json(build_garden_state(storage))
            return
        if route == "/api/recommendations":
            state = build_garden_state(storage)
            response = answer_question("What should I do today?", state)
            self.send_json(response)
            return
        if route == "/api/history":
            try:
                hours = max(0.25, min(float(query.get("hours", ["24"])[0]), 168))
                limit = int(query.get("limit", ["1000"])[0])
            except ValueError:
                self.send_json({"error": "hours and limit must be numeric"}, 400)
                return
            self.send_json(history_payload(hours, limit))
            return
        if route == "/api/logs":
            try:
                limit = max(1, min(int(query.get("limit", ["25"])[0]), 100))
            except ValueError:
                self.send_json({"error": "limit must be numeric"}, 400)
                return
            self.send_json({"logs": storage.recommendation_logs(limit)})
            return
        if route == "/api/profiles":
            self.send_json(storage.get_profiles())
            return
        if route == "/api/simulation":
            self.send_json({**simulation.status(), "scenarios": sorted(SCENARIOS)})
            return
        if route == "/api/camera":
            requested_source = query.get("source", ["auto"])[0]
            self.send_json(camera_status(requested_source=requested_source))
            return
        if route == "/api/vision":
            with vision_lock:
                payload = dict(vision_state)
                payload["signals"] = list(vision_state["signals"])
            self.send_json(payload)
            return
        if route == "/api/plant-health":
            self.send_json(plant_health_stats())
            return
        if route.startswith("/recordings/"):
            requested = route.removeprefix("/recordings/")
            filename = Path(requested).name
            recording = RECORDINGS_DIR / filename
            if filename != requested or not recording.is_file():
                self.send_json({"error": "recording not found"}, 404)
                return
            self.send_bytes("image/jpeg", recording.read_bytes(), cache_control="public, max-age=60")
            return
        if route == "/camera.mjpg":
            requested_source = query.get("source", ["auto"])[0]
            status = camera_status(requested_source=requested_source)
            if not status["connected"]:
                self.send_json({"error": status["message"]}, 503)
                return
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                for frame in camera_frames(status):
                    self.wfile.write(frame)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            return
        self.send_json({"error": "not found"}, 404)

    def do_POST(self):
        route = urlparse(self.path).path
        try:
            payload = self.read_json()
            if route == "/api/readings":
                reading = normalise_reading(payload)
                reading_id = storage.save_reading(reading)
                if not reading["source"].startswith("simulator:"):
                    simulation.set_enabled(False)
                self.send_json({"accepted": True, "reading_id": reading_id, "reading": reading}, 201)
                return
            if route == "/api/weather":
                weather = normalise_weather(payload)
                self.send_json({"accepted": True, "weather_id": storage.save_weather(weather), "weather": weather}, 201)
                return
            if route == "/api/camera-analysis":
                camera = normalise_camera_analysis(payload)
                self.send_json(
                    {"accepted": True, "camera_analysis_id": storage.save_camera_analysis(camera), "camera_analysis": camera}, 201
                )
                return
            if route == "/api/events":
                event = normalise_event(payload)
                self.send_json({"accepted": True, "event_id": storage.save_event(event), "event": event}, 201)
                return
            if route == "/api/questions":
                question, _plant_id = validate_question(payload)
                state = build_garden_state(storage, user_question=question)
                deterministic = answer_question(question, state)
                response = ai_reasoner.answer(question, state, deterministic)
                storage.save_recommendation_log(iso_now(), question, response["engine"], response)
                self.send_json(response)
                return
            if route == "/api/simulation":
                enabled = payload.get("enabled", simulation.enabled)
                scenario = payload.get("scenario", simulation.scenario)
                if not isinstance(enabled, bool):
                    raise ContractError("enabled must be boolean")
                try:
                    simulation.set_scenario(scenario)
                except ValueError as exc:
                    raise ContractError(str(exc)) from exc
                simulation.set_enabled(enabled)
                if enabled:
                    storage.save_reading(simulated_values(datetime.now(timezone.utc), scenario))
                self.send_json({**simulation.status(), "scenarios": sorted(SCENARIOS)})
                return
            self.send_json({"error": "not found"}, 404)
        except ContractError as exc:
            self.send_json({"error": str(exc)}, 400)
        except Exception as exc:  # Keep the local API alive and return a useful boundary error.
            self.send_json({"error": f"request failed: {str(exc)[:240]}"}, 500)

    def do_PUT(self):
        route = urlparse(self.path).path
        if route != "/api/profiles":
            self.send_json({"error": "not found"}, 404)
            return
        try:
            payload = self.read_json()
            profiles = storage.get_profiles()
            update: dict = {}
            if "location" in payload:
                if not isinstance(payload["location"], dict):
                    raise ContractError("location must be a JSON object")
                update["location"] = {**profiles.get("location", {}), **payload["location"]}
            for key in ("spots", "plants"):
                if key in payload:
                    if not isinstance(payload[key], list) or not all(isinstance(item, dict) for item in payload[key]):
                        raise ContractError(f"{key} must be a list of JSON objects")
                    update[key] = payload[key]
            if not update:
                raise ContractError("provide location, spots, or plants")
            storage.save_profiles(update)
            self.send_json(storage.get_profiles())
        except ContractError as exc:
            self.send_json({"error": str(exc)}, 400)


def configure_simulation() -> None:
    mode = os.getenv("BALCONY_BUDDY_SIMULATE", "auto").strip().lower()
    if storage.count_readings() == 0:
        seed_history(storage)
    latest = storage.latest_reading()
    enable = mode in {"1", "true", "yes", "on"} or (
        mode == "auto" and bool(latest and latest["source"].startswith("simulator:"))
    )
    simulation.start(enabled=enable)


def main() -> None:
    configure_simulation()
    threading.Thread(target=sensor_reader, daemon=True, name="uno-q-serial").start()
    server = ThreadingHTTPServer((HOST, PORT), DashboardHandler)
    print(f"Balcony Buddy: http://{HOST}:{PORT}")
    print(f"Data mode: {'simulation' if simulation.enabled else 'live/stored'}")
    print(f"UNO Q serial: {SERIAL_PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nBalcony Buddy stopped")
    finally:
        simulation.stop()
        server.server_close()


if __name__ == "__main__":
    main()
