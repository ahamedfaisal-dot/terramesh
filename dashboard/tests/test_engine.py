import json
import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import model  # noqa: E402
from engine import Engine, CRITICAL, NORMAL, WARNING, WATCH, parse_line  # noqa: E402

CONFIG = json.loads((Path(__file__).resolve().parents[1] / "config.json").read_text(encoding="utf-8"))

# Line received from the real transmitter.
SAMPLE = ('{"node_id":1,"timestamp_ms":46300,"temperature":30.70,"humidity":72.50,"pressure":101295.00,'
          '"altitude":2.75,"ax":-0.745,"ay":-0.353,"az":9.061,"tilt_angle":5.20,"acceleration_magnitude":9.099,'
          '"vibration":1,"sound":835,"soil":0.00,"latitude":0.000000,"longitude":0.000000,"satellites":0,'
          '"classification":"abnormal","tilt_anomaly":0,"vibration_anomaly":1,"sound_anomaly":0,'
          '"temperature_anomaly":0,"acceleration_anomaly":0,"rssi":-35,"snr":7.75}')


def feed(engine, count, start=0, tilt_deg=0.0, vibration=0):
    """Send packets whose gravity vector is rotated tilt_deg from the sample's."""
    base = parse_line(SAMPLE)
    for i in range(start, start + count):
        a = math.radians(tilt_deg)
        x, z = base["ax"], base["az"]
        packet = dict(base, timestamp_ms=i * 500, vibration=vibration,
                      ax=x * math.cos(a) - z * math.sin(a), az=x * math.sin(a) + z * math.cos(a))
        engine.ingest(packet, 1000 + i * 0.5)
    return engine.nodes[1]


class ParseTests(unittest.TestCase):
    def test_real_line(self):
        packet = parse_line(SAMPLE)
        self.assertEqual(packet["node_id"], 1)
        self.assertEqual(packet["snr"], 7.75)
        self.assertEqual(packet["vibration_anomaly"], 1)
        self.assertEqual(packet["classification"], "abnormal")

    def test_noise_and_prefix(self):
        self.assertIsNone(parse_line("LORA_RECEIVER_READY"))
        self.assertIsNone(parse_line('{"node_id":1,"ax":'))
        self.assertEqual(parse_line("rx> " + SAMPLE)["sound"], 835)

    def test_arduino_nan_is_dropped_not_fatal(self):
        packet = parse_line('{"node_id":1,"temperature":nan,"humidity":-inf,"sound":5}')
        self.assertNotIn("temperature", packet)
        self.assertNotIn("humidity", packet)
        self.assertEqual(packet["sound"], 5)


class EngineTests(unittest.TestCase):
    def test_baseline_absorbs_mounting_lean(self):
        node = feed(Engine(CONFIG), 40)
        self.assertLess(node.tilt_change, 0.01)
        self.assertEqual(node.level, NORMAL)

    def test_single_vibration_is_only_watch(self):
        engine = Engine(CONFIG)
        feed(engine, 40)
        node = feed(engine, 1, start=40, vibration=1)
        self.assertEqual(node.level, WATCH)

    def test_tilt_levels(self):
        for tilt, level in ((1.5, WATCH), (3.0, WARNING), (7.0, CRITICAL)):
            engine = Engine(CONFIG)
            feed(engine, 40)
            node = feed(engine, 20, start=40, tilt_deg=tilt)
            self.assertAlmostEqual(node.tilt_change, tilt, delta=0.05)
            self.assertEqual(node.level, level, f"{tilt} deg")

    def test_one_spike_does_not_alarm(self):
        engine = Engine(CONFIG)
        feed(engine, 40)
        feed(engine, 1, start=40, tilt_deg=20)
        node = feed(engine, 5, start=41)
        self.assertEqual(node.level, NORMAL)

    def test_tilt_with_vibration_escalates(self):
        engine = Engine(CONFIG)
        feed(engine, 40)
        node = feed(engine, 30, start=40, tilt_deg=3.0, vibration=1)
        self.assertEqual(node.level, CRITICAL)

    def test_silence_is_reported(self):
        engine = Engine(CONFIG)
        feed(engine, 25)
        engine.tick(1000 + 12 + 30)
        self.assertEqual(engine.nodes[1].link, "lost")
        self.assertEqual(engine.snapshot(1042)[0]["level"], WARNING)

    def test_mesh_copy_is_ignored(self):
        engine = Engine(CONFIG)
        packet = parse_line(SAMPLE)
        self.assertIsNotNone(engine.ingest(packet, 1000))
        self.assertIsNone(engine.ingest(dict(packet, via=2), 1000.2))
        self.assertEqual(engine.nodes[1].received, 1)

    def test_slower_interval_is_not_counted_as_loss(self):
        engine = Engine(CONFIG)
        for i in range(30):
            engine.ingest(dict(parse_line(SAMPLE), timestamp_ms=i * 2000), 1000 + i * 2)
        self.assertEqual(engine.nodes[1].missed, 0)
        engine.tick(1000 + 29 * 2 + 5)
        self.assertEqual(engine.nodes[1].link, "live")

    def test_edge_prediction_is_kept(self):
        packet = parse_line('{"node_id":1,"edge_state":2,"edge_class":3,"edge_confidence":91,"hops":1,"via":2}')
        self.assertEqual((packet["edge_class"], packet["edge_confidence"], packet["via"]), (3, 91, 2))

    def test_rezero(self):
        engine = Engine(CONFIG)
        feed(engine, 40)
        engine.rezero(1, 1020)
        node = feed(engine, 25, start=41, tilt_deg=8)
        self.assertLess(node.tilt_change, 0.01)


class ModelTests(unittest.TestCase):
    """End to end through the engine, with the saved synthetic-trained network."""

    def run_pattern(self, tilt_at, seconds=70):
        engine = Engine(CONFIG, net=model.load(ROOT / "model.json"))
        feed(engine, 40)
        engine.nodes[1].forget_pattern()
        for i in range(40, 40 + seconds * 2):
            feed(engine, 1, start=i, tilt_deg=tilt_at((i - 40) / 2))
        probs = engine.nodes[1].probs
        return model.CLASSES[probs.index(max(probs))]

    def test_still_node(self):
        self.assertEqual(self.run_pattern(lambda s: 0.0), "stable")

    def test_moved_once_is_disturbance(self):
        self.assertEqual(self.run_pattern(lambda s: 8.0 if s > 40 else 0.0), "disturbance")

    def test_steady_slow_tilting(self):
        self.assertEqual(self.run_pattern(lambda s: 0.6 * s / 60), "slow")

    def test_fast_tilting(self):
        self.assertEqual(self.run_pattern(lambda s: 3.5 * s / 60), "rapid")


if __name__ == "__main__":
    unittest.main()
