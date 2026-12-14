"""Movement-pattern classifier: a small neural network over the last minute of one node.

Trained by train_model.py on SYNTHETIC data only. Its output is advisory:
alarm levels come from the limits in config.json and the model never changes them.
"""

import json
import math
import statistics
from pathlib import Path

CLASSES = ("stable", "disturbance", "slow", "rapid")
CLASS_NAMES = ("Stable", "Disturbance", "Slow creep", "Rapid movement")
FEATURES = ("tilt_level", "slope", "slope_change", "jump", "jump_share",
            "directedness", "residual", "vibration", "accel_jitter")

WINDOW_S = 60
MIN_S = 30
BLOCK_S = 3.0


def _slope(points):
    """Least-squares (slope per minute, intercept, mean time) of (t, value) pairs."""
    n = len(points)
    mt = sum(t for t, _ in points) / n
    mv = sum(v for _, v in points) / n
    den = sum((t - mt) ** 2 for t, _ in points)
    k = sum((t - mt) * (v - mv) for t, v in points) / den if den > 0 else 0.0
    return k * 60, mv, mt


def features(window):
    """Turn [(t, tilt_change_deg, vibration, accel_magnitude), ...] into the model inputs.

    Returns None until the window spans MIN_S seconds.
    """
    if len(window) < 20 or window[-1][0] - window[0][0] < MIN_S:
        return None
    t0 = window[0][0]
    tilt = [(t - t0, v) for t, v, _, _ in window]

    blocks = {}
    for t, v in tilt:
        blocks.setdefault(int(t // BLOCK_S), []).append(v)
    medians = [statistics.median(blocks[k]) for k in sorted(blocks)]
    steps = [b - a for a, b in zip(medians, medians[1:])]
    jump = max((abs(s) for s in steps), default=0.0)
    travelled = sum(abs(s) for s in steps)

    slope, mean_v, mean_t = _slope(tilt)
    half = len(tilt) // 2
    slope_change = _slope(tilt[half:])[0] - _slope(tilt[:half])[0]
    residual = math.sqrt(sum((v - mean_v - slope / 60 * (t - mean_t)) ** 2 for t, v in tilt) / len(tilt))

    mags = [m for _, _, _, m in window if m is not None]
    # Median of short-block spreads, so one knock does not look like continuous shaking.
    spreads = [statistics.pstdev(mags[i:i + 6]) for i in range(0, len(mags) - 5, 6)]
    jitter = statistics.median(spreads) if spreads else 0.0
    peak = max(spreads, default=0.0)

    return [
        math.log1p(statistics.median(v for _, v in tilt[-6:])),
        math.asinh(slope * 2),
        math.asinh(slope_change),
        math.log1p(jump * 4),
        jump / (max(medians) - min(medians) + 0.15),
        (medians[-1] - medians[0]) / (travelled + 0.15),
        math.log1p(residual * 10),
        sum(1 for _, _, v, _ in window if v) / len(window),
        math.log1p((jitter + 0.3 * peak) * 20),
    ]


def forward(net, x):
    z = [(v - m) / s for v, m, s in zip(x, net["mean"], net["std"])]
    hidden = [math.tanh(sum(w * v for w, v in zip(row, z)) + b) for row, b in zip(net["w1"], net["b1"])]
    logits = [sum(w * v for w, v in zip(row, hidden)) + b for row, b in zip(net["w2"], net["b2"])]
    top = max(logits)
    exps = [math.exp(v - top) for v in logits]
    total = sum(exps)
    return [e / total for e in exps]


def load(path):
    """Return the trained network, or None if it is missing or does not match this code."""
    try:
        net = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if net.get("features") != list(FEATURES) or net.get("classes") != list(CLASSES):
        return None
    return net
