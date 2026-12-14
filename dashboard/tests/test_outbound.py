"""Alerts and cloud sync, checked against a throwaway server on this computer."""

import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import outbound  # noqa: E402
from engine import Engine  # noqa: E402
from server import Store  # noqa: E402

CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
EVENT = {"node": 1, "level": 3, "t": 0, "text": "Tilt moved 7°."}


class Receiver(BaseHTTPRequestHandler):
    bodies = []
    status = 200

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        type(self).bodies.append(json.loads(body))
        self.send_response(type(self).status)
        self.end_headers()

    def log_message(self, *args):
        pass


class OutboundTests(unittest.TestCase):
    def setUp(self):
        Receiver.bodies, Receiver.status = [], 200
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/"
        self.folder = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.folder.cleanup()

    def test_only_serious_events_and_no_repeats(self):
        alerts = outbound.Alerts({"webhook": {"enabled": True, "url": self.url}}, "Panel A", print)
        self.assertFalse(alerts.submit(dict(EVENT, level=1), now=0))
        self.assertTrue(alerts.submit(EVENT, now=0))
        self.assertFalse(alerts.submit(EVENT, now=100))
        self.assertTrue(alerts.submit(EVENT, now=700))

    def test_webhook_message(self):
        alerts = outbound.Alerts({"webhook": {"enabled": True, "url": self.url}}, "Panel A", print)
        alerts.deliver("webhook", EVENT)
        self.assertEqual(Receiver.bodies[0]["level"], "Critical")
        self.assertIn("Tilt moved", Receiver.bodies[0]["text"])

    def test_email_message(self):
        cfg = {"smtp_host": "mail.invalid", "smtp_port": 465, "username": "a@example.com",
               "password": "x", "to": ["b@example.com"]}
        alerts = outbound.Alerts({"email": dict(cfg, enabled=True)}, "Panel A", print)
        with mock.patch("outbound.smtplib.SMTP_SSL") as smtp:
            alerts.deliver("email", EVENT)
        message = smtp.return_value.__enter__.return_value.send_message.call_args[0][0]
        self.assertEqual(message["To"], "b@example.com")
        self.assertIn("Critical", message["Subject"])

    def test_nothing_enabled_sends_nothing(self):
        self.assertFalse(outbound.Alerts({}, "Panel A", print).submit(EVENT, now=0))

    def test_sync_keeps_place_and_retries_after_failure(self):
        store = Store(Path(self.folder.name) / "log.db")
        node, _ = Engine(CONFIG).ingest({"node_id": 1, "timestamp_ms": 500}, 1000.0)
        for i in range(3):
            store.add(1000.0 + i, node, {"node_id": 1, "timestamp_ms": 500 * i})
        sync = outbound.CloudSync({"cloud_sync": {"url": self.url}}, "Panel A", store,
                                  Path(self.folder.name) / "sync.json", print)
        Receiver.status = 500
        with self.assertRaises(Exception):
            sync.step()
        self.assertEqual(sync.last_id(), 0)  # nothing lost
        Receiver.status = 200
        self.assertEqual(sync.step(), 3)
        self.assertEqual(sync.step(), 0)
        self.assertEqual(len(Receiver.bodies[-1]["packets"]), 3)
        store.db.close()


if __name__ == "__main__":
    unittest.main()
