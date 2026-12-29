"""In-memory fixtures for the format of self_check --train. No hardware or controller."""
import gzip
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import body_exam


def result(day, forward, backward, times=(120, 170, 220, 270, 320) * 2):
    front = 1100
    steps, history = [], {"F": [], "B": []}
    for t in times:
        for action, speed in (("F", forward), ("B", backward)):
            mm = round(speed * (t - 100))
            front += mm if action == "B" else -mm
            steps.append(dict(action=action, driven_ms=t, asked_ms=t + 7, moved_mm=mm,
                              front_mm=front, yaw_deg=0.1, gyro_lost_ms=0))
            history[action].append([t, mm])
    exam = [dict(action=s["action"], moved_mm=s["moved_mm"]) for s in steps[-6:]]
    return dict(ok=True, at=f"2026-12-{day:02} 12:00:00", steps=steps, history=history, exam=exam)


class TestBodyExam(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.groups = {r: [("hall" if r == "exam" else "room", self.folder / r)] for r in body_exam.GROUPS}
        self.save("old", result(1, .2, .25))
        self.save("recent", result(2, .45, .42))
        self.save("exam", result(3, .45, .42, (130, 170, 220, 260, 300) * 2))

    def save(self, role, data):
        (self.folder / role).write_text(json.dumps(data) + "\n")

    def check(self):
        return body_exam.evaluate(self.groups, floor_board=True)

    def test_independent_frozen_predictions(self):
        first = self.check()
        self.assertEqual(first["status"], "improved")
        for d in first["directions"].values():
            self.assertLess(d["candidate"]["median_mm"], d["prior"]["median_mm"])
            self.assertLess(d["candidate"]["median_mm"], d["rule"]["median_mm"])
            self.assertLessEqual(d["candidate"]["median_mm"], 10)
            self.assertEqual(d["fit"]["steps"], 20)
        # A bad result on the held-out floor must remain in the comparison.
        self.save("exam", dict(result(3, .45, .25, (130, 170, 220, 260, 300) * 2), ok=False))
        second = self.check()
        self.assertEqual(second["status"], "not_proven")
        self.assertEqual(second["directions"]["F"], first["directions"]["F"])
        self.assertEqual(second["directions"]["B"]["status"], "not_proven")
        self.assertEqual(first["directions"]["B"]["fit"], second["directions"]["B"]["fit"])

    def test_limit_uses_unrounded_median(self):
        self.save("old", result(1, .205, .205))
        self.save("recent", result(2, .27, .27))
        self.save("exam", result(3, .34, .34, (130, 170, 220, 260, 300) * 2))
        report = self.check()
        self.assertEqual(report["status"], "not_proven")
        for side in "FB":
            item = report["directions"][side]
            self.assertEqual(item["candidate"]["median_mm"], 10.0)  # actually 10.00404...
            self.assertEqual(item["status"], "not_proven")

    def test_differences_hidden_by_display_rounding(self):
        steps = [("F", t, 30) for t in (120, 170, 220, 270, 320)]
        old, current = body_exam.Body(steps), body_exam.Body(steps)
        old.predict = lambda a, t: 41 if t == 320 else 40.002
        for peak, expected in [(41, "improved"), (41.002, "not_proven")]:
            current.predict = lambda a, t: peak if t == 320 else 40
            item = body_exam.compare("F", old, current, steps, steps)
            self.assertEqual(item["candidate"], item["prior"])
            self.assertEqual(item["status"], expected)

    def test_provenance_required(self):
        self.assertEqual(body_exam.evaluate(self.groups)["status"], "unconfirmed_floor_board")
        for change in [dict(split="bench"), dict(bench=True), dict(synthetic=True), dict(why="impact"),
                       dict(history={}), dict(exam=[])]:
            self.save("recent", dict(result(2, .4, .4), **change))
            self.assertEqual(self.check()["status"], "invalid_check")

    def test_isolation(self):
        self.save("exam", result(3, .2, .25))
        self.assertEqual(self.check()["status"], "duplicate")
        self.save("exam", result(1, .3, .3))
        self.assertEqual(self.check()["status"], "bad_chronology")
        self.groups["exam"][0] = (" Room ", self.folder / "exam")
        self.assertEqual(self.check()["status"], "invalid_place")

    def test_missing_or_unreliable(self):
        for change in (dict(action="FL"), dict(driven_ms=0), dict(front_mm=1500), dict(gyro_lost_ms=600),
                       dict(yaw_deg=None), dict(yaw_deg=float("nan")), dict(moved_mm=400)):
            row = result(2, .4, .4)
            row["steps"][1].update(change)
            self.save("recent", row)
            self.assertEqual(self.check()["status"], "invalid_check")
        for times, reason in [((130, 180, 220), "short"), ((150,) * 6, "unreliable"),
                              ((130, 160, 200, 230, 370), "outside_trained_range")]:
            self.save("recent", result(2, .4, .4))
            self.save("exam", result(3, .4, .4, times))
            self.assertEqual(self.check()["directions"]["B"]["status"], reason)
        self.groups["exam"] = []
        self.assertEqual(self.check(), {"status": "short", "group": "exam"})

    def test_roam_cannot_teach_from_leg_guesses(self):
        log = self.folder / "events.jsonl.gz"
        with gzip.open(log, "wt") as f:
            for i, a in enumerate(["F", "BL", "B", "STOP"]):
                row = dict(type="state", mode="ROAM", session=10, epoch="E", active=a, id=i,
                           roam=dict(speed=500, legs=[[1, 1, 0, 5, 205, 50, 1]]))
                f.write((json.dumps(row) + "\n") * 4)
        tool = Path(body_exam.__file__)
        child = subprocess.run([sys.executable, "-I", "-B", str(tool), "--roam", str(self.folder)],
                               capture_output=True, check=True, text=True)
        self.assertNotIn(str(self.folder), child.stdout)
        self.assertEqual(json.loads(child.stdout)["roam"], [
            dict(status="no_fixed_reference", samples=0, observed=dict(F=1, B=1, turn=1))])
        log.write_bytes(b"bad")
        self.assertEqual(body_exam.inspect_roam(self.folder)["status"], "unreadable")


if __name__ == "__main__":
    unittest.main()
