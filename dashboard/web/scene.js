/* Block model of the panel and the attitude box, drawn on 2D canvas with an
   orthographic projection. No external 3D library, so it works offline. */
"use strict";

const LEVEL_RGB = [[138, 148, 151], [224, 161, 0], [221, 99, 24], [196, 43, 43]];
const rgb = (c, a = 1) => `rgba(${c[0]},${c[1]},${c[2]},${a})`;
const mix = (a, b, t) => a.map((v, i) => Math.round(v + (b[i] - v) * t));

function fitCanvas(canvas) {
  const ratio = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (canvas.width !== Math.round(w * ratio) || canvas.height !== Math.round(h * ratio)) {
    canvas.width = Math.round(w * ratio);
    canvas.height = Math.round(h * ratio);
  }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, w, h);
  return { ctx, w, h };
}

class SiteModel {
  constructor(canvas, tip, onSelect) {
    this.canvas = canvas;
    this.tip = tip;
    this.onSelect = onSelect;
    this.site = null;
    this.nodes = [];
    this.selected = null;
    this.showSeam = true;
    this.drawn = {};
    this.hits = [];
    this.view("iso");
    this.bind();
    new ResizeObserver(() => this.request()).observe(canvas);
  }

  view(name) {
    const presets = { iso: [-0.52, 0.56], plan: [0, Math.PI / 2], section: [0, 0.08] };
    [this.yaw, this.elev] = presets[name];
    this.zoom = 1;
    this.panX = this.panY = 0;
    this.request();
  }

  update(site, nodes, selected) {
    this.site = site;
    this.nodes = nodes;
    this.selected = selected;
    this.request();
  }

  request() {
    if (!this.pending) {
      this.pending = true;
      requestAnimationFrame(() => { this.pending = false; this.draw(); });
    }
  }

  bind() {
    const c = this.canvas;
    let drag = null;
    c.addEventListener("pointerdown", e => {
      drag = { x: e.clientX, y: e.clientY, moved: 0 };
      c.setPointerCapture(e.pointerId);
      c.classList.add("dragging");
    });
    c.addEventListener("pointermove", e => {
      if (!drag) return this.hover(e);
      const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
      drag.moved += Math.abs(dx) + Math.abs(dy);
      if (e.shiftKey) { this.panX += dx; this.panY += dy; }
      else {
        this.yaw += dx * 0.008;
        this.elev = Math.max(0.05, Math.min(Math.PI / 2, this.elev + dy * 0.006));
      }
      drag.x = e.clientX; drag.y = e.clientY;
      this.tip.hidden = true;
      this.request();
    });
    c.addEventListener("pointerup", e => {
      if (drag && drag.moved < 5) {
        const hit = this.hit(e);
        if (hit) this.onSelect(hit.id);
      }
      drag = null;
      c.classList.remove("dragging");
    });
    c.addEventListener("pointercancel", () => { drag = null; c.classList.remove("dragging"); });
    c.addEventListener("pointerleave", () => { this.tip.hidden = true; });
    c.addEventListener("wheel", e => {
      e.preventDefault();
      this.zoom = Math.max(0.5, Math.min(4, this.zoom * Math.exp(-e.deltaY * 0.0012)));
      this.request();
    }, { passive: false });
  }

  hit(e) {
    const r = this.canvas.getBoundingClientRect();
    const x = e.clientX - r.left, y = e.clientY - r.top;
    return this.hits.find(h => Math.hypot(h.x - x, h.y - y) < 16);
  }

  hover(e) {
    const hit = this.hit(e);
    this.tip.hidden = !hit;
    this.canvas.style.cursor = hit ? "pointer" : "";
    if (!hit) return;
    const n = this.nodes.find(node => node.id === hit.id);
    if (!n) return;
    const r = this.canvas.getBoundingClientRect();
    this.tip.textContent = `${n.layout.label}  x ${n.layout.x.toFixed(0)} m  y ${n.layout.y.toFixed(0)} m\n` +
      `Δ tilt ${n.tilt_change == null ? "—" : n.tilt_change.toFixed(2) + "°"}   link ${n.link}`;
    this.tip.style.left = `${e.clientX - r.left + 14}px`;
    this.tip.style.top = `${e.clientY - r.top + 10}px`;
  }

  /* world (x east, y north, z up, metres) -> screen */
  project(x, y, z) {
    const s = this.site;
    const px = x - s.width_m / 2, py = y - s.length_m / 2;
    const cos = Math.cos(this.yaw), sin = Math.sin(this.yaw);
    const rx = px * cos - py * sin, ry = px * sin + py * cos;
    const ce = Math.cos(this.elev), se = Math.sin(this.elev);
    return {
      x: this.cx + rx * this.scale,
      y: this.cy - (z * ce + ry * se) * this.scale,
      d: ry * ce - z * se,
    };
  }

  poly(points, fill, stroke, width = 1) {
    const ctx = this.ctx;
    ctx.beginPath();
    points.forEach((p, i) => (i ? ctx.lineTo(p.x, p.y) : ctx.moveTo(p.x, p.y)));
    ctx.closePath();
    if (fill) { ctx.fillStyle = fill; ctx.fill(); }
    if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = width; ctx.stroke(); }
  }

  line(a, b, stroke, width = 1, dash = []) {
    const ctx = this.ctx;
    ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y);
    ctx.strokeStyle = stroke; ctx.lineWidth = width; ctx.setLineDash(dash); ctx.stroke(); ctx.setLineDash([]);
  }

  text(p, value, color = "#1b2225", align = "center", size = 11) {
    const ctx = this.ctx;
    ctx.font = `${size}px Bahnschrift, "Segoe UI", sans-serif`;
    ctx.textAlign = align; ctx.textBaseline = "middle";
    ctx.lineWidth = 3; ctx.strokeStyle = "rgba(233,235,232,.95)";
    ctx.strokeText(value, p.x, p.y);
    ctx.fillStyle = color; ctx.fillText(value, p.x, p.y);
  }

  /* Gentle relief so the surface reads as ground, minus the indicative sag. */
  ground(x, y) {
    let z = 1.6 * Math.sin(x / 34) * Math.cos(y / 27) + 0.8 * Math.sin((x + y) / 17);
    let sag = 0;
    for (const n of this.nodes) {
      const tilt = this.drawn[n.id] ?? 0;
      const d2 = (x - n.layout.x) ** 2 + (y - n.layout.y) ** 2;
      sag = Math.max(sag, Math.min(tilt, 9) * 1.5 * Math.exp(-d2 / (24 * 24)));
    }
    return z - sag;
  }

  risk(x, y) {
    let best = { a: 0, level: 0 };
    for (const n of this.nodes) {
      if (!n.level) continue;
      const d2 = (x - n.layout.x) ** 2 + (y - n.layout.y) ** 2;
      const a = Math.exp(-d2 / (26 * 26));
      if (a * n.level > best.a * best.level) best = { a, level: n.level };
    }
    return best;
  }

  draw() {
    if (!this.site || !this.canvas.clientWidth) return;
    const { ctx, w, h } = fitCanvas(this.canvas);
    this.ctx = ctx;
    const s = this.site;

    // ease displayed tilt toward the latest reading
    let moving = false;
    for (const n of this.nodes) {
      const target = n.tilt_change ?? 0, now = this.drawn[n.id] ?? 0;
      const next = now + (target - now) * 0.18;
      this.drawn[n.id] = Math.abs(target - next) < 0.01 ? target : next;
      if (this.drawn[n.id] !== target) moving = true;
    }

    const seamZ = -s.depth_m;
    const seam = this.showSeam && this.elev < 1.3; // from straight above the surface hides it
    const diag = Math.hypot(s.width_m, s.length_m);
    const tall = s.length_m * Math.sin(this.elev) + (seam ? s.depth_m + 25 : 35) * Math.cos(this.elev);
    this.scale = Math.min(w / (diag * 1.02), h / (tall * 1.2)) * this.zoom;
    this.cx = w / 2 + this.panX;
    this.cy = h / 2 + this.panY - (seam ? (s.depth_m / 2) * Math.cos(this.elev) * this.scale : 0) + 8;

    if (seam) this.drawWorkings(seamZ);
    this.drawBlock();
    this.drawNodes();
    this.drawNorth(w, h);
    if (moving) this.request();
  }

  drawWorkings(z) {
    const s = this.site, p = s.panel, P = (x, y, dz = 0) => this.project(x, y, z + dz);
    const ctx = this.ctx;
    this.poly([P(0, 0), P(s.width_m, 0), P(s.width_m, s.length_m), P(0, s.length_m)], "#dcdfdc", "#8d979a");

    // standing pillars: everything in the panel beyond the face, and the barrier around it
    for (let x = 8; x < s.width_m - 10; x += 16) {
      for (let y = 8; y < s.length_m - 8; y += 15) {
        const inPanel = x + 11 > p.x0 && x < p.x1 && y + 10 > p.y0 && y < p.y1;
        if (inPanel && x < s.face_x) continue;
        this.poly([P(x, y), P(x + 11, y), P(x + 11, y + 10), P(x, y + 10)], "#6f787b", "#4b5356");
      }
    }

    // extracted area (goaf), hatched
    const goaf = [P(p.x0, p.y0), P(s.face_x, p.y0), P(s.face_x, p.y1), P(p.x0, p.y1)];
    this.poly(goaf, "#c9b9a4");
    ctx.save();
    this.poly(goaf);
    ctx.clip();
    for (let t = p.x0 - (p.y1 - p.y0); t < s.face_x; t += 6) {
      this.line(P(t, p.y0), P(t + (p.y1 - p.y0), p.y1), "rgba(92,70,45,.45)");
    }
    ctx.restore();

    this.poly([P(p.x0, p.y0), P(p.x1, p.y0), P(p.x1, p.y1), P(p.x0, p.y1)], null, "#1b2225", 1.5);
    this.line(P(s.face_x, p.y0), P(s.face_x, p.y1), "#1b2225", 3);
    this.text(P(s.face_x, p.y0 - 9), "Working face →");
    this.text(P((p.x0 + s.face_x) / 2, (p.y0 + p.y1) / 2), "Goaf (extracted)", "#4a3822");

    for (const [x, y] of [[p.x0, p.y0], [p.x1, p.y0], [p.x1, p.y1], [p.x0, p.y1]]) {
      this.line(P(x, y), this.project(x, y, this.ground(x, y) - 14), "rgba(27,34,37,.45)", 1, [3, 4]);
    }
    this.text(P(0, 0, -7), `Seam level, ${s.depth_m} m below surface`, "#566166", "left");
  }

  drawBlock() {
    const s = this.site, W = s.width_m, L = s.length_m;
    const nx = 40, ny = 24, base = -14;
    const xs = Array.from({ length: nx + 1 }, (_, i) => (W * i) / nx);
    const ys = Array.from({ length: ny + 1 }, (_, j) => (L * j) / ny);
    const Z = xs.map(x => ys.map(y => this.ground(x, y)));

    // cut faces with strata bands, only those turned toward the viewer
    const strata = [["#b8a78a", 0, 0.28], ["#a3a7a0", 0.28, 0.66], ["#8b8f8b", 0.66, 1]];
    const sides = [
      { n: [0, -1], pts: xs.map((x, i) => [x, 0, Z[i][0]]) },
      { n: [0, 1], pts: xs.map((x, i) => [x, L, Z[i][ny]]) },
      { n: [-1, 0], pts: ys.map((y, j) => [0, y, Z[0][j]]) },
      { n: [1, 0], pts: ys.map((y, j) => [W, y, Z[nx][j]]) },
    ];
    for (const side of sides) {
      if (side.n[0] * Math.sin(this.yaw) + side.n[1] * Math.cos(this.yaw) >= 0) continue;
      for (const [color, a, b] of strata) {
        const at = (p, t) => this.project(p[0], p[1], p[2] + (base - p[2]) * t);
        this.poly([...side.pts.map(p => at(p, a)), ...side.pts.map(p => at(p, b)).reverse()], color, "rgba(27,34,37,.35)");
      }
    }

    const cells = [];
    for (let i = 0; i < nx; i++) {
      for (let j = 0; j < ny; j++) {
        const corners = [
          this.project(xs[i], ys[j], Z[i][j]), this.project(xs[i + 1], ys[j], Z[i + 1][j]),
          this.project(xs[i + 1], ys[j + 1], Z[i + 1][j + 1]), this.project(xs[i], ys[j + 1], Z[i][j + 1]),
        ];
        const slopeX = (Z[i + 1][j] - Z[i][j]) / (W / nx), slopeY = (Z[i][j + 1] - Z[i][j]) / (L / ny);
        const shade = Math.max(-1, Math.min(1, (slopeX - slopeY) * 2.2));
        let color = mix([214, 217, 208], shade > 0 ? [240, 241, 234] : [150, 156, 146], Math.abs(shade));
        const risk = this.risk((xs[i] + xs[i + 1]) / 2, (ys[j] + ys[j + 1]) / 2);
        if (risk.level) color = mix(color, LEVEL_RGB[risk.level], Math.min(0.82, risk.a * 0.95));
        cells.push({ corners, color, d: corners.reduce((sum, c) => sum + c.d, 0) });
      }
    }
    cells.sort((a, b) => b.d - a.d);
    for (const cell of cells) this.poly(cell.corners, rgb(cell.color), rgb(cell.color), 0.8);

    // survey grid every 20 m, draped on the surface
    const drape = (x, y) => this.project(x, y, this.ground(x, y) + 0.15);
    const ctx = this.ctx;
    ctx.strokeStyle = "rgba(27,34,37,.22)";
    ctx.lineWidth = 0.8;
    const trace = fn => {
      ctx.beginPath();
      for (let k = 0; k <= 48; k++) { const p = fn(k / 48); k ? ctx.lineTo(p.x, p.y) : ctx.moveTo(p.x, p.y); }
      ctx.stroke();
    };
    for (let x = 0; x <= W; x += 20) trace(t => drape(x, t * L));
    for (let y = 0; y <= L; y += 20) trace(t => drape(t * W, y));

    // panel outline projected to surface
    const p = s.panel;
    ctx.strokeStyle = "rgba(27,34,37,.75)";
    ctx.setLineDash([6, 4]);
    ctx.lineWidth = 1.3;
    trace(t => drape(p.x0 + (p.x1 - p.x0) * t, p.y0));
    trace(t => drape(p.x0 + (p.x1 - p.x0) * t, p.y1));
    trace(t => drape(p.x0, p.y0 + (p.y1 - p.y0) * t));
    trace(t => drape(p.x1, p.y0 + (p.y1 - p.y0) * t));
    ctx.setLineDash([]);

    this.text(this.project(W / 2, 0, base / 2), `${W} m`, "#1b2225");
    this.text(this.project(W, L / 2, base / 2), `${L} m`, "#1b2225");
  }

  drawNodes() {
    const s = this.site, ctx = this.ctx;
    const tip = (x, y, dz = 0) => this.project(x, y, this.ground(x, y) + dz);
    const gate = s.gateway;
    const byId = Object.fromEntries(this.nodes.map(n => [n.id, n]));

    // radio paths actually used
    for (const n of this.nodes) {
      const via = byId[n.latest.via];
      const to = via ? via.layout : gate;
      this.line(tip(n.layout.x, n.layout.y, 9), tip(to.x, to.y, 9),
        n.link === "live" ? "rgba(20,80,122,.55)" : "rgba(27,34,37,.3)", 1, n.link === "live" ? [] : [2, 5]);
    }

    const g0 = tip(gate.x, gate.y), g1 = tip(gate.x, gate.y, 9);
    this.line(g0, g1, "#1b2225", 2);
    this.poly([{ x: g1.x - 7, y: g1.y }, { x: g1.x, y: g1.y - 11 }, { x: g1.x + 7, y: g1.y }], "#14507a", "#fff");
    this.text({ x: g1.x, y: g1.y - 20 }, "Gateway");

    this.hits = [];
    const ordered = this.nodes.map(n => ({ n, d: tip(n.layout.x, n.layout.y).d })).sort((a, b) => b.d - a.d);
    for (const { n } of ordered) {
      const { x, y } = n.layout;
      const lean = Math.min(((this.drawn[n.id] ?? 0) * 7 * Math.PI) / 180, 1.0);
      const mag = Math.hypot(...(n.lean || [0, 0])) || 1;
      const ux = (n.lean?.[0] || 0) / mag, uy = (n.lean?.[1] || 0) / mag;
      const post = 14;
      const foot = tip(x, y);
      const head = this.project(x + ux * post * Math.sin(lean), y + uy * post * Math.sin(lean),
        this.ground(x, y) + post * Math.cos(lean));

      const ring = r => Array.from({ length: 28 }, (_, k) =>
        tip(x + r * Math.cos((k / 28) * 6.283), y + r * Math.sin((k / 28) * 6.283), 0.2));
      this.poly(ring(2.6), "rgba(27,34,37,.5)");
      if (n.id === this.selected) this.poly(ring(8), null, "#14507a", 2.2);
      if (lean > 0.03) this.line(foot, tip(x, y, post), "rgba(27,34,37,.45)", 1, [2, 3]);
      this.line(foot, head, "#1b2225", 2.4);

      const color = rgb(LEVEL_RGB[n.level]);
      ctx.beginPath();
      if (n.level === 2) { ctx.moveTo(head.x, head.y - 8); ctx.lineTo(head.x + 8, head.y + 6); ctx.lineTo(head.x - 8, head.y + 6); }
      else if (n.level === 3) { ctx.moveTo(head.x, head.y - 9); ctx.lineTo(head.x + 9, head.y); ctx.lineTo(head.x, head.y + 9); ctx.lineTo(head.x - 9, head.y); }
      else if (n.level === 1) ctx.arc(head.x, head.y, 6.5, 0, 6.283);
      else ctx.rect(head.x - 5.5, head.y - 5.5, 11, 11);
      ctx.closePath();
      ctx.fillStyle = n.link === "lost" ? "#f3f4f2" : color;
      ctx.fill();
      ctx.lineWidth = 1.6;
      ctx.strokeStyle = n.link === "lost" ? "#1b2225" : "#fff";
      ctx.stroke();

      const value = n.link === "lost" ? "no link" : n.tilt_change == null ? "zeroing" : `${n.tilt_change.toFixed(1)}°`;
      this.text({ x: head.x, y: head.y - 17 }, `${n.layout.label}  ${value}`, "#1b2225", "center", 12);
      this.hits.push({ id: n.id, x: head.x, y: head.y });
    }
  }

  drawNorth(w) {
    const ctx = this.ctx;
    const x = w - 30, y = 32;
    const dx = -Math.sin(this.yaw), dy = -Math.cos(this.yaw) * Math.max(Math.sin(this.elev), 0.15);
    const len = Math.hypot(dx, dy), ux = dx / len, uy = dy / len;
    this.line({ x: x - ux * 13, y: y - uy * 13 }, { x: x + ux * 13, y: y + uy * 13 }, "#1b2225", 1.4);
    ctx.beginPath();
    ctx.moveTo(x + ux * 15, y + uy * 15);
    ctx.lineTo(x + ux * 6 - uy * 4, y + uy * 6 + ux * 4);
    ctx.lineTo(x + ux * 6 + uy * 4, y + uy * 6 - ux * 4);
    ctx.fillStyle = "#1b2225";
    ctx.fill();
    this.text({ x: x + ux * 23, y: y + uy * 23 }, "N");
  }
}

/* Sensor enclosure turned so that the measured "up" points up.
   Heading about the vertical cannot be known from an accelerometer. */
function drawAttitude(canvas, vector, baseline) {
  const { ctx, w, h } = fitCanvas(canvas);
  const scale = Math.min(w, h) / 3.5;
  const yaw = -0.65, elev = 0.45;
  const view = ([x, y, z]) => {
    const rx = x * Math.cos(yaw) - y * Math.sin(yaw), ry = x * Math.sin(yaw) + y * Math.cos(yaw);
    return { x: w / 2 + rx * scale, y: h / 2 + 6 - (z * Math.cos(elev) + ry * Math.sin(elev)) * scale,
             d: ry * Math.cos(elev) - z * Math.sin(elev) };
  };
  const rotator = v => {
    const n = Math.hypot(...v);
    if (!n) return p => p;
    const [a, b, c] = v.map(k => k / n);
    if (c < -0.999) return ([x, y, z]) => [x, -y, -z];
    const k = 1 / (1 + c); // rotation taking (a,b,c) onto (0,0,1)
    return ([x, y, z]) => [
      (1 - a * a * k) * x - a * b * k * y - a * z,
      -a * b * k * x + (1 - b * b * k) * y - b * z,
      a * x + b * y + c * z,
    ];
  };
  const path = pts => {
    ctx.beginPath();
    pts.forEach((p, i) => (i ? ctx.lineTo(p.x, p.y) : ctx.moveTo(p.x, p.y)));
    ctx.closePath();
  };

  ctx.strokeStyle = "#c3c9ca";
  ctx.lineWidth = 1;
  for (let g = -1.2; g <= 1.21; g += 0.4) {
    for (const [a, b] of [[[g, -1.2, -0.75], [g, 1.2, -0.75]], [[-1.2, g, -0.75], [1.2, g, -0.75]]]) {
      const p = view(a), q = view(b);
      ctx.beginPath(); ctx.moveTo(p.x, p.y); ctx.lineTo(q.x, q.y); ctx.stroke();
    }
  }
  if (!vector) return;

  const V = [[-1, -0.7, -0.28], [1, -0.7, -0.28], [1, 0.7, -0.28], [-1, 0.7, -0.28],
             [-1, -0.7, 0.28], [1, -0.7, 0.28], [1, 0.7, 0.28], [-1, 0.7, 0.28]];
  const F = [[0, 3, 2, 1, "#59666b"], [4, 5, 6, 7, "#aeb9bc"], [0, 1, 5, 4, "#77858a"],
             [1, 2, 6, 5, "#8d9a9f"], [2, 3, 7, 6, "#77858a"], [3, 0, 4, 7, "#8d9a9f"]];
  const rot = rotator(vector);
  const pts = V.map(p => view(rot(p)));
  F.map(f => ({ ids: f.slice(0, 4), color: f[4], d: f.slice(0, 4).reduce((s, i) => s + pts[i].d, 0) }))
    .sort((a, b) => b.d - a.d)
    .forEach(f => {
      path(f.ids.map(i => pts[i]));
      ctx.fillStyle = f.color; ctx.fill();
      ctx.strokeStyle = "#2c3539"; ctx.stroke();
    });

  if (baseline) {
    const ghost = V.map(p => view(rotator(baseline)(p)));
    ctx.setLineDash([3, 3]);
    ctx.strokeStyle = "#14507a";
    for (const face of [F[1], F[0]]) { path(face.slice(0, 4).map(i => ghost[i])); ctx.stroke(); }
    ctx.setLineDash([]);
  }

  ctx.font = "11px Bahnschrift, sans-serif";
  ctx.textAlign = "center";
  for (const [axis, name] of [[[1.45, 0, 0], "X"], [[0, 1.15, 0], "Y"], [[0, 0, 1.05], "Z"]]) {
    const o = view(rot([0, 0, 0.28])), e = view(rot(axis));
    ctx.beginPath(); ctx.moveTo(o.x, o.y); ctx.lineTo(e.x, e.y);
    ctx.strokeStyle = "#1b2225"; ctx.stroke();
    ctx.fillStyle = "#1b2225"; ctx.fillText(name, e.x, e.y - 3);
  }
}
