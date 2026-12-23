import unittest

from cores3_still_audit import audit


def recording():
    rows = []
    for i in range(41):
        ms = (2**32 - 2500 + 500*i) % 2**32
        rows.append(dict(epoch="A", session=1, seq=i+1, ms=ms, type="frame",
                         t_utc=f"2026-12-22T00:00:{i//2:02d}.{i%2*500:03d}+00:00",
                         imu_samples=4, imu_ready=True, imu_drop=0, active="STOP", drive=False, imu_ok=1, tilt=0, crash=0,
                         front=dict(mm=500, read_ms=(ms-20) % 2**32),
                         rear=dict(mm=600, read_ms=(ms-30) % 2**32)))
    return rows+[dict(status="still_summary", rows=len(rows), action_commands_sent=0,
                      requests={"GET /": 1, "GET /state": 41})]


class StillAudit(unittest.TestCase):
    def test_wrap_and_state(self):
        r = recording()
        r[5].update(type="state", seq=0)
        self.assertEqual(audit(r)["recorded_window"], "PASS")

    def test_invalid_advancing_vs_stalled(self):
        r = recording()
        for row in r[:-1]:
            row["rear"]["mm"] = -1
        self.assertEqual(audit(r)["rear"]["updates"], 40)
        self.assertIn("rear_invalid", audit(r)["reasons"])
        for row in r[:-1]:
            row["rear"]["read_ms"] = 0
        self.assertEqual(audit(r)["rear"]["updates"], 0)
        self.assertIn("rear_stale", audit(r)["reasons"])

    def test_unsafe_or_discontinuous(self):
        for change in (dict(active="F"), dict(drive=True), dict(tilt=1), dict(crash=1),
                       dict(imu_ok=0), dict(seq=1), dict(session=2), dict(epoch="B"),
                       dict(ms=2000), dict(sonar=dict(mm=300, read_ms=0))):
            with self.subTest(change):
                r = recording()
                r[5].update(change)
                self.assertEqual(audit(r)["recorded_window"], "HOLD")

    def test_camera_stall_despite_state_heartbeat(self):
        r = recording()
        for row in r[10:20]:
            row.update(type="state", seq=0)
        self.assertIn("camera_gap", audit(r)["reasons"])

    def test_imu_missing_despite_ok_flag(self):
        for change in (dict(imu_ready=False), dict(imu_samples=0), dict(imu_drop=3)):
            r = recording()
            r[20].update(change)
            self.assertIn("imu_samples", audit(r)["reasons"])

    def test_age_and_clearance(self):
        for side, mm, age in (("front", 349, 0), ("rear", 299, 0), ("rear", 600, 220)):
            r = recording()
            r[5][side].update(mm=mm, read_ms=(-age) % 2**32)
            self.assertEqual(audit(r)["recorded_window"], "HOLD")

    def test_incomplete_or_write(self):
        r = recording()
        with self.assertRaises(ValueError):
            audit(r[:-1])
        r[-1]["requests"]["POST /"] = 1
        self.assertIn("requests", audit(r)["reasons"])
