"""Packet parsing and ground-movement assessment for TeraMesh.

Alarm levels are rules: each node learns its own quiet baseline (gravity
vector, noise floor of the sound sensor) and later readings are judged against
that baseline and the limits in config.json. The optional model in model.py
adds an advisory reading of the movement pattern and never changes a level.
"""

import json
import math
import re
import statistics
from collections import deque

import model

LEVELS = ("normal", "watch", "warning", "critical")
NORMAL, WATCH, WARNING, CRITICAL = range(4)

NUMERIC_KEYS = (
    "timestamp_ms", "temperature", "humidity", "pressure", "altitude",
    "ax", "ay", "az", "tilt_angle", "acceleration_magnitude",
    "vibration", "sound", "soil", "latitude", "longitude", "satellites",
    "rssi", "snr", "displacement_mm", "crack",
    "tilt_anomaly", "vibration_anomaly", "sound_anomaly", "temperature_anomaly",
    "acceleration_anomaly", "edge_state", "edge_class", "edge_confidence", "edge_eta_min",
    "edge_tilt_change", "hops",
)

BASELINE_SAMPLES = 20
BASELINE_MAX_SPREAD_DEG = 1.5
SOUND_UNSTEADY_MAD = 250  # ADC counts; a quiet microphone varies far less
TX_INTERVAL_MS = 500

_BAD_NUMBER = re.compile(r"(?<=[:\[,])\s*-?(?:nan|inf|ovf)(?=\s*[,}\]])", re.I)


def parse_line(line):
    """Return the packet dict found in a serial line, or None."""
    start, end = line.find("{"), line.rfind("}")
    if start < 0 or end <= start:
        return None
    body = _BAD_NUMBER.sub("null", line[start:end + 1])
    try:
        raw = json.loads(body, parse_constant=lambda _: None)
    except ValueError:
        return None
    node_id = raw.get("node_id") if isinstance(raw, dict) else None
    if not isinstance(node_id, int) or not 0 < node_id < 256:
        return None

    packet = {"node_id": node_id}
    for key in NUMERIC_KEYS:
        value = raw.get(key)
        if isinstance(value, (int, float)) and math.isfinite(value):
            packet[key] = value
    if isinstance(raw.get("classification"), str):
        packet["classification"] = raw["classification"][:11]
    via = raw.get("via")
    if isinstance(via, int) and 0 < via < 256:
        packet["via"] = via
    return packet


def unit(v):
    n = math.sqrt(sum(c * c for c in v))
    return tuple(c / n for c in v) if n > 1e-6 else None


def angle_deg(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    return math.degrees(math.acos(max(-1.0, min(1.0, dot))))


def median_vector(vectors):
    return tuple(statistics.median(v[i] for v in vectors) for i in range(3))


def slope_per_minute(series):
    """Least-squares slope of (seconds, value) pairs, in value per minute."""
    n = len(series)
    mt = sum(t for t, _ in series) / n
    mv = sum(v for _, v in series) / n
    den = sum((t - mt) ** 2 for t, _ in series)
    if den <= 0:
        return 0.0
    return 60.0 * sum((t - mt) * (v - mv) for t, v in series) / den


class Node:
    def __init__(self, node_id, baseline=None):
        self.id = node_id
        self.baseline = baseline
        self.calib = deque(maxlen=BASELINE_SAMPLES)
        self.recent = deque(maxlen=6)
        self.vib = deque()
        self.tilt_series = deque()
        self.history = deque(maxlen=1200)
        self.window = deque()  # recent (t, tilt, vibration, magnitude) for the model
        self.probs = None
        self.model_rapid = False
        self.latest = {}
        self.interval_ms = TX_INTERVAL_MS
        self.steps = deque(maxlen=10)    # recent gaps between packet timestamps
        self.heard = deque(maxlen=32)    # recent timestamps, to spot mesh copies
        self.edge_rapid = False
        self.first_seen = None
        self.last_seen = None
        self.received = 0
        self.missed = 0
        self.reboots = 0
        self.level = NORMAL
        self.reasons = []
        self.link = "live"
        self.tilt_change = None
        self.lean = (0.0, 0.0)
        self.rate = None
        self.eta_min = None
        self.vib_fraction = 0.0
        self._up = 0
        self._down = 0

    def rezero(self):
        self.baseline = None
        self.calib.clear()
        self.tilt_series.clear()
        self.forget_pattern()
        self.tilt_change = self.rate = self.eta_min = None
        self.lean = (0.0, 0.0)
        self.level, self.reasons, self._up, self._down = NORMAL, [], 0, 0

    def forget_pattern(self):
        self.window.clear()
        self.probs = None
        self.model_rapid = False


class Engine:
    def __init__(self, config, baselines=None, net=None):
        self.config = config
        self.net = net
        self.limits = config["limits"]
        self.saved_baselines = dict(baselines or {})
        self.nodes = {}
        self.events = deque(maxlen=200)
        self._event_id = 0

    # -- events -----------------------------------------------------------
    def log(self, now, node_id, level, text):
        self._event_id += 1
        event = {"id": self._event_id, "t": now, "node": node_id,
                 "level": level, "text": text, "ack": False}
        self.events.append(event)
        return event

    def ack(self, event_id=None):
        for event in self.events:
            if event_id is None or event["id"] == event_id:
                event["ack"] = True

    def baselines(self):
        out = dict(self.saved_baselines)
        for node in self.nodes.values():
            if node.baseline:
                out[str(node.id)] = node.baseline
            else:
                out.pop(str(node.id), None)
        return out

    def rezero(self, node_id, now):
        node = self.nodes.get(node_id)
        if not node:
            return False
        node.rezero()
        self.saved_baselines.pop(str(node_id), None)
        self.log(now, node_id, NORMAL, "Baseline cleared by operator. Keep the node still for 10 s.")
        return True

    # -- ingest -----------------------------------------------------------
    def ingest(self, packet, now):
        node_id = packet["node_id"]
        node = self.nodes.get(node_id)
        ts = packet.get("timestamp_ms")
        prev_ts = None if node is None else node.latest.get("timestamp_ms")
        restarted = ts is not None and prev_ts is not None and ts < prev_ts - 5000
        if node is not None and ts is not None and not restarted:
            # the mesh can deliver a packet twice, or an older one late
            if ts in node.heard or (prev_ts is not None and ts < prev_ts):
                return None
        if node is None:
            node = Node(node_id, self.saved_baselines.get(str(node_id)))
            node.first_seen = now
            self.nodes[node_id] = node
            self.log(now, node_id, NORMAL, "Node joined the network.")

        if node.link != "live":
            self.log(now, node_id, NORMAL, "Link restored.")
            node.link = "live"
            node.recent.clear()
            node.forget_pattern()

        if restarted:
            node.reboots += 1
            node.forget_pattern()
            node.heard.clear()
            node.steps.clear()
            self.log(now, node_id, WATCH, "Node restarted (uptime counter went back).")
        elif ts is not None and prev_ts is not None and 0 < ts - prev_ts < 60000:
            node.steps.append(ts - prev_ts)
            node.interval_ms = max(TX_INTERVAL_MS, statistics.median(node.steps))
            node.missed += max(0, round((ts - prev_ts) / node.interval_ms) - 1)
        if ts is not None:
            node.heard.append(ts)

        node.received += 1
        node.last_seen = now
        node.latest = packet

        vector = None
        if all(k in packet for k in ("ax", "ay", "az")):
            vector = (packet["ax"], packet["ay"], packet["az"])
            if unit(vector) is None:
                vector = None
        if vector:
            node.recent.append(vector)
            if node.baseline is None:
                self._calibrate(node, packet, vector, now)

        self._measure(node, packet, now)
        self._judge(node, packet, now)
        self._classify(node, packet, now)
        self._edge_report(node, packet, now)

        sample = {
            "t": round(now, 2),
            "tilt": None if node.tilt_change is None else round(node.tilt_change, 3),
            "vib": packet.get("vibration"),
            "sound": packet.get("sound"),
            "mag": packet.get("acceleration_magnitude"),
            "rssi": packet.get("rssi"),
            "level": node.level,
        }
        node.history.append(sample)
        return node, sample

    def _calibrate(self, node, packet, vector, now):
        node.calib.append((vector, packet.get("sound")))
        if len(node.calib) < BASELINE_SAMPLES:
            return
        mean = unit(median_vector([v for v, _ in node.calib]))
        spread = max(angle_deg(unit(v), mean) for v, _ in node.calib)
        if spread > BASELINE_MAX_SPREAD_DEG:
            return  # node is being handled; keep sliding until it is still
        sounds = [s for _, s in node.calib if s is not None]
        med = statistics.median(sounds) if sounds else 0
        mad = statistics.median(abs(s - med) for s in sounds) if sounds else 0
        raw = median_vector([v for v, _ in node.calib])
        node.baseline = {
            "vector": [round(c, 4) for c in raw],
            "magnitude": round(math.sqrt(sum(c * c for c in raw)), 3),
            "sound_median": med,
            "sound_mad": mad,
            "at": now,
        }
        self.log(now, node.id, NORMAL, "Baseline recorded. Tilt is now measured from this position.")

    def _measure(self, node, packet, now):
        vib = 1 if packet.get("vibration") else 0
        node.vib.append((now, vib))
        while node.vib and now - node.vib[0][0] > 30:
            node.vib.popleft()
        # Share of packets, with a floor of 10 s worth so the first few cannot dominate.
        node.vib_fraction = sum(v for _, v in node.vib) / max(len(node.vib), int(10000 // node.interval_ms))

        if not node.baseline or not node.recent:
            return
        current = unit(median_vector(node.recent))
        base = unit(node.baseline["vector"])
        if not current or not base:
            return
        node.tilt_change = angle_deg(current, base)
        # Accelerometer reads "up"; the case leans opposite to the change in x, y.
        node.lean = (-(current[0] - base[0]), -(current[1] - base[1]))

        node.tilt_series.append((now, node.tilt_change))
        while node.tilt_series and now - node.tilt_series[0][0] > 60:
            node.tilt_series.popleft()
        if len(node.tilt_series) >= 20 and now - node.tilt_series[0][0] >= 30:
            node.rate = slope_per_minute(node.tilt_series)
        else:
            node.rate = None

    def _judge(self, node, packet, now):
        lim = self.limits
        found = []  # (level, channel, text)

        tilt = node.tilt_change
        if tilt is not None:
            for level, key in ((CRITICAL, "tilt_critical_deg"), (WARNING, "tilt_warning_deg"), (WATCH, "tilt_watch_deg")):
                if tilt >= lim[key]:
                    found.append((level, "tilt", f"Tilt moved {tilt:.1f}° from baseline (limit {lim[key]}°)."))
                    break
            if node.rate is not None and node.rate >= lim["rate_warning_deg_per_min"] and tilt >= lim["tilt_watch_deg"] / 2:
                found.append((WARNING, "rate", f"Tilt still increasing at {node.rate:.2f}°/min."))

        if node.vib_fraction >= lim["vibration_sustained_fraction"]:
            found.append((WARNING, "vibration", f"Sustained vibration: {node.vib_fraction:.0%} of the last 30 s."))
        elif any(v for t, v in node.vib if now - t <= 5):
            found.append((WATCH, "vibration", "Vibration switch triggered."))

        sound = packet.get("sound")
        if sound is not None and node.baseline and node.baseline["sound_mad"] <= SOUND_UNSTEADY_MAD:
            med = node.baseline["sound_median"]
            floor = max(1.4826 * node.baseline["sound_mad"], 60)
            if sound - med > max(6 * floor, 500):
                found.append((WATCH, "sound", f"Noise burst: {sound:.0f} against a usual {med:.0f}."))

        mag = packet.get("acceleration_magnitude")
        if mag is not None and node.baseline and abs(mag - node.baseline["magnitude"]) >= lim["shock_ms2"]:
            found.append((WATCH, "shock", f"Shock: acceleration {mag:.2f} m/s²."))

        temp = packet.get("temperature")
        if temp is not None and temp > lim["temperature_max_c"]:
            found.append((WATCH, "temperature", f"Temperature {temp:.0f} °C."))

        if packet.get("crack"):
            found.append((CRITICAL, "crack", "Crack sensor open."))
        disp = packet.get("displacement_mm")
        if disp is not None and abs(disp) >= lim["displacement_warning_mm"]:
            found.append((WARNING, "displacement", f"Ground stretch {disp:.1f} mm."))

        target = max((f[0] for f in found), default=NORMAL)
        # Movement confirmed by a second, independent sensor is taken more seriously.
        channels = {f[1] for f in found}
        if "tilt" in channels and channels & {"vibration", "shock", "sound"} and WATCH <= target < CRITICAL:
            target += 1
            found.append((target, "both", "Raised one level: tilt and vibration or noise seen together."))

        # Require a few packets to raise an alarm and many more to clear it.
        previous = node.level
        if target > node.level:
            node._up, node._down = node._up + 1, 0
            if target == WATCH or node._up >= 3:
                node.level, node._up = target, 0
        elif target < node.level:
            node._down, node._up = node._down + 1, 0
            if node._down >= 10:
                node.level, node._down = target, 0
        else:
            node._up = node._down = 0

        if target >= node.level:
            node.reasons = [text for _, _, text in sorted(found, key=lambda f: -f[0])]

        if node.level > previous and node.level >= WARNING:
            self.log(now, node.id, node.level, node.reasons[0] if node.reasons else "Limit exceeded.")
        elif previous >= WARNING and node.level < WARNING:
            self.log(now, node.id, NORMAL, "Back below warning limits.")

        node.eta_min = None
        if tilt is not None and node.rate and node.rate > 0.05 and lim["tilt_watch_deg"] <= tilt < lim["tilt_critical_deg"]:
            node.eta_min = (lim["tilt_critical_deg"] - tilt) / node.rate

    def _classify(self, node, packet, now):
        """Advisory pattern reading from the synthetic-trained model."""
        if not self.net or node.tilt_change is None:
            return
        node.window.append((now, node.tilt_change, 1 if packet.get("vibration") else 0,
                            packet.get("acceleration_magnitude")))
        while now - node.window[0][0] > model.WINDOW_S:
            node.window.popleft()
        x = model.features(list(node.window))
        if x is None:
            return
        p = model.forward(self.net, x)
        node.probs = p if node.probs is None else [0.85 * a + 0.15 * b for a, b in zip(node.probs, p)]
        rapid = node.probs[model.CLASSES.index("rapid")]
        if rapid >= 0.8 and not node.model_rapid:
            node.model_rapid = True
            self.log(now, node.id, WATCH, "Model reads the last minute as rapid movement.")
        elif rapid < 0.4:
            node.model_rapid = False

    def _edge_report(self, node, packet, now):
        """The node's own prediction (made on the ESP32). Logged when it turns to rapid movement."""
        rapid = (packet.get("edge_state") == 2 and packet.get("edge_class") == model.CLASSES.index("rapid")
                 and packet.get("edge_confidence", 0) >= 80)
        if rapid and not node.edge_rapid:
            self.log(now, node.id, WATCH, "Node predicts rapid movement.")
        node.edge_rapid = rapid

    def _model_view(self, node):
        if not self.net or node.link == "lost":
            return None
        span = node.window[-1][0] - node.window[0][0] if node.window else 0
        return {"probs": node.probs, "wait": max(0, round(model.MIN_S - span))}

    def tick(self, now):
        """Mark silent nodes. A node going quiet over a panel is itself a warning."""
        changed = False
        for node in self.nodes.values():
            age = now - node.last_seen
            stale = max(self.limits["stale_after_s"], 3 * node.interval_ms / 1000)
            link = "lost" if age > self.limits["lost_after_s"] else "stale" if age > stale else "live"
            if link != node.link:
                node.link = link
                changed = True
                if link == "lost":
                    self.log(now, node.id, WARNING, f"No packets for {age:.0f} s. Check the node and the ground around it.")
        return changed

    # -- views ------------------------------------------------------------
    def layout(self, node_id):
        configured = self.config["nodes"].get(str(node_id))
        if configured:
            return dict(configured, surveyed=True)
        site = self.config["site"]
        return {"label": f"N{node_id}", "surveyed": False,
                "x": site["width_m"] * ((node_id * 0.37) % 0.8 + 0.1),
                "y": site["length_m"] * ((node_id * 0.61) % 0.8 + 0.1)}

    def snapshot(self, now):
        nodes = []
        for node in sorted(self.nodes.values(), key=lambda n: n.id):
            total = node.received + node.missed
            level = node.level
            reasons = node.reasons
            if node.link == "lost":
                level = max(level, WARNING)
                reasons = ["Link lost. Readings below are the last received."] + reasons
            nodes.append({
                "id": node.id,
                "layout": self.layout(node.id),
                "level": level,
                "link": node.link,
                "age": round(now - node.last_seen, 1),
                "reasons": reasons[:4],
                "latest": node.latest,
                "baseline": node.baseline,
                "calibrating": None if node.baseline else [len(node.calib), BASELINE_SAMPLES],
                "tilt_change": node.tilt_change,
                "lean": node.lean,
                "rate": node.rate,
                "eta_min": node.eta_min,
                "model": self._model_view(node),
                "vib_fraction": node.vib_fraction,
                "received": node.received,
                "delivery": node.received / total if total else None,
                "reboots": node.reboots,
            })
        return nodes
