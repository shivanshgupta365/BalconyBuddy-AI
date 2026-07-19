#!/usr/bin/env python3
"""Local Balcony Buddy dashboard for Arduino UNO Q + Logitech C270."""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parent
SERIAL_PORT = "/dev/cu.usbmodem27384409632"
CAMERA_INDEX = 1  # AVFoundation: 0=FaceTime, 1=Logitech C270
HOST = "127.0.0.1"
PORT = 8765

state_lock = threading.Lock()
state = {
    "connected": False,
    "serial_port": SERIAL_PORT,
    "soil_raw": None,
    "moisture_pct": None,
    "soil_state": "WAITING",
    "ldr_raw": None,
    "temperature_c": None,
    "humidity_pct": None,
    "dht_status": "WAITING",
    "last_update": None,
}


def number_from_line(pattern: str, line: str):
    match = re.search(pattern, line)
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def sensor_reader() -> None:
    """Keep the dashboard state updated from the UNO Q serial monitor."""
    while True:
        process = None
        try:
            process = subprocess.Popen(
                [
                    "arduino-cli",
                    "monitor",
                    "--port",
                    SERIAL_PORT,
                    "--config",
                    "baudrate=115200",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
            with state_lock:
                state["connected"] = True

            assert process.stdout is not None
            for raw_line in process.stdout:
                line = raw_line.strip()
                if "soil_raw=" not in line:
                    continue

                soil_raw = number_from_line(r"soil_raw=(-?\d+)", line)
                moisture = number_from_line(r"moisture_pct=(-?\d+)", line)
                ldr = number_from_line(r"ldr_raw=(-?\d+)", line)
                temperature = number_from_line(r"temperature_c=([-+]?\d+(?:\.\d+)?)", line)
                humidity = number_from_line(r"humidity_pct=([-+]?\d+(?:\.\d+)?)", line)
                soil_state = re.search(r"soil_state=([^ |]+)", line)
                dht_status = re.search(r"dht_status=([^ |]+)", line)

                with state_lock:
                    state.update(
                        {
                            "connected": True,
                            "soil_raw": int(soil_raw) if soil_raw is not None else None,
                            "moisture_pct": int(moisture) if moisture is not None else None,
                            "soil_state": soil_state.group(1) if soil_state else "UNKNOWN",
                            "ldr_raw": int(ldr) if ldr is not None else None,
                            "temperature_c": temperature,
                            "humidity_pct": humidity,
                            "dht_status": dht_status.group(1) if dht_status else "UNKNOWN",
                            "last_update": time.time(),
                        }
                    )
        except OSError:
            with state_lock:
                state["connected"] = False
        finally:
            if process is not None:
                try:
                    process.terminate()
                    process.wait(timeout=1)
                except (OSError, subprocess.TimeoutExpired):
                    process.kill()
        time.sleep(2)


def camera_frames():
    """Yield an MJPEG multipart stream from the Logitech C270."""
    process = subprocess.Popen(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "avfoundation",
            "-framerate",
            "30",
            "-video_size",
            "640x480",
            "-pixel_format",
            "uyvy422",
            "-i",
            f"{CAMERA_INDEX}:none",
            "-an",
            "-f",
            "mjpeg",
            "-q:v",
            "5",
            "pipe:1",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    buffer = b""
    try:
        assert process.stdout is not None
        while True:
            chunk = process.stdout.read(8192)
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
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n"
                    + f"Content-Length: {len(frame)}\r\n\r\n".encode()
                    + frame
                    + b"\r\n"
                )
    finally:
        try:
            process.terminate()
            process.wait(timeout=1)
        except (OSError, subprocess.TimeoutExpired):
            process.kill()


class DashboardHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, _format, *_args):
        return

    def send_bytes(self, content_type: str, payload: bytes, cache_control: str = "no-store"):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        route = urlparse(self.path).path
        if route in ("/", "/index.html"):
            self.send_bytes("text/html; charset=utf-8", (ROOT / "index.html").read_bytes())
            return

        if route == "/api/state":
            with state_lock:
                payload = json.dumps(state).encode()
            self.send_bytes("application/json; charset=utf-8", payload)
            return

        if route == "/camera.mjpg":
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                for frame in camera_frames():
                    self.wfile.write(frame)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            return

        self.send_error(404)


def main() -> None:
    threading.Thread(target=sensor_reader, daemon=True).start()
    server = ThreadingHTTPServer((HOST, PORT), DashboardHandler)
    print(f"Balcony Buddy dashboard: http://{HOST}:{PORT}")
    print(f"UNO Q serial: {SERIAL_PORT}")
    print("Webcam: Logitech C270 (camera index 1)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nDashboard stopped")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
