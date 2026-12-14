"""Generate synthetic node recordings, train the classifier in model.py, save model.json.

    python train_model.py

Pure Python, fixed random seed, about a minute. The synthetic sensor noise
matches what was measured on the real ADXL345 node (0.02-0.04 m/s2 per axis).
"""

import json
import math
import random
import time
from collections import deque
from pathlib import Path

import export_model
from engine import angle_deg, median_vector, unit
from model import CLASSES, CLASS_NAMES, FEATURES, features, forward

OUT = Path(__file__).resolve().parent / "model.json"
DT = 0.5


def profile(kind, rng, n):
    """Per-packet (tilt angle in degrees, shaking level, vibration probability)."""
    dur = n * DT
    t = [i * DT for i in range(n)]
    vib_quiet = rng.uniform(0, 0.05) if rng.random() < 0.65 else rng.uniform(0.05, 0.5)
    shake, vib = [0.0] * n, [vib_quiet] * n

    if kind == "stable":
        start = rng.uniform(0, 0.5) if rng.random() < 0.7 else rng.uniform(0.5, 12)
        drift = rng.uniform(-0.07, 0.07) / 60
        theta = [start + drift * s for s in t]
    elif kind == "disturbance":
        start = rng.uniform(0, 1)
        theta = [start] * n
        mode = rng.choice(("step", "bump", "handling", "shaking"))
        at = rng.randrange(n // 10, n - n // 10)
        if mode == "shaking":
            length = rng.randrange(10, n)
            level = rng.uniform(0.15, 1.5)
            rate = rng.uniform(0.2, 1.0)
            for i in range(max(0, at - length // 2), min(n, at + length // 2)):
                shake[i], vib[i] = level, rate
        else:
            size = rng.uniform(1.0, 25)
            length = rng.randrange(4, max(6, n // 3))
            walk = start
            for i in range(at, n):
                if mode == "step":
                    theta[i] = start + size
                    moving = i < at + 4
                else:
                    moving = i < at + length
                    if mode == "handling" and moving:
                        walk = abs(walk + rng.gauss(0, size / 4))
                        theta[i] = walk
                    elif mode == "handling":
                        theta[i] = walk if size > 12 else start
                    elif moving:
                        theta[i] = start + size
                if moving:
                    shake[i], vib[i] = rng.uniform(0.1, 1.2), rng.uniform(0.3, 1.0)
    elif kind == "slow":
        start = rng.uniform(0, 5)
        rate = rng.uniform(0.25, 1.0) / 60
        theta = [start + rate * s for s in t]
        vib = [max(vib_quiet, rng.uniform(0, 0.3))] * n
    else:  # rapid: fast, often speeding up
        start = rng.uniform(0, 8)
        first = rng.uniform(1.0, 6.0) / 60
        last = first * rng.uniform(1.0, 2.5)
        theta = [start + first * s + (last - first) * s * s / (2 * dur) for s in t]
        vib = [max(vib_quiet, rng.uniform(0, 0.8))] * n
        shake = [rng.uniform(0, 0.04)] * n
    return theta, shake, vib


def simulate(kind, rng, noise_scale=1.0, loss=None):
    """One window, produced the way the engine produces it from raw accelerometer packets."""
    n = rng.randrange(62, 122)  # 31 to 60 s of packets
    theta, shake, vib_p = profile(kind, rng, n)
    if loss is None:
        loss = rng.uniform(0, 0.2)

    g = rng.uniform(9.0, 9.9)
    lean, heading = math.radians(rng.uniform(0, 20)), rng.uniform(0, 2 * math.pi)
    base = (math.sin(lean) * math.cos(heading), math.sin(lean) * math.sin(heading), math.cos(lean))
    # a direction at right angles to the mounting position, towards which the node tips
    a = rng.uniform(0, 2 * math.pi)
    raw = (math.cos(a), math.sin(a), 0.0)
    dot = sum(p * q for p, q in zip(raw, base))
    side = unit(tuple(p - dot * q for p, q in zip(raw, base)))

    reference = unit(tuple(c + rng.gauss(0, 0.001) for c in base))
    # wide log-uniform range so the model cannot depend on one particular sensor
    sigma = math.exp(rng.uniform(math.log(0.003), math.log(0.12))) * noise_scale
    recent, window = deque(maxlen=6), []
    for i in range(n):
        ang = math.radians(theta[i])
        jitter = sigma + shake[i]
        v = tuple(g * (math.cos(ang) * base[k] + math.sin(ang) * side[k]) + rng.gauss(0, jitter) for k in range(3))
        recent.append(v)
        if rng.random() < loss:
            continue
        current = unit(median_vector(recent))
        window.append((i * DT, angle_deg(current, reference), int(rng.random() < vib_p[i]),
                       math.sqrt(sum(c * c for c in v))))
    return window


def dataset(per_class, seed, **kwargs):
    rng = random.Random(seed)
    data = []
    for label, kind in enumerate(CLASSES):
        made = 0
        while made < per_class:
            x = features(simulate(kind, rng, **kwargs))
            if x:
                data.append((x, label))
                made += 1
    rng.shuffle(data)
    return data


def train(data, hidden=14, epochs=45, rate=0.03, seed=1):
    rng = random.Random(seed)
    n_in, n_out = len(FEATURES), len(CLASSES)
    mean = [sum(x[i] for x, _ in data) / len(data) for i in range(n_in)]
    std = [math.sqrt(sum((x[i] - mean[i]) ** 2 for x, _ in data) / len(data)) or 1.0 for i in range(n_in)]
    scaled = [([(v - m) / s for v, m, s in zip(x, mean, std)], y) for x, y in data]
    w1 = [[rng.gauss(0, 0.4) for _ in range(n_in)] for _ in range(hidden)]
    b1 = [0.0] * hidden
    w2 = [[rng.gauss(0, 0.3) for _ in range(hidden)] for _ in range(n_out)]
    b2 = [0.0] * n_out

    for epoch in range(epochs):
        rng.shuffle(scaled)
        step = rate / (1 + epoch / 15)
        for x, y in scaled:
            h = [math.tanh(sum(w * v for w, v in zip(row, x)) + b) for row, b in zip(w1, b1)]
            z = [sum(w * v for w, v in zip(row, h)) + b for row, b in zip(w2, b2)]
            top = max(z)
            e = [math.exp(v - top) for v in z]
            total = sum(e)
            err = [v / total - (k == y) for k, v in enumerate(e)]
            back = [sum(err[k] * w2[k][j] for k in range(n_out)) * (1 - h[j] * h[j]) for j in range(hidden)]
            for k in range(n_out):
                row, d = w2[k], step * err[k]
                for j in range(hidden):
                    row[j] -= d * h[j]
                b2[k] -= d
            for j in range(hidden):
                row, d = w1[j], step * back[j]
                for i in range(n_in):
                    row[i] -= d * x[i] + step * 1e-4 * row[i]
                b1[j] -= d

    return {"features": list(FEATURES), "classes": list(CLASSES), "mean": mean, "std": std,
            "w1": w1, "b1": b1, "w2": w2, "b2": b2}


def evaluate(net, data, title):
    table = [[0] * len(CLASSES) for _ in CLASSES]
    for x, y in data:
        p = forward(net, x)
        table[y][p.index(max(p))] += 1
    accuracy = sum(table[i][i] for i in range(len(CLASSES))) / len(data)
    print(f"\n{title}: {accuracy:.1%} of {len(data)}")
    print(f"{'true / predicted':>18}" + "".join(f"{n[:11]:>13}" for n in CLASS_NAMES))
    for name, row in zip(CLASS_NAMES, table):
        print(f"{name:>18}" + "".join(f"{v:>13}" for v in row))
    return accuracy


def main():
    started = time.time()
    data = dataset(1600, seed=11)
    net = train(data)
    held_out = evaluate(net, dataset(400, seed=99), "Held-out synthetic windows")
    harder = evaluate(net, dataset(400, seed=123, noise_scale=1.8, loss=0.3),
                      "Harder: 1.8x the training noise, 30% packet loss")
    net["info"] = {"data": "synthetic", "trained": time.strftime("%Y-%m-%d"), "windows": len(data),
                   "accuracy_held_out": round(held_out, 4), "accuracy_harder": round(harder, 4)}
    OUT.write_text(json.dumps(net), encoding="utf-8")
    export_model.write(net)  # same network for the ESP32
    print(f"\nSaved {OUT.name} in {time.time() - started:.0f} s")


if __name__ == "__main__":
    main()
