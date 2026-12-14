# TeraMesh dashboard

The full story of the project is in [../README.md](../README.md). This page is the short reference.

Live surface-subsidence monitor. Reads the LoRa receiver (`rx.ino`) over USB with pyserial.

## Run

Double-click `start.bat`, or:

```powershell
.\start.bat
```

Then open http://localhost:8765. The receiver port is set in `config.json` (now `COM13`).
Close the Arduino Serial Monitor first, because only one program can hold a COM port.

| Option | Effect |
|---|---|
| `--port COM12` | use a different port |
| `--demo` | simulated six-node feed (nothing is recorded) |
| `--lan` | let phones on the same Wi-Fi view it (no password; controls stay on this PC) |

## What the levels mean

Each node records a baseline of 20 reports while still. Tilt is measured as the change from that baseline.

| Level | Default trigger (`config.json` → `limits`) |
|---|---|
| Watch | tilt moved 1°, or one vibration / noise / shock event |
| Warning | tilt moved 2.5°, tilt rising 0.8°/min, vibration 30 % of the time, or node silent 15 s |
| Critical | tilt moved 6°, or a crack detector opens |

Tilt seen together with vibration, shock or noise raises the level by one step.

These limits are starting values. Set them from field data before anyone relies on them.

## Files

- `engine.py` – packet parsing, baseline and alarm rules
- `model.py`, `train_model.py`, `model.json` – the pattern model (see below)
- `sources.py` – serial reader and demo feed
- `server.py` – web server, live stream, SQLite log, CSV export
- `web/` – the dashboard (no internet or external libraries needed)
- `data/` – `teramesh.db` (every live packet) and `baselines.json`

## Pattern model

A small neural network (9 inputs, 14 hidden units, 4 outputs) reads the last 30–60 s of one node
and says which pattern it resembles: stable, disturbance (handling, knocks, traffic), slow creep
or rapid movement. It runs twice: on the ESP32 (`tx/edge_model.h`, weights in `tx/edge_weights.h`)
and on the gateway PC. It never changes an alarm level. `tests/test_edge.py` checks that both give
the same answers. After retraining, upload `tx.ino` again.

It is trained on **synthetic data only**; the accuracy `train_model.py` prints is accuracy on
synthetic data and says nothing about a real mine. It is tuned to demonstration time scales:
real subsidence develops over hours or days, so retrain on longer windows with field recordings.

```powershell
.venv\Scripts\python.exe train_model.py
```

## Alerts and cloud copy

Copy `notify.example.json` to `notify.json`, fill in your mail or webhook details and set
`enabled` to `true`. For Gmail use an app password. Then check it:

```powershell
.venv\Scripts\python.exe outbound.py --test
```

Warnings and critical events from the **live** receiver are sent; the demonstration never sends.
Set `cloud_sync.url` to upload the log as JSON batches; rows wait on this PC while offline.

## Firmware

`..\tx\tx.ino` (ESP32 node) and `..\rx\rx.ino` (ESP8266 gateway) share a 112-byte frame: 100 bytes of
telemetry plus the node's prediction and mesh path. Upload both. The receiver also still accepts the
old 100-byte packet.

For each node set its own `NODE_ID`, and the same `NODE_COUNT` on all (it spaces out transmissions:
0.5 s for one node, 2 s for two, 3 s for three or more). Nodes repeat each other's packets up to
`MAX_HOPS` times. Relaying has **not been tested with real radios**, and beyond about three nodes
this simple flooding will lose packets to collisions.

The node records its own baseline on first start and keeps it through power cuts. Hold **BOOT** for
2 s to re-zero it. The dashboard's **Re-zero** button is separate. After uploading, do both.
The sketches as they were before are in `..\firmware_original\`.

## Tests

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests
```

## Not built yet

- SMS (needs a paid provider; a webhook can feed one)
- A map on real geography (needs the site's surveyed coordinates)
- A model trained on field data
- Displacement and crack readings appear once the node sends `displacement_mm` / `crack`
