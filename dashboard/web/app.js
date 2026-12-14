"use strict";

const $ = id => document.getElementById(id);
const LEVEL_NAMES = ["Normal", "Watch", "Warning", "Critical"];

let config = null;
let modelInfo = null;
let state = null;
let history = {};
let selected = null;
let clockOffset = 0;
let soundOn = false;
let audio = null;
let serverUp = false;
let notified = 0;

const model = new SiteModel($("scene"), $("tip"), select);
const strips = new StripChart($("strips"), $("stripReadout"));

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (className) node.className = className;
  return node;
}

const fmt = (value, digits = 1, unit = "") => (value == null ? "—" : `${value.toFixed(digits)}${unit}`);

async function post(path, body) {
  try {
    const res = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-TeraMesh": "1" },
      body: JSON.stringify(body || {}),
    });
    if (!res.ok) window.alert((await res.json()).error || "That action failed.");
  } catch {
    window.alert("The dashboard server is not running.");
  }
}

async function loadPorts() {
  const select = $("port");
  const keep = select.value;
  let ports = [];
  try { ports = await (await fetch("api/ports")).json(); } catch { /* server down */ }
  select.replaceChildren();
  for (const p of ports) {
    const option = el("option", p.description.includes(p.device) ? p.description : `${p.device} — ${p.description}`);
    option.value = p.device;
    select.append(option);
  }
  const demo = el("option", "Demonstration (simulated data)");
  demo.value = "demo";
  select.append(demo);
  const wanted = state?.kind === "demo" ? "demo" : state?.status.port || keep;
  if ([...select.options].some(o => o.value === wanted)) select.value = wanted;
}

function select(id) {
  selected = id;
  render();
}

function connect() {
  const source = new EventSource("events");
  source.addEventListener("init", e => {
    const data = JSON.parse(e.data);
    serverUp = true;
    config = data.config;
    modelInfo = data.model;
    history = data.history;
    state = data.state;
    clockOffset = state.now - Date.now() / 1000;
    selected = null;
    notified = Math.max(0, ...state.events.map(ev => ev.id));
    model.drawn = {};
    $("siteName").textContent = config.site.name;
    loadPorts();
    render();
  });
  source.addEventListener("sample", e => {
    const data = JSON.parse(e.data);
    const list = (history[data.node] ||= []);
    list.push(data.sample);
    if (list.length > 1200) list.shift();
    apply(data.state);
  });
  source.addEventListener("state", e => apply(JSON.parse(e.data)));
  source.onerror = () => { serverUp = false; renderLink(); };
}

function apply(next) {
  serverUp = true;
  state = next;
  clockOffset = state.now - Date.now() / 1000;
  render();
}

function renderLink() {
  const dot = $("linkDot"), text = $("linkText");
  if (!serverUp) {
    dot.className = "error";
    text.textContent = "Dashboard server not reachable. Values are frozen.";
    return;
  }
  dot.className = state.status.state;
  const age = state.nodes.length ? Math.min(...state.nodes.map(n => n.age)) : null;
  let message = state.status.text;
  if (state.status.state === "open" && state.kind === "serial") {
    if (!state.nodes.length) message += state.lines ? " · no telemetry lines yet" : " · waiting for data";
    else message += ` · last packet ${age.toFixed(1)} s ago`;
  }
  text.textContent = message;
}

function renderNodes() {
  const rows = state.nodes.map(n => {
    const tr = el("tr", null, n.id === selected ? "sel" : "");
    const status = el("td");
    const off = n.link !== "live";
    status.append(el("span", off ? (n.link === "lost" ? "Lost" : "Late") : LEVEL_NAMES[n.level], `tag l${n.level}${off ? " off" : ""}`));
    tr.append(el("td", n.layout.label), status,
      el("td", fmt(n.tilt_change, 2, "°"), "num"), el("td", fmt(n.latest.rssi, 0), "num"));
    tr.tabIndex = 0;
    tr.onclick = () => select(n.id);
    tr.onkeydown = e => { if (e.key === "Enter") select(n.id); };
    return tr;
  });
  $("nodeRows").replaceChildren(...rows);
  $("noNodes").hidden = state.nodes.length > 0;
  $("nodeCount").textContent = state.nodes.length ? `${state.nodes.filter(n => n.link === "live").length} of ${state.nodes.length} live` : "";
}

function renderEvents() {
  const items = [...state.events].reverse().map(ev => {
    const li = el("li", null, `l${ev.level}${ev.level >= 2 && !ev.ack ? " open" : ""}`);
    const node = state.nodes.find(n => n.id === ev.node);
    li.append(el("span", new Date(ev.t * 1000).toLocaleTimeString("en-GB")),
      document.createTextNode(`${node ? node.layout.label : "Gateway"}: ${ev.text}`));
    return li;
  });
  $("events").replaceChildren(...items);
}

function renderAlarm() {
  const open = state.events.filter(ev => ev.level >= 2 && !ev.ack);
  $("alarm").hidden = !open.length;
  if (!open.length) return;
  const worst = open.reduce((a, b) => (b.level >= a.level ? b : a));
  const node = state.nodes.find(n => n.id === worst.node);
  $("alarm").className = `l${worst.level}`;
  $("alarmLevel").textContent = LEVEL_NAMES[worst.level].toUpperCase();
  $("alarmText").textContent = `${node ? node.layout.label : "Gateway"} — ${worst.text}` +
    (open.length > 1 ? `  (+${open.length - 1} more unacknowledged)` : "");

  const newest = Math.max(...open.map(ev => ev.id));
  if (newest > notified) {
    notified = newest;
    if ("Notification" in window && Notification.permission === "granted") {
      new Notification(`TeraMesh ${LEVEL_NAMES[worst.level]}`, { body: $("alarmText").textContent });
    }
  }
}

const row = (label, value, className) => {
  const tr = el("tr");
  tr.append(el("td", label), el("td", value, `num ${className || ""}`));
  return tr;
};
const group = label => {
  const tr = el("tr", null, "group");
  const td = el("td", label);
  td.colSpan = 2;
  tr.append(td);
  return tr;
};

function edgeText(p) {
  if (p.edge_state == null) return "On node: not reported";
  if (p.edge_state === 0) return "On node: recording its baseline";
  if (p.edge_state === 1) return "On node: collecting data";
  const eta = p.edge_eta_min == null ? "" : ` · critical tilt in ~${Math.max(1, p.edge_eta_min)} min`;
  return `On node: ${modelInfo.names[p.edge_class] ?? "unknown"} (${p.edge_confidence} %)${eta}`;
}

function renderModel(n) {
  const box = $("dModel");
  box.hidden = !modelInfo;
  if (!modelInfo) return;
  $("edgeVerdict").textContent = edgeText(n.latest);
  const view = n.model;
  const verdict = $("modelVerdict"), bars = $("modelBars");
  if (!view?.probs) {
    bars.replaceChildren();
    verdict.textContent = !view ? "No current data."
      : n.calibrating ? "Waiting for the baseline."
      : `Collecting data, about ${view.wait} s more.`;
    return;
  }
  const best = view.probs.indexOf(Math.max(...view.probs));
  verdict.textContent = `On gateway PC: ${modelInfo.names[best]}`;
  bars.replaceChildren(...view.probs.map((p, i) => {
    const tr = el("tr", null, i === best ? "best" : "");
    const cell = el("td");
    const bar = el("i");
    bar.style.width = `${Math.round(p * 100)}%`;
    cell.append(bar);
    tr.append(el("td", modelInfo.names[i]), cell, el("td", `${Math.round(p * 100)} %`, "num"));
    return tr;
  }));
}

function renderDetail() {
  const n = state.nodes.find(node => node.id === selected);
  $("dBody").hidden = !n;
  $("rezero").hidden = !n;
  if (!n) { $("dName").textContent = "No node selected"; return; }
  const p = n.latest;
  $("dName").textContent = `Node ${n.layout.label}`;
  $("dStatus").className = `l${n.level}`;
  $("dStatus").querySelector("b").textContent = LEVEL_NAMES[n.level];
  $("dStatus").querySelector("span").textContent =
    n.calibrating ? `Recording baseline ${n.calibrating[0]}/${n.calibrating[1]}. Keep the node still.`
      : p.classification ? `Node firmware says “${p.classification}”` : "";
  const reasons = n.reasons.length ? n.reasons : ["All channels within limits."];
  $("dReasons").replaceChildren(...reasons.map(r => el("li", r)));

  $("dTilt").textContent = fmt(n.tilt_change, 2, "°");
  $("dRate").textContent = fmt(n.rate, 2, "°/min");
  $("dEta").textContent = n.eta_min == null ? "—" : n.eta_min > 120 ? "> 2 h" : `~${Math.max(1, Math.round(n.eta_min))} min`;
  $("dAbs").textContent = fmt(p.tilt_angle, 1, "°");
  renderModel(n);

  const flag = on => (on ? "flag" : "");
  const gps = p.satellites > 0 && (p.latitude || p.longitude);
  const rows = [
    group("Motion"),
    row("Acceleration X / Y / Z", p.ax == null ? "—" : `${p.ax.toFixed(2)} / ${p.ay.toFixed(2)} / ${p.az.toFixed(2)}`),
    row("Magnitude (1 g = 9.81)", fmt(p.acceleration_magnitude, 3, " m/s²"), flag(p.acceleration_anomaly)),
    row("Vibration switch", p.vibration ? "tripped" : "quiet", flag(p.vibration)),
    row("Vibration, last 30 s", fmt(n.vib_fraction * 100, 0, " %")),
    row("Sound level (ADC)", fmt(p.sound, 0), flag(p.sound_anomaly)),
    ...(n.baseline && n.baseline.sound_mad > 250
      ? [row("Sound channel", "unsteady at rest — not used for alarms", "absent")] : []),
    group("Ground"),
    p.displacement_mm == null ? row("Displacement / stretch", "no sensor fitted", "absent") : row("Displacement / stretch", fmt(p.displacement_mm, 1, " mm")),
    p.crack == null ? row("Crack detector", "no sensor fitted", "absent") : row("Crack detector", p.crack ? "OPEN" : "closed", flag(p.crack)),
    p.soil ? row("Soil moisture (raw ADC)", fmt(p.soil, 0)) : row("Soil moisture", "reads 0 — check wiring", "absent"),
    group("Weather"),
    row("Temperature", fmt(p.temperature, 1, " °C"), flag(p.temperature_anomaly)),
    row("Humidity", fmt(p.humidity, 1, " %RH")),
    row("Pressure", p.pressure == null ? "—" : `${(p.pressure / 100).toFixed(2)} hPa`),
    row("Barometric altitude", fmt(p.altitude, 2, " m")),
    group("Position and radio"),
    gps ? row("GPS", `${p.latitude.toFixed(6)}, ${p.longitude.toFixed(6)}`) : row("GPS", "no fix", "absent"),
    row("Site position", n.layout.surveyed ? `x ${n.layout.x} m, y ${n.layout.y} m` : "not in config.json", n.layout.surveyed ? "" : "absent"),
    row("RSSI / SNR", `${fmt(p.rssi, 0, " dBm")} / ${fmt(p.snr, 2, " dB")}`),
    row("Packets received", `${n.received}  (${n.delivery == null ? "—" : Math.round(n.delivery * 100) + " %"})`),
    row("Restarts seen", String(n.reboots)),
    row("Path", p.via ? `relayed by node ${p.via}${p.hops > 1 ? ` (${p.hops} hops)` : ""}` : "direct to gateway"),
  ];
  $("readings").replaceChildren(...rows);

  const vector = p.ax == null ? null : [p.ax, p.ay, p.az];
  drawAttitude($("attitude"), vector, n.baseline?.vector);
}

function render() {
  if (!state || !config) return;
  if (selected == null && state.nodes.length) selected = state.nodes[0].id;
  $("demoBanner").hidden = state.kind !== "demo";
  renderLink();
  renderNodes();
  renderEvents();
  renderAlarm();
  renderDetail();
  model.update(config.site, state.nodes, selected);
  strips.update(history[selected] || [], config.limits, Date.now() / 1000 + clockOffset);
}

function beep() {
  if (!soundOn || !state || !serverUp) return;
  if (!state.events.some(ev => ev.level >= 2 && !ev.ack)) return;
  const osc = audio.createOscillator(), gain = audio.createGain();
  osc.frequency.value = 880;
  gain.gain.value = 0.12;
  osc.connect(gain).connect(audio.destination);
  osc.start();
  osc.stop(audio.currentTime + 0.25);
}

$("connect").onclick = () => {
  const value = $("port").value;
  post("api/source", value === "demo" ? { kind: "demo" } : { kind: "serial", port: value });
};
$("refreshPorts").onclick = loadPorts;
$("ackAll").onclick = () => post("api/ack", {});
$("rezero").onclick = () => {
  if (window.confirm("Re-zero this node on the dashboard? Movement measured so far will no longer count. Do this only after the ground has been inspected, or after you moved the node. The node's own baseline is separate: hold its BOOT button for 2 s.")) {
    post("api/rezero", { node: selected });
  }
};
$("sound").onclick = () => {
  soundOn = !soundOn;
  audio ||= new AudioContext();
  audio.resume();
  $("sound").textContent = `Alarm sound: ${soundOn ? "on" : "off"}`;
  $("sound").setAttribute("aria-pressed", String(soundOn));
  if (soundOn && "Notification" in window && Notification.permission === "default") Notification.requestPermission();
};
document.querySelectorAll("[data-view]").forEach(b => (b.onclick = () => model.view(b.dataset.view)));
$("seamToggle").onclick = () => {
  model.showSeam = !model.showSeam;
  $("seamToggle").setAttribute("aria-pressed", String(model.showSeam));
  model.request();
};
const spanButtons = document.querySelectorAll("[data-span]");
spanButtons.forEach(b => {
  b.classList.toggle("on", Number(b.dataset.span) === strips.span);
  b.onclick = () => {
    strips.span = Number(b.dataset.span);
    spanButtons.forEach(x => x.classList.toggle("on", x === b));
    strips.draw();
  };
});

setInterval(() => { $("clock").textContent = new Date().toLocaleString("en-GB", { hour12: false }); }, 1000);
setInterval(beep, 1500);
connect();
