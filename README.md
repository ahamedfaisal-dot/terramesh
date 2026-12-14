# TeraMesh

**A wireless surface mesh network for watching the ground above a mine.**

Small sensor nodes sit on the surface over an underground panel. Each one notices when it tips,
shakes or hears something, forms its own opinion about what that means, and says so over LoRa radio.
A receiver plugged into an ordinary PC collects what they say. The PC draws the ground in 3D, keeps a
record, and raises its voice when something moves. No internet is needed for any of that.

---

## Contents

1. [The problem](#1-the-problem)
2. [The system at a glance](#2-the-system-at-a-glance)
3. [The life of one reading](#3-the-life-of-one-reading)
4. [When does it raise an alarm?](#4-when-does-it-raise-an-alarm)
5. [The two small minds](#5-the-two-small-minds)
6. [A tour of the dashboard](#6-a-tour-of-the-dashboard)
7. [Building it](#7-building-it)
8. [Running it](#8-running-it)
9. [Settings](#9-settings)
10. [Alerts, records and the cloud copy](#10-alerts-records-and-the-cloud-copy)
11. [When something looks wrong](#11-when-something-looks-wrong)
12. [Inside the folder](#12-inside-the-folder)
13. [Testing](#13-testing)
14. [Where things stand](#14-where-things-stand)

---

## 1. The problem

Take coal out of a seam and you leave a space where rock used to be. The layers above that space
slowly, or sometimes suddenly, settle into it. At the surface this shows up as **subsidence**: a
shallow dish forming over the worked area, ground stretching at its rim, cracks opening, anything
standing there beginning to lean.

The awkward part is timing. A survey team with instruments gives very accurate answers, but only on
the days they visit. The ground does not keep to the visiting schedule.

TeraMesh takes the other approach: cheaper, rougher sensors that never leave. Each node answers a
few simple questions, over and over:

- Am I leaning differently from how I was left?
- Did something shake me?
- Is it unusually loud here?
- Is the weather around me normal?

No single node is a surveying instrument. A field of them, watched continuously, can say *where* the
ground started to move and *when*.

## 2. The system at a glance

```
   SURFACE NODE (ESP32)              GATEWAY (ESP8266)              CONTROL ROOM PC
 ┌───────────────────────┐        ┌────────────────────┐        ┌─────────────────────────┐
 │ tilt / acceleration   │        │                    │        │ reads USB with pyserial │
 │ vibration switch      │  LoRa  │ receives the frame │  USB   │ alarm rules             │
 │ sound level           │ ═════▶ │ prints it as one   │ ─────▶ │ movement model          │
 │ temperature, pressure │ 433MHz │ line of JSON       │ 115200 │ SQLite record           │
 │ soil moisture         │        │                    │        │ web dashboard           │
 │ on-node prediction    │        └────────────────────┘        │ email / webhook / cloud │
 └───────────┬───────────┘                                      └─────────────────────────┘
             │
             └── nodes can pass each other's packets along (the "mesh")
```

The work is split so that each part can fail without silencing the others. A node keeps sensing and
predicting even if the PC is off. The PC keeps recording and alarming even if the internet is down.

## 3. The life of one reading

Follow a single measurement from the soil to the screen.

### It is felt

On the ESP32, one task wakes every **20 milliseconds**. It reads the accelerometer, listens to the
microphone for 4 ms, and checks the vibration switch. The switch is also wired to an interrupt, so a
short rattle between two looks is not missed.

Twice a second (every 2 or 3 seconds when several nodes share the air) those samples are boiled down
into one report:

| Value | How it is summarised | Why |
|---|---|---|
| Acceleration X, Y, Z | average over the window | a steady tilt survives, noise cancels |
| Acceleration magnitude | the sample furthest from usual | a knock is not averaged away |
| Sound | largest peak-to-peak swing | one raw microphone reading says nothing about loudness |
| Vibration | 3 or more pulses, or the switch seen on for 100 ms in all | one stray pulse is not an event |
| Temperature, humidity, pressure | refreshed every 2 s | the DHT11 is slow |

A sensor that has not answered yet is sent as `null`. A made-up zero would look like a measurement.

### It is judged, on the spot

Before the report leaves, the node compares it with the position it was in when first installed (its
**baseline**) and runs a small neural network over the last minute. The result travels with the data:
*stable*, *disturbance*, *slow creep* or *rapid movement*, a confidence, and, if the tilt is growing
steadily, the minutes left until the critical angle.

The baseline is kept in the node's flash memory, so a power cut does not reset it. That matters: a
node that forgot its original position would quietly accept the sunken ground as the new normal.

### It travels

A second task, on the ESP32's other core, handles the radio, so a slow transmission never interrupts
sensing. The frame is **112 bytes**: 100 of measurements and 12 of prediction and route.

```
 LoRa: 433 MHz · spreading factor 7 · bandwidth 125 kHz · coding rate 4/5 · CRC on
```

A node that hears another node's frame repeats it once, after a short random pause, up to three hops.
Each repeat notes who carried it. That is how a node out of range of the gateway can still be heard.

### It comes ashore

The gateway does one thing. It turns each frame into one line of JSON on USB:

```json
{"node_id":1,"timestamp_ms":46300,"temperature":30.70,"humidity":72.50,"pressure":101295.00,
 "altitude":2.75,"ax":-0.745,"ay":-0.353,"az":9.061,"tilt_angle":5.20,
 "acceleration_magnitude":9.099,"vibration":1,"sound":835,"soil":0.00,"latitude":0.000000,
 "longitude":0.000000,"satellites":0,"classification":"abnormal","tilt_anomaly":0,
 "vibration_anomaly":1,"sound_anomaly":0,"temperature_anomaly":0,"acceleration_anomaly":0,
 "edge_state":2,"edge_class":0,"edge_confidence":97,"edge_tilt_change":0.08,"hops":0,
 "rssi":-35,"snr":7.75}
```

(Shown wrapped; on the wire it is a single line.)

### It is weighed again

The PC reads the line, throws away anything garbled, ignores a second copy delivered by the mesh, and
applies the alarm rules. It also notes what is *missing*. A node that falls silent over a working
panel may be a flat battery, or may be a node that has just gone into a crack. Silence is reported as
a warning.

## 4. When does it raise an alarm?

Alarm levels come from plain, readable rules. No neural network can raise or lower them.

Each node first records 20 reports while still (10 seconds for a single node, longer when reports are
spaced out). Tilt is then measured as **change from that
starting position**, so a node may be installed at any angle.

| Level | What triggers it (defaults) |
|---|---|
| **Normal** | nothing below applies |
| **Watch** | tilt moved 1°, or a single vibration, noise, shock or high-temperature event |
| **Warning** | tilt moved 2.5°, or still rising at 0.8° per minute, or vibrating 30 % of the last 30 s, or ground stretch of 5 mm, or silent for 15 s |
| **Critical** | tilt moved 6°, or a crack detector opens |

Two extra rules keep it sensible:

- **Two witnesses count for more.** If tilt is seen together with vibration, shock or noise, the level
  goes up one step.
- **Quick to worry, slow to relax.** A warning needs three packets in a row. Going back down needs ten.

These numbers are starting guesses. Replace them with values from field data before anyone depends on
them.

> The node also sends its own simple word, `normal` or `abnormal`, using fixed limits (tilt over 15°,
> sound swing over 2500, acceleration outside 7.5 to 12.5 m/s²). The dashboard shows it, but its own
> levels come from the table above.

## 5. The two small minds

There is one tiny neural network, running in two places.

| | On the node | On the gateway PC |
|---|---|---|
| Code | `tx/edge_model.h`, weights in `tx/edge_weights.h` | `dashboard/model.py`, weights in `dashboard/model.json` |
| Speaks | even with no PC listening | on the dashboard, with a bar for each class |
| Size | 9 inputs, 14 hidden units, 4 outputs | identical |

It does not look at a single reading. It looks at the **shape of the last 30 to 60 seconds**: how far
the node has tipped, how fast, whether that speed is changing, whether it moved in one jump or a
steady drift, how often it shook. From that shape it names one of four things:

| Name | Picture it as |
|---|---|
| Stable | nothing happening |
| Disturbance | someone picked it up, kicked it, or a truck passed |
| Slow creep | tipping gently and steadily in one direction |
| Rapid movement | tipping fast, often speeding up |

### What it learned from

There are no recordings of a real collapse to learn from here, so it was taught on **synthetic data**:
thousands of invented recordings, with sensor noise set to what was measured on the real
accelerometer, and packets deliberately dropped.

| Check | Result |
|---|---|
| Fresh synthetic recordings | 97.9 % correct |
| Noisier synthetic recordings, 30 % of packets lost | 93.6 % correct |
| Replay of this bench unit lying still | about 7 readings in 100 wrongly called *slow creep* |

The first two rows measure how well it learned the invented world. They say **nothing about a real
mine**. It is also tuned to demonstration speed: real subsidence unfolds over hours and days, so a
field version needs longer windows and field recordings. Treat its opinion as a hint and the alarm
rules as the decision.

To train it again:

```powershell
cd dashboard
.venv\Scripts\python.exe train_model.py
```

This writes both sets of weights. Upload `tx.ino` again afterwards, or the node will keep the old ones.

## 6. A tour of the dashboard

Open it and you get a control-room screen. Colour appears only when something needs attention.

| Area | What it tells you |
|---|---|
| **Top bar** | which COM port is in use, whether data is arriving, alarm sound, CSV export |
| **Nodes** (left) | every node heard from, its level, tilt change and signal strength |
| **Event log** (left) | what happened and when |
| **Panel block model** (centre) | the ground surface, the nodes on it and the workings beneath, in 3D |
| **Node detail** (right) | the reasons for its level, an attitude box, both predictions and every raw reading |
| **Chart recorder** (bottom) | tilt, vibration, sound, acceleration and signal over 1, 3 or 10 minutes |

In the 3D view, drag to rotate, Shift-drag to move and use the wheel to zoom. **Oblique**, **Plan** and
**Section** jump to fixed viewpoints, and **Workings** shows or hides the mined panel. The sag and the
leaning posts are drawn larger than life so they can be seen; they are not a surveyed depth.

Two buttons change what the system believes:

- **Acknowledge** silences the current alarm.
- **Re-zero** tells the dashboard to forget this node's starting position. Use it only after the ground
  has been checked or after you have moved the node yourself. The node keeps its own baseline; hold its
  **BOOT** button for 2 seconds to clear that one.

## 7. Building it

### Parts

| For each sensor node | For the gateway |
|---|---|
| ESP32 Dev Module | NodeMCU ESP8266 |
| SX1278 LoRa module, 433 MHz, with antenna | SX1278 LoRa module, 433 MHz, with antenna |
| ADXL345 accelerometer | USB cable to the PC |
| BMP180 pressure sensor (optional) | |
| DHT11 temperature and humidity sensor | |
| SW-420 vibration switch | |
| Analog sound sensor | |
| Analog soil moisture sensor | |

### Wiring: sensor node (ESP32)

| Module pin | ESP32 pin |
|---|---|
| LoRa NSS / RST / DIO0 | GPIO 5 / 14 / 26 |
| LoRa SCK / MISO / MOSI | GPIO 18 / 19 / 23 |
| ADXL345 and BMP180 SDA / SCL | GPIO 21 / 22 |
| DHT11 data | GPIO 4 |
| SW-420 output | GPIO 27 |
| Sound sensor analog out | GPIO 34 |
| Soil sensor analog out | GPIO 35 |

### Wiring: gateway (NodeMCU)

| LoRa pin | NodeMCU pin |
|---|---|
| NSS / RST / DIO0 | D1 / D0 / D2 |
| SCK / MISO / MOSI | D5 / D6 / D7 |

Power the SX1278 from 3.3 V, and never transmit without an antenna attached.

### Uploading the firmware

In the Arduino IDE install the **esp32** and **esp8266** board packages, then these libraries: *LoRa*
(by Sandeep Mistry), *Adafruit Unified Sensor*, *Adafruit ADXL345*, *Adafruit BMP085* and *DHT sensor
library*.

| Sketch | Board to select |
|---|---|
| `tx/tx.ino` | ESP32 Dev Module |
| `rx/rx.ino` | NodeMCU 1.0 (ESP-12E Module) |

Close the dashboard before uploading to the gateway, because only one program can hold a COM port.
The LoRa library raises two "deprecated" warnings from its own code; they are harmless.

### More than one node

Edit the top of `tx.ino` before uploading to each board:

```cpp
#define NODE_ID       2     // a different number for every node
#define NODE_COUNT    3     // the same total on every node
```

`NODE_COUNT` spaces out the transmissions (every 0.5 s for one node, 2 s for two, 3 s for three or
more) so they collide less. This simple relay is meant for a handful of nodes. A large field would need
scheduled time slots and proper routing.

### Placing a node

Fix it firmly to the ground or to a post set in the ground; a node resting loosely will report its own
wobble. Power it, leave it still while it records its baseline, then enter its position
in `dashboard/config.json` so it appears in the right place on the model.

## 8. Running it

Plug in the gateway, then double-click `dashboard\start.bat`, or:

```powershell
.\dashboard\start.bat
```

The browser opens at <http://localhost:8765>. Keep the black window open; it *is* the server. To stop,
press **Ctrl+C** in it or close it. While it is stopped nothing is recorded and no alerts are sent.

| Add to the command | What it does |
|---|---|
| `--port COM12` | use a different receiver port |
| `--demo` | play a simulated six-node trough, no hardware needed |
| `--lan` | let phones on the same Wi-Fi view it (no password; controls stay on this PC) |
| `--http 9000` | serve the page on another web port (then open that address yourself) |

On first run `start.bat` creates its own Python environment in `dashboard\.venv` and installs the one
dependency, `pyserial`. That step needs Python 3.9 or newer and, the first time, internet.

**The demonstration** shows what a developing trough looks like: it repeats every five minutes, the
nodes near the middle tip furthest, and some reach critical. A banner stays on screen throughout,
nothing is recorded, and no alert can be sent from it. Simulated nodes send no on-node prediction.

## 9. Settings

`dashboard/config.json` holds everything about your site. Restart the server after editing it.

| Key | Meaning |
|---|---|
| `receiver.port`, `receiver.baud` | the gateway's COM port and speed |
| `site.width_m`, `length_m`, `depth_m` | size of the block drawn in 3D and the depth of the seam |
| `site.panel`, `site.face_x` | outline of the mined panel and the position of the working face |
| `site.gateway` | where the receiver stands |
| `nodes` | label and position of each node, in metres |
| `limits` | the alarm thresholds from section 4 |

The file ships with **example geometry**. Until you enter your own, the picture shows a made-up panel.

The node has its own copy of two thresholds, `WATCH_DEG` and `CRITICAL_DEG` in `tx/edge_model.h`. If
you change the tilt limits here, change them there too and upload again.

## 10. Alerts, records and the cloud copy

**The record.** Every live packet is written to `dashboard/data/teramesh.db` (SQLite). **Export CSV**
on the dashboard gives it to you as a spreadsheet.

**Alerts.** Copy `dashboard/notify.example.json` to `dashboard/notify.json`, fill in your mail or
webhook details and set `enabled` to `true`. For Gmail use an app password. The password can also come
from the `TERAMESH_SMTP_PASSWORD` environment variable. Send yourself a test:

```powershell
cd dashboard
.venv\Scripts\python.exe outbound.py --test
```

Warnings and critical events from the live receiver are sent, and the same node at the same level is
not repeated within ten minutes. If the internet is down the dashboard keeps retrying.

**Cloud copy.** Put a URL in `cloud_sync.url` and the log is uploaded there in batches as JSON. It
remembers where it got to, so after an outage it carries on from the same place.

Keep `notify.json` private. It holds passwords.

## 11. When something looks wrong

| You see | Likely reason and remedy |
|---|---|
| "COM13 is busy" | the Arduino Serial Monitor or another dashboard has the port. Close it. |
| "COM13 not found" | cable unplugged, or Windows gave the board a new number. Pick it from the list. |
| "Port 8765 is in use" | the dashboard is already running. Open the page, or stop the old one. |
| Connected, but no nodes | check node power and antennas. Both sketches must use the same LoRa settings. |
| `LORA_INIT_FAILED` | the LoRa module is not answering. Check its wiring and 3.3 V supply. |
| "Recording baseline" that never ends | the node is being moved. Let it rest. |
| "On node: not reported" | that board still runs the older firmware. Upload `tx.ino`. |
| Vibration trips when nothing moves | turn the small screw on the SW-420, or raise `VIB_MIN_PULSES`. |
| "Sound channel unsteady at rest" | loose wiring or a badly set sound module. It is ignored for alarms. |
| Soil moisture reads 0 | sensor not connected to GPIO 35, or not powered. |
| Magnitude near 9.1 rather than 9.81 | the accelerometer is uncalibrated. Tilt *change* is little affected. |

## 12. Inside the folder

```
tx/                      sensor node firmware
  tx.ino                 sensing, radio, relay
  edge_model.h           prediction on the node
  edge_weights.h         trained numbers (generated, do not edit)
rx/
  rx.ino                 gateway: radio in, JSON out
dashboard/
  server.py              web server, live stream, record, export
  engine.py              reading packets, baseline, alarm rules
  sources.py             serial reader and demonstration feed
  model.py               the movement model on the PC
  train_model.py         makes synthetic data and trains
  export_model.py        turns the trained model into edge_weights.h
  outbound.py            email, webhook, cloud copy
  web/                   the page itself; no outside libraries, works offline
  tests/                 automated checks
  config.json            your site
  notify.example.json    template for alerts
  data/                  the record and saved baselines
firmware_original/       the two sketches as they were before the rewrite
```

## 13. Testing

```powershell
cd dashboard
.venv\Scripts\python.exe -m unittest discover -s tests
```

There are 26 checks covering packet reading, the alarm rules, alerts and syncing. Four of them compile
the node's C++ prediction code on the PC and confirm it gives the same answers as the Python version;
those four need `g++`.

## 14. Where things stand

As of December 2026.

**Working**

- Live readings from the receiver on the bench, shown on the dashboard
- Alarm rules, event log, record and CSV export
- Movement model on the PC
- Both sketches compile for their boards

**Built but not yet proven**

- The new firmware has not been run on the hardware
- Relaying between nodes has not been tried with real radios
- Email, webhook and cloud upload have been tested only against stand-ins, not real services

**Not built**

- SMS (needs a paid provider; a webhook can feed one)
- A map on real geography (needs surveyed coordinates)
- Displacement and crack sensors (the dashboard shows them once a node sends `displacement_mm` or `crack`)
- A model trained on field data

This is a prototype. It can show how an early-warning network behaves. It is **not yet a safety system**,
and nobody's safety should rest on it until it has been calibrated, field-tested and checked by a
qualified mining engineer.
