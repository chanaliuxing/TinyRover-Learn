"""Answers from self-driven runs: only what the car really found out, never a guess."""
import json
import tempfile
import unittest
from pathlib import Path

import roam_labels

T0 = 0xffffffff - 3000          # the car's clock wraps in the middle of the run
MASK = 0xffffffff
F, B = 1, 2
WHY = {name: i for i, name in enumerate(roam_labels.WHY)}


class RoamLabels(unittest.TestCase):
    def record(self, legs, until=8000, fronts=None, frames=True, **extra):
        """legs: (phase, steer, start, end, rolled, why) in ms after the start."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        rows = []
        at = lambda ms: (T0 + ms) & MASK
        for i, ms in enumerate(range(0, until, 100)):
            now = []
            for n, (phase, steer, start, end, rolled, why) in enumerate(legs, 1):
                if start <= ms:
                    over = end <= ms
                    now.append([n, phase, steer, at(start), at(end) if over else 0,
                                rolled if ms >= start + rolled else 0, WHY[why] if over else 0])
            front = fronts(ms) if fronts else 3000 - ms // 4
            row = dict(type="frame" if frames else "state", epoch="E", ms=at(ms), seq=i, mode="ROAM", vbus=0,
                       jpeg_mode="RGB", capture_us=at(ms - 40) * 1000, front=[front, at(ms)], rear=[900, at(ms)],
                       roam=dict(run=1, at=at(0), tight=0, legs=now[-6:]))
            row.update({k: v for k, v in extra.items() if k not in ("tight", "ended")})
            row["roam"]["tight"] = extra.get("tight", 0)
            row["roam"]["why"] = extra.get("ended", "")
            rows.append(row)
            if frames:
                (folder / f"{i}.jpg").touch()
        (folder / "events.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows) + '{"roam": cut off')
        labels, left = roam_labels.label(folder, "kitchen")
        return [(x["way"], x["good"], x["why"]) for x in labels], dict(left), labels

    def test_near_knock_and_two_free_seconds(self):
        got, left, full = self.record([(F, 0, 0, 1000, 700, "moved"), (F, 1, 1000, 3500, 0, "steered"),
                                       (F, 2, 3500, 4200, 0, "near"), (B, 0, 4300, 4900, 200, "moved"),
                                       (F, 0, 5000, 6900, 600, "bumped")])
        self.assertEqual(got, [("FL", 1, "drove"), ("FR", 0, "near"), ("F", 0, "bumped")])
        self.assertEqual(left, {"startup": 1})
        for x in full:                          # the picture was taken before the choice, across the clock's wrap
            self.assertTrue(0 <= x["age_ms"] <= 250)
        self.assertEqual({x["place"] for x in full}, {"kitchen"})

    def test_a_slow_try_tells_who_was_right(self):
        start = [(F, 0, 0, 1000, 0, "seenAhead"), (B, 0, 1200, 1800, 200, "moved"), (0, 0, 2600, 2600, 0, "doubted")]
        for why, good in (("passed", 1), ("bumped", 0), ("stood", 0), ("near", 0), ("seenAhead", None), ("lost", None)):
            got, left, _ = self.record(start + [(F, 0, 2600, 5000, 500, why)])
            self.assertEqual(got, [] if good is None else [("F", good, why)])
        self.assertEqual(self.record(start + [(F, 0, 2600, 5000, 500, "halted")], ended="impact")[0], [("F", 0, "bumped")])
        self.assertEqual(self.record(start + [(F, 0, 2600, 5000, 500, "stood")], active="STOP")[0], [])     # it did not push
        self.assertIn("never_moved", self.record(start + [(F, 0, 2600, 5000, 0, "stood")])[1])               # motors without power
        self.assertEqual(self.record(start + [(F, 0, 2600, 5000, 500, "passed")], frames=False)[0], [])

    def test_standing_and_the_fifth_knock(self):
        moved = (F, 0, 0, 1000, 700, "moved")
        got, _, _ = self.record([moved, (F, 1, 1000, 2700, 0, "stood")], fronts=lambda ms: 1500 + ms % 30)
        self.assertEqual(got, [("FL", 0, "stood")])
        got, _, _ = self.record([moved, (F, 1, 1000, 2000, 0, "halted")], ended="impact")
        self.assertEqual(got, [("FL", 0, "bumped")])

    def test_no_answer_when_it_was_not_driving(self):
        legs = [(F, 0, 0, 1000, 700, "moved"), (F, 1, 1000, 2700, 0, "stood")]
        still = lambda ms: 1500 + ms % 30
        for active, want in (("STOP", []), ("FL", [("FL", 0, "stood")])):
            got, left, _ = self.record(legs, fronts=still, active=active)
            self.assertEqual(got, want)
        self.assertIn("not_pushed", self.record(legs, fronts=still, active="STOP")[1])

    def test_stopped_by_an_opinion_after_covering_free_floor(self):
        legs = [(F, 0, 0, 1000, 700, "moved"), (F, 1, 1000, 2000, 0, "seenAhead")]
        for tight in (0, 1):
            got, _, _ = self.record(legs + [(B, 0, 2200, 2900, 300, "moved")], tight=tight)
            self.assertEqual(got, [("FL", 1, "covered")])
        got, _, _ = self.record(legs + [(B, 0, 2100, 2400, 0, "bumped")])     # it rolled into something
        self.assertEqual(got, [])

    def test_no_answer_when_nobody_can_say(self):
        moved = (F, 0, 0, 1000, 700, "moved")
        for name, second, extra in (("steered", (F, 1, 1000, 2000, 0, "steered"), dict(fronts=lambda ms: 3000 - ms // 10)),
                                    ("seenAhead", (F, 1, 1000, 2000, 0, "seenAhead"), dict(fronts=lambda ms: 3000 - ms // 10)),
                                    ("seenAhead", (F, 1, 1000, 2000, 0, "seenAhead"), dict(fronts=lambda ms: 1000 - ms // 4)),
                                    ("seenAhead", (F, 1, 1000, 2000, 0, "seenAhead"), dict(fronts=lambda ms: 1500 if ms < 1500 else 900)),
                                    ("seenAhead", (F, 1, 1000, 2000, 0, "seenAhead"), dict(hit=1)),
                                    ("seenAhead", (F, 1, 1000, 1200, 0, "seenAhead"), dict(fronts=lambda ms: 3000 - ms)),
                                    ("seenAhead", (F, 1, 1000, 2000, 0, "seenAhead"), dict(fronts=lambda ms: -1 if ms == 1500 else 3000 - ms // 4)),
                                    ("halted", (F, 1, 1000, 2000, 0, "halted"), {}),
                                    ("stood_unclear", (F, 1, 1000, 3500, 0, "stood"), {}),
                                    ("stood_unclear", (F, 1, 1000, 1057, 0, "stood"), {}),
                                    ("stood_unclear", (F, 1, 1000, 2600, 0, "stood"), dict(fronts=lambda ms: -1)),
                                    ("too_soon", (F, 1, 1000, 1000, 0, "near"), {}),
                                    ("too_soon", (F, 2, 1000, 1200, 0, "bumped"), {}),
                                    ("halted", (F, 1, 1000, 3500, 0, "halted"), {}),
                                    ("not_seen_moving", (F, 1, 1000, 3500, 0, "steered"), dict(fronts=lambda ms: -1)),
                                    ("no_end", (F, 1, 1000, 99999, 0, "near"), {}),
                                    ("usb", (F, 1, 1000, 2000, 0, "near"), dict(vbus=1)),
                                    ("turning_round", (F, 1, 1000, 2000, 0, "near"), dict(tight=1)),
                                    ("no_picture", (F, 1, 1000, 2000, 0, "near"), dict(frames=False)),
                                    ("not_seen_moving", (F, 1, 1000, 3500, 0, "steered"), dict(fronts=lambda ms: 1500))):
            with self.subTest(name, leg=second):
                after = (B, 0, 2200, 2900, 300, "moved")
                got, left, _ = self.record([moved, second] + [after] * (second[4 - 1] <= 2000), **extra)
                self.assertEqual((got, left), ([], {"startup": 1, name: 1}))


if __name__ == "__main__":
    unittest.main()
