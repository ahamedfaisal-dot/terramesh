"""TeraMesh dashboard server.

    python server.py                  read the receiver port set in config.json
    python server.py --port COM12     read a different port
    python server.py --demo           simulated feed, no hardware needed

Needs only the standard library plus pyserial. Works without internet.
"""

import argparse
import csv
import io
import json
import os
import queue
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import model
import outbound
from engine import Engine, NUMERIC_KEYS, parse_line
from sources import DemoSource, SerialSource, list_ports

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
DATA = ROOT / "data"
STATIC = {
    "/": ("index.html", "text/html"),
    "/app.css": ("app.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
    "/scene.js": ("scene.js", "text/javascript"),
    "/strips.js": ("strips.js", "text/javascript"),
}


class Store:
    """Every live packet goes to SQLite so the record survives restarts and offline use."""

    def __init__(self, path):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS packets "
                        "(t REAL, node INTEGER, level INTEGER, tilt_change REAL, body TEXT)")
        self.db.commit()
        self.lock = threading.Lock()

    def add(self, t, node, body):
        with self.lock:
            self.db.execute("INSERT INTO packets VALUES (?,?,?,?,?)",
                            (t, node.id, node.level, node.tilt_change, json.dumps(body)))
            self.db.commit()

    def rows_after(self, last_id, limit):
        with self.lock:
            rows = self.db.execute("SELECT rowid,t,node,level,tilt_change,body FROM packets "
                                   "WHERE rowid>? ORDER BY rowid LIMIT ?", (last_id, limit)).fetchall()
        return [{"id": i, "received_at": t, "node": node, "level": level, "tilt_change": tilt,
                 "packet": json.loads(body)} for i, t, node, level, tilt, body in rows]

    def csv(self):
        keys = [k for k in NUMERIC_KEYS]
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["received_at", "node_id", "level", "tilt_change_deg", *keys, "classification"])
        with self.lock:
            rows = self.db.execute("SELECT t,node,level,tilt_change,body FROM packets ORDER BY t").fetchall()
        for t, node, level, tilt, body in rows:
            packet = json.loads(body)
            cls = str(packet.get("classification", ""))
            if cls[:1] in ("=", "+", "-", "@"):
                cls = "'" + cls  # radio text must not run as a spreadsheet formula
            writer.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)), node, level,
                             "" if tilt is None else round(tilt, 3),
                             *[packet.get(k, "") for k in keys], cls])
        return out.getvalue()


class Hub:
    """Holds the current engine and source and pushes changes to every browser."""

    def __init__(self, config, data_dir):
        self.config = config
        self.net = model.load(ROOT / "model.json")
        self.lock = threading.RLock()
        self.switch_lock = threading.Lock()
        self.clients = set()
        self.store = Store(data_dir / "teramesh.db")
        settings = outbound.load_settings()
        site = config["site"]["name"]
        self.alerts = outbound.Alerts(settings, site, self.note)
        self.sync = outbound.CloudSync(settings, site, self.store, data_dir / "sync_state.json", self.note)
        self.alerted_id = 0
        self.baseline_file = data_dir / "baselines.json"
        self.source = None
        self.generation = 0
        self.kind = "none"
        self.status = {"state": "idle", "text": "No source selected", "port": None}
        self.lines = 0
        self.rejected = 0
        self.engine = self._new_engine("none")

    def _new_engine(self, kind):
        saved = {}
        if kind == "serial" and self.baseline_file.exists():
            try:
                saved = json.loads(self.baseline_file.read_text())
            except ValueError:
                saved = {}
        return Engine(self.config, saved, self.net)

    def select(self, kind, port=None, baud=115200):
        with self.switch_lock:
            old = self.source
            with self.lock:
                self.generation += 1
                generation = self.generation
                self.source = None
            if old:
                old.stop()
            with self.lock:
                self.kind = kind
                self.engine = self._new_engine(kind)
                self.alerted_id = 0
                self.lines = self.rejected = 0
                self.status = {"state": "idle", "text": "No source selected", "port": port}
                on_line = lambda line: self.on_line(generation, line)
                on_status = lambda state, text: self.on_status(generation, state, text)
                if kind == "serial":
                    self.source = SerialSource(port, baud, on_line, on_status)
                elif kind == "demo":
                    self.source = DemoSource(self.config, on_line, on_status)
                self.publish("init", self.init_payload())
                if self.source:
                    self.source.start()

    def on_line(self, generation, line):
        with self.lock:
            if generation != self.generation or not line:
                return
            self.lines += 1
            packet = parse_line(line)
            if packet is None:
                self.rejected += 1
                if "LORA_INIT_FAILED" in line:
                    self.engine.log(time.time(), 0, 3, "Receiver reports LORA_INIT_FAILED. Check the SX1278 wiring.")
                elif "LORA_RECEIVER_READY" in line:
                    self.engine.log(time.time(), 0, 0, "Receiver ready.")
                return
            now = time.time()
            had_baseline = {n.id for n in self.engine.nodes.values() if n.baseline}
            result = self.engine.ingest(packet, now)
            if result is None:  # a second copy of a packet, relayed by the mesh
                return
            node, sample = result
            if self.kind == "serial":
                self.store.add(now, node, packet)
                if node.baseline and node.id not in had_baseline:
                    self.save_baselines()
            self.publish("sample", {"node": node.id, "sample": sample, "state": self.state(now)})

    def note(self, text):
        with self.lock:
            self.engine.log(time.time(), 0, 0, text)

    def forward_alerts(self):
        """Pass new events on. Only live data: a demonstration must never alert anyone."""
        for event in list(self.engine.events):
            if event["id"] > self.alerted_id:
                self.alerted_id = event["id"]
                if self.kind == "serial":
                    self.alerts.submit(dict(event))

    def on_status(self, generation, state, text):
        with self.lock:
            if generation != self.generation:
                return
            self.status = dict(self.status, state=state, text=text)
            self.publish("state", self.state(time.time()))

    def save_baselines(self):
        self.baseline_file.write_text(json.dumps(self.engine.baselines(), indent=1))

    def state(self, now):
        return {
            "now": now,
            "kind": self.kind,
            "status": self.status,
            "lines": self.lines,
            "rejected": self.rejected,
            "nodes": self.engine.snapshot(now),
            "events": list(self.engine.events)[-60:],
        }

    def init_payload(self):
        return {
            "config": self.config,
            "model": self.net and dict(self.net["info"], names=list(model.CLASS_NAMES)),
            "state": self.state(time.time()),
            "history": {str(n.id): list(n.history) for n in self.engine.nodes.values()},
        }

    def publish(self, event, payload):
        message = f"event: {event}\ndata: {json.dumps(payload)}\n\n".encode()
        for client in list(self.clients):
            try:
                client.put_nowait(message)
            except queue.Full:
                self.clients.discard(client)

    def tick_forever(self):
        while True:
            time.sleep(1)
            with self.lock:
                now = time.time()
                self.engine.tick(now)
                self.forward_alerts()
                self.publish("state", self.state(now))


def make_handler(hub):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, code, body, content_type="application/json", extra=None):
            if not isinstance(body, bytes):
                body = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = urlparse(self.path).path
            if path in STATIC:
                name, content_type = STATIC[path]
                self.send(200, (WEB / name).read_bytes(), content_type)
            elif path == "/events":
                self.stream()
            elif path == "/api/ports":
                self.send(200, json.dumps(list_ports()))
            elif path == "/export.csv":
                self.send(200, hub.store.csv(), "text/csv",
                          {"Content-Disposition": "attachment; filename=teramesh_log.csv"})
            else:
                self.send(404, "{}")

        def stream(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            client = queue.Queue(maxsize=400)
            with hub.lock:
                first = f"event: init\ndata: {json.dumps(hub.init_payload())}\n\n".encode()
                hub.clients.add(client)
            try:
                self.wfile.write(first)
                while client in hub.clients:
                    try:
                        self.wfile.write(client.get(timeout=10))
                    except queue.Empty:
                        self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
            except OSError:
                pass
            finally:
                hub.clients.discard(client)

        def do_POST(self):
            # Controls work only from this computer, and only from the dashboard page itself
            # (another website cannot set this header without a preflight we never answer).
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            if (self.client_address[0] != "127.0.0.1" or host not in ("127.0.0.1", "localhost")
                    or self.headers.get("X-TeraMesh") != "1"):
                return self.send(403, json.dumps({"error": "Controls are only available on the gateway computer."}))
            try:
                length = min(int(self.headers.get("Content-Length") or 0), 4096)
                body = json.loads(self.rfile.read(length) or b"{}")
                path = urlparse(self.path).path
                if path == "/api/source":
                    kind = body.get("kind")
                    if kind not in ("serial", "demo", "none"):
                        raise ValueError("unknown source")
                    port = str(body.get("port") or "")
                    if kind == "serial" and port not in [p["device"] for p in list_ports()]:
                        raise ValueError(f"{port or 'Port'} is not connected")
                    hub.select(kind, port or None, int(body.get("baud") or 115200))
                elif path == "/api/rezero":
                    with hub.lock:
                        hub.engine.rezero(int(body["node"]), time.time())
                        if hub.kind == "serial":
                            hub.save_baselines()
                        hub.publish("state", hub.state(time.time()))
                elif path == "/api/ack":
                    with hub.lock:
                        hub.engine.ack(body.get("id"))
                        hub.publish("state", hub.state(time.time()))
                else:
                    return self.send(404, "{}")
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                return self.send(400, json.dumps({"error": str(exc)}))
            self.send(200, '{"ok": true}')

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", help="receiver COM port, e.g. COM12 (or a pyserial URL)")
    parser.add_argument("--baud", type=int)
    parser.add_argument("--demo", action="store_true", help="simulated feed")
    parser.add_argument("--http", type=int, default=8765, help="dashboard web port")
    parser.add_argument("--lan", action="store_true",
                        help="let phones on the same network view the dashboard (no password)")
    args = parser.parse_args()

    DATA.mkdir(exist_ok=True)
    config = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    hub = Hub(config, DATA)
    # Windows would otherwise let a second copy share the web port and fight over the COM port.
    ThreadingHTTPServer.allow_reuse_address = os.name != "nt"
    try:
        server = ThreadingHTTPServer(("0.0.0.0" if args.lan else "127.0.0.1", args.http), make_handler(hub))
    except OSError:
        raise SystemExit(f"Port {args.http} is in use. Is the dashboard already running? http://localhost:{args.http}")
    server.daemon_threads = True

    if args.demo:
        hub.select("demo")
    else:
        receiver = config.get("receiver", {})
        port = args.port or receiver.get("port")
        if port:
            hub.select("serial", port, args.baud or receiver.get("baud") or 115200)
    threading.Thread(target=hub.tick_forever, daemon=True).start()
    hub.alerts.start()
    hub.sync.start()

    print(f"TeraMesh dashboard: http://localhost:{args.http}   (Ctrl+C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
