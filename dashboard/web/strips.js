/* Chart recorder: one lane per quantity, shared time axis, one scale per lane. */
"use strict";

class StripChart {
  constructor(canvas, readout) {
    this.canvas = canvas;
    this.readout = readout;
    this.samples = [];
    this.limits = {};
    this.span = 180;
    this.now = 0;
    this.cursor = null;
    this.lanes = [
      { key: "tilt", name: "Tilt change", unit: "°", digits: 2, min: 0, floor: 3.2,
        marks: () => [[this.limits.tilt_watch_deg, "#e0a100"], [this.limits.tilt_warning_deg, "#dd6318"], [this.limits.tilt_critical_deg, "#c42b2b"]] },
      { key: "vib", name: "Vibration", unit: "", digits: 0, min: 0, floor: 1, ticks: true },
      { key: "sound", name: "Sound", unit: " adc", digits: 0, min: 0, floor: 1200 },
      { key: "mag", name: "Acceleration |a|", unit: " m/s²", digits: 2, pad: 0.4 },
      { key: "rssi", name: "Signal RSSI", unit: " dBm", digits: 0, pad: 8 },
    ];
    canvas.addEventListener("pointermove", e => {
      this.cursor = e.clientX - canvas.getBoundingClientRect().left;
      this.draw();
    });
    canvas.addEventListener("pointerleave", () => { this.cursor = null; this.draw(); });
    new ResizeObserver(() => this.draw()).observe(canvas);
  }

  update(samples, limits, now) {
    this.samples = samples;
    this.limits = limits;
    this.now = now;
    this.draw();
  }

  draw() {
    if (!this.canvas.clientWidth) return;
    const { ctx, w, h } = fitCanvas(this.canvas);
    const left = 112, right = 62, bottom = 16;
    const plotW = w - left - right, laneH = (h - bottom) / this.lanes.length;
    const t0 = this.now - this.span;
    const X = t => left + ((t - t0) / this.span) * plotW;
    const visible = this.samples.filter(s => s.t >= t0);

    ctx.font = "11px Bahnschrift, sans-serif";
    ctx.textBaseline = "middle";
    const step = this.span <= 60 ? 10 : this.span <= 180 ? 30 : 120;
    for (let ago = 0; ago <= this.span; ago += step) {
      const x = Math.round(X(this.now - ago)) + 0.5;
      ctx.strokeStyle = "#d3d8d8";
      ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, h - bottom); ctx.stroke();
      ctx.fillStyle = "#566166";
      ctx.textAlign = ago === 0 ? "right" : "center";
      ctx.fillText(ago === 0 ? "now" : `−${ago >= 120 ? ago / 60 + " min" : ago + " s"}`, x, h - 7);
    }

    let at = null;
    if (this.cursor != null && this.cursor >= left && this.cursor <= left + plotW && visible.length) {
      const t = t0 + ((this.cursor - left) / plotW) * this.span;
      const near = visible.reduce((a, b) => (Math.abs(b.t - t) < Math.abs(a.t - t) ? b : a));
      if (Math.abs(near.t - t) < Math.max(2, this.span / 100)) at = near;
    }

    this.lanes.forEach((lane, i) => {
      const top = i * laneH, inner = laneH - 8;
      const points = visible.filter(s => s[lane.key] != null);
      const values = points.map(s => s[lane.key]);
      let lo, hi;
      if (lane.pad != null) {
        lo = values.length ? Math.min(...values) - lane.pad : 0;
        hi = values.length ? Math.max(...values) + lane.pad : 1;
      } else {
        lo = lane.min;
        hi = Math.max(lane.floor, ...values.map(v => v * 1.15));
      }
      const Y = v => top + 4 + inner - ((v - lo) / (hi - lo)) * inner;

      ctx.strokeStyle = "#b4bcbe";
      ctx.beginPath(); ctx.moveTo(0, Math.round(top + laneH) + 0.5); ctx.lineTo(w, Math.round(top + laneH) + 0.5); ctx.stroke();
      ctx.fillStyle = "#1b2225"; ctx.textAlign = "left";
      ctx.fillText(lane.name, 10, top + laneH / 2);

      for (const [value, color] of lane.marks ? lane.marks() : []) {
        if (value == null || value > hi) continue;
        ctx.strokeStyle = color; ctx.setLineDash([4, 4]);
        ctx.beginPath(); ctx.moveTo(left, Y(value)); ctx.lineTo(left + plotW, Y(value)); ctx.stroke();
        ctx.setLineDash([]);
      }

      if (lane.pad == null && !lane.ticks) {
        ctx.fillStyle = "#566166"; ctx.textAlign = "right";
        ctx.fillText(hi.toFixed(hi < 10 ? 1 : 0), left - 5, top + 9);
      }

      ctx.save();
      ctx.beginPath(); ctx.rect(left, top, plotW, laneH); ctx.clip();
      ctx.strokeStyle = "#14507a";
      ctx.lineWidth = lane.ticks ? 2 : 1.6;
      ctx.lineJoin = "round";
      ctx.beginPath();
      let prev = null;
      for (const s of points) {
        if (lane.ticks) {
          if (s[lane.key]) { ctx.moveTo(X(s.t), Y(0)); ctx.lineTo(X(s.t), Y(1)); }
        } else if (prev && s.t - prev.t < 3) {
          ctx.lineTo(X(s.t), Y(s[lane.key]));
        } else {
          ctx.moveTo(X(s.t), Y(s[lane.key]));
        }
        prev = s;
      }
      ctx.stroke();
      ctx.restore();
      ctx.lineWidth = 1;

      const shown = at ? at[lane.key] : points.length ? points[points.length - 1][lane.key] : null;
      ctx.fillStyle = "#1b2225"; ctx.textAlign = "right";
      ctx.font = "12px Consolas, monospace";
      const label = shown == null ? "—" : lane.ticks ? (shown ? "trip" : "quiet") : shown.toFixed(lane.digits);
      ctx.fillText(label, w - 8, top + laneH / 2);
      ctx.font = "11px Bahnschrift, sans-serif";
    });

    if (at) {
      const x = Math.round(X(at.t)) + 0.5;
      ctx.strokeStyle = "#1b2225";
      ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, h - bottom); ctx.stroke();
    }
    this.readout.textContent = at ? `at ${new Date(at.t * 1000).toLocaleTimeString("en-GB")}` : "";
  }
}
