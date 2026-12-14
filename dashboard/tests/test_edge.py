"""The ESP32 code (tx/edge_model.h) must reach the same answers as the PC code."""

import json
import math
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import model  # noqa: E402
from engine import Engine  # noqa: E402

CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
COMPILER = shutil.which("g++") or shutil.which("clang++")


def recording(tilt_at, seconds, seed):
    rng = random.Random(seed)
    rows = []
    for i in range(seconds * 2):
        a = math.radians(tilt_at(i / 2))
        ax, ay, az = (9.6 * math.sin(a) + rng.gauss(0, 0.008), -0.3 + rng.gauss(0, 0.008),
                      9.6 * math.cos(a) + rng.gauss(0, 0.008))
        rows.append((i * 500, round(ax, 4), round(ay, 4), round(az, 4), int(rng.random() < 0.1),
                     round(math.sqrt(ax * ax + ay * ay + az * az), 4)))
    return rows


@unittest.skipUnless(COMPILER, "no C++ compiler on PATH")
class EdgeMatchesGateway(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.exe = Path(cls.folder.name) / "edge_harness.exe"
        subprocess.run([COMPILER, "-std=c++11", "-O1", "-static", str(ROOT / "tests" / "edge_harness.cpp"),
                        "-o", str(cls.exe)], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def compare(self, tilt_at, expected, seconds=100):
        rows = recording(tilt_at, seconds, seed=3)
        out = subprocess.run([str(self.exe)], input="".join(" ".join(map(str, r)) + "\n" for r in rows),
                             capture_output=True, text=True, check=True).stdout.split("\n")
        engine = Engine(CONFIG, net=model.load(ROOT / "model.json"))
        for (ms, ax, ay, az, vib, mag), line in zip(rows, out):
            node, _ = engine.ingest({"node_id": 1, "timestamp_ms": ms, "ax": ax, "ay": ay, "az": az,
                                     "vibration": vib, "acceleration_magnitude": mag}, 1000 + ms / 1000)
            values = line.split()
            if node.tilt_change is not None:
                self.assertAlmostEqual(float(values[4]), node.tilt_change, delta=0.01, msg=f"t={ms}")
            if node.probs:
                self.assertEqual(values[0], "2", f"t={ms}")
                for node_p, pc_p in zip(map(float, values[5:]), node.probs):
                    self.assertAlmostEqual(node_p, pc_p, delta=0.02, msg=f"t={ms}")
        self.assertEqual(model.CLASSES[int(out[len(rows) - 1].split()[1])], expected)

    def test_still(self):
        self.compare(lambda s: 0.0, "stable")

    def test_moved_once(self):
        self.compare(lambda s: 8.0 if s > 75 else 0.0, "disturbance")

    def test_slow_creep(self):
        self.compare(lambda s: max(0.0, s - 15) * 0.6 / 60, "slow")

    def test_rapid(self):
        self.compare(lambda s: max(0.0, s - 15) * 3.5 / 60, "rapid")


if __name__ == "__main__":
    unittest.main()
