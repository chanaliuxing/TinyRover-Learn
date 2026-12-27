"""Dry replay from the compiled firmware and its serializer, no sockets or data files."""
import json
import tempfile
import unittest

from real_gate import load
from roam_labels import derive


class WireContract(unittest.TestCase):
    def test_motion_to_outcome_then_range_loss(self):
        # Synthetic sample path only. Bypass disk entirely; the real recorder
        # does not let SIM publish a field run. The rear range ends this run.
        origin = 2200
        rows = []
        with tempfile.TemporaryDirectory() as tmp:
            g = load(tmp)
            g.setup(7)
            g.beat(origin)
            g.range(3300, 650, origin)
            g.tick(origin)
            self.assertEqual(g.roam(7, 1, 10000, origin, origin, b"AUTO"), b"accepted")
            for dt in range(0, 11000, 3):
                now = origin + dt
                mm = max(0, dt-750)//5
                front, rear = 3300-mm, 650+mm
                if rear > 2000:
                    rear = -1
                g.range(front, rear, now)
                if dt % 120 == 0:
                    g.beat(now)
                    if g.mode() == b"ROAM":
                        g.roam(7, 1, 0, now, now, b"AUTO")
                g.tick(now)
                if dt % 60 == 0:
                    status = json.loads(b"{" + g.telemetry()[1:] + b"}")
                    rows.append(dict(type="frame", epoch="test", session=1, ms=now,
                                     seq=len(rows)+1, capture_us=now*1000, fresh="fresh",
                                     jpeg_mode="RGB", jpeg_ok=True, sha256="0"*64,
                                     vbus=0, imu_ok=1, hit=0, tilt=0, gap=0,
                                     front=[front, now], front_status=0,
                                     rear=[rear, now], rear_status=11 if rear > 0 else -1,
                                     mode=g.mode().decode(), active=g.active().decode(),
                                     **status))
        summary, groups = derive(dict(path="dry", epoch="test", session=1, run_id=1,
                                      budget_ms=10000, field=True, site="synthetic"), rows)
        self.assertEqual(summary["why"], "range_lost")
        self.assertTrue(summary["stop_seen"])
        self.assertEqual(summary["issues"], [])
        self.assertGreater(summary["powered_ms"], 0)
        self.assertGreater(summary["motion_ms"], 0)
        self.assertGreater(summary["usable"], 0)
        self.assertEqual(groups["body"][0]["reason"], "startup")
        for sample in groups["forward"]:
            self.assertEqual(sample["reason"], "horizon")
            self.assertLess(sample["exposure_us"], sample["start"]*1000)
            self.assertEqual(sample["target"].count(None), 2)


if __name__ == "__main__":
    unittest.main()
