"""What leaves the gateway PC: alert messages and the cloud copy of the log.

Both are off until notify.json exists (copy notify.example.json). That file holds
passwords, so it is kept apart from config.json, which the browser receives.

    python outbound.py --test     send one test alert with your settings
"""

import json
import os
import queue
import smtplib
import sys
import threading
import time
import urllib.request
from email.message import EmailMessage
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LEVEL_NAMES = ("Normal", "Watch", "Warning", "Critical")
RETRY_AFTER_S = 30


def load_settings(path=ROOT / "notify.json"):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        print(f"notify.json ignored: {exc}", file=sys.stderr)
        return {}


def post_json(url, payload, timeout=10):
    request = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json", "User-Agent": "teramesh"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        response.read()


def send_email(cfg, subject, body):
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = cfg.get("from") or cfg["username"]
    message["To"] = ", ".join(cfg["to"])
    message.set_content(body)
    port = int(cfg.get("smtp_port", 465))
    password = os.environ.get("TERAMESH_SMTP_PASSWORD") or cfg.get("password", "")
    server_class = smtplib.SMTP_SSL if port == 465 else smtplib.SMTP
    with server_class(cfg["smtp_host"], port, timeout=15) as server:
        if port != 465:
            server.starttls()
        if cfg.get("username"):
            server.login(cfg["username"], password)
        server.send_message(message)


class Alerts:
    """Sends warning and critical events. Keeps trying while the internet is down."""

    def __init__(self, settings, site, report):
        self.settings = settings
        self.site = site
        self.report = report  # called with a line for the dashboard's event log
        self.pending = queue.Queue(maxsize=100)
        self.last_sent = {}
        self.channels = [name for name in ("email", "webhook") if settings.get(name, {}).get("enabled")]

    def start(self):
        if self.channels:
            threading.Thread(target=self._run, daemon=True).start()

    def submit(self, event, now=None):
        """Queue an event if it is serious enough and not a repeat. Returns True if queued."""
        if not self.channels or event["level"] < self.settings.get("min_level", 2):
            return False
        now = time.time() if now is None else now
        key = (event["node"], event["level"])
        if now - self.last_sent.get(key, -1e12) < self.settings.get("repeat_after_s", 600):
            return False
        try:
            for channel in self.channels:
                self.pending.put_nowait((channel, event))
        except queue.Full:
            return False
        self.last_sent[key] = now
        return True

    def deliver(self, channel, event):
        level = LEVEL_NAMES[event["level"]]
        who = f"node {event['node']}" if event["node"] else "gateway"
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(event["t"]))
        subject = f"TeraMesh {level}: {who}, {self.site}"
        text = f"{level} at {when}\n{self.site}, {who}\n\n{event['text']}"
        if channel == "email":
            send_email(self.settings["email"], subject, text)
        else:
            post_json(self.settings["webhook"]["url"],
                      {"text": f"{subject}\n{event['text']}", "level": level, "node": event["node"],
                       "site": self.site, "time": when})

    def _run(self):
        failing = set()
        while True:
            channel, event = self.pending.get()
            while True:
                try:
                    self.deliver(channel, event)
                    failing.discard(channel)
                    self.report(f"Alert sent by {channel}.")
                    break
                except Exception as exc:  # any failure: say so once, then retry
                    if channel not in failing:
                        failing.add(channel)
                        self.report(f"Alert by {channel} failed ({type(exc).__name__}). Retrying.")
                    time.sleep(RETRY_AFTER_S)


class CloudSync:
    """Uploads the local log in batches and remembers how far it got."""

    def __init__(self, settings, site, store, state_file, report):
        self.url = settings.get("cloud_sync", {}).get("url", "")
        self.every = max(5, settings.get("cloud_sync", {}).get("every_s", 30))
        self.site = site
        self.store = store
        self.state_file = Path(state_file)
        self.report = report

    def start(self):
        if self.url:
            threading.Thread(target=self._run, daemon=True).start()

    def last_id(self):
        try:
            return int(json.loads(self.state_file.read_text())["last_id"])
        except (OSError, ValueError, KeyError):
            return 0

    def step(self):
        """Send the next batch. Returns how many rows the server accepted."""
        rows = self.store.rows_after(self.last_id(), 200)
        if not rows:
            return 0
        post_json(self.url, {"site": self.site, "packets": rows})
        self.state_file.write_text(json.dumps({"last_id": rows[-1]["id"]}))
        return len(rows)

    def _run(self):
        offline = False
        while True:
            try:
                while self.step() == 200:  # catch up after an outage
                    pass
                if offline:
                    offline = False
                    self.report("Cloud sync resumed.")
            except Exception as exc:
                if not offline:
                    offline = True
                    self.report(f"Cloud sync offline ({type(exc).__name__}). Data is kept locally.")
            time.sleep(self.every)


def main():
    settings = load_settings()
    alerts = Alerts(settings, "test site", print)
    if not alerts.channels:
        raise SystemExit("Nothing enabled. Copy notify.example.json to notify.json and fill it in.")
    event = {"node": 1, "level": 2, "t": time.time(), "text": "This is a test alert. No action needed."}
    for channel in alerts.channels:
        alerts.deliver(channel, event)
        print(f"Test alert sent by {channel}.")


if __name__ == "__main__":
    main()
