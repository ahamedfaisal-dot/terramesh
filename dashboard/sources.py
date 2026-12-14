"""Where packet lines come from: the LoRa receiver on a COM port, or a demo feed."""

import json
import math
import random
import threading
import time


def list_ports():
    try:
        from serial.tools import list_ports as ports
    except ImportError:
        return []
    return [{"device": p.device, "description": p.description} for p in sorted(ports.comports())]


class Source(threading.Thread):
    def __init__(self, on_line, on_status):
        super().__init__(daemon=True)
        self.on_line = on_line
        self.on_status = on_status
        self.stopping = threading.Event()

    def stop(self):
        self.stopping.set()
        if self.is_alive():
            self.join(timeout=3)


class SerialSource(Source):
    def __init__(self, port, baud, on_line, on_status):
        super().__init__(on_line, on_status)
        self.port = port
        self.baud = baud

    def run(self):
        try:
            import serial
        except ImportError:
            self.on_status("error", "pyserial is not installed. Run: pip install pyserial")
            return
        while not self.stopping.is_set():
            try:
                link = serial.serial_for_url(self.port, do_not_open=True)
                link.baudrate = self.baud
                link.timeout = 0.2
                # Leave DTR/RTS low so an ESP board is not held in reset.
                link.dtr = False
                link.rts = False
                link.open()
                with link:
                    self.on_status("open", f"{self.port} open at {self.baud} baud")
                    self._read(link)
            except (serial.SerialException, OSError, ValueError) as exc:
                text = str(exc)
                if "PermissionError" in text or "Access is denied" in text:
                    text = f"{self.port} is busy. Close the Arduino Serial Monitor; retrying."
                elif "FileNotFoundError" in text:
                    text = f"{self.port} not found. Check the USB cable; retrying."
                self.on_status("error", text)
                self.stopping.wait(2)

    def _read(self, link):
        buffer = b""
        while not self.stopping.is_set():
            buffer += link.read(link.in_waiting or 1)
            *lines, buffer = buffer.split(b"\n")
            for line in lines:
                self.on_line(line.decode("utf-8", "replace").strip())
            if len(buffer) > 4096:  # wrong baud rate gives noise without newlines
                buffer = b""
                self.on_status("error", "Unreadable data. Check the baud rate (receiver uses 115200).")


class DemoSource(Source):
    """A developing trough over a panel, for demonstrations without hardware.

    Lines have the same shape as rx.ino output so they pass through the same parser.
    """

    PERIOD_S = 300
    TROUGH = (112.0, 62.0)

    def __init__(self, config, on_line, on_status):
        super().__init__(on_line, on_status)
        self.config = config
        self.rng = random.Random(7)

    def run(self):
        self.on_status("open", "Demo feed: simulated values, not sensor data")
        start = time.time()
        mounting = {nid: (self.rng.uniform(-0.6, 0.6), self.rng.uniform(-0.6, 0.6))
                    for nid in self.config["nodes"]}
        step = 0
        while not self.stopping.is_set():
            elapsed = (time.time() - start) % self.PERIOD_S
            for nid, spot in self.config["nodes"].items():
                self.on_line(self.packet(int(nid), spot, mounting[nid], elapsed, step))
            step += 1
            self.stopping.wait(0.5)

    def packet(self, node_id, spot, mounting, elapsed, step):
        rng = self.rng
        dx, dy = self.TROUGH[0] - spot["x"], self.TROUGH[1] - spot["y"]
        dist = math.hypot(dx, dy) or 1.0
        reach = math.exp(-(dist / 45.0) ** 2)
        growth = max(0.0, min(1.0, (elapsed - 25) / 170.0))
        tilt = math.radians(9.0 * reach * growth ** 1.3)
        g = 9.6
        ax = mounting[0] - g * math.sin(tilt) * dx / dist + rng.gauss(0, 0.015)
        ay = mounting[1] - g * math.sin(tilt) * dy / dist + rng.gauss(0, 0.015)
        az = math.sqrt(max(0.0, g * g - ax * ax - ay * ay)) + rng.gauss(0, 0.015)
        shaking = growth > 0.35 and reach > 0.4 and rng.random() < 0.55 * reach * growth
        packet = {
            "node_id": node_id, "timestamp_ms": step * 500,
            "temperature": round(29.5 + rng.gauss(0, 0.1), 2), "humidity": round(68 + rng.gauss(0, 0.3), 2),
            "pressure": round(101290 + rng.gauss(0, 4), 2), "altitude": round(2.7 + rng.gauss(0, 0.05), 2),
            "ax": round(ax, 3), "ay": round(ay, 3), "az": round(az, 3),
            "tilt_angle": round(math.degrees(math.atan2(math.hypot(ax, ay), abs(az))), 2),
            "acceleration_magnitude": round(math.sqrt(ax * ax + ay * ay + az * az), 3),
            "vibration": int(shaking),
            "sound": int(820 + rng.gauss(0, 25) + (rng.uniform(600, 1500) if shaking and rng.random() < 0.3 else 0)),
            "soil": 0.0, "latitude": 0.0, "longitude": 0.0, "satellites": 0,
            "classification": "abnormal" if shaking else "normal",
            "rssi": int(-38 - math.hypot(spot["x"] - 20, spot["y"] - 10) / 4 + rng.gauss(0, 1.5)),
            "snr": round(8 + rng.gauss(0, 0.6), 2),
        }
        if spot.get("demo_via"):
            packet["via"] = spot["demo_via"]
        return json.dumps(packet)
