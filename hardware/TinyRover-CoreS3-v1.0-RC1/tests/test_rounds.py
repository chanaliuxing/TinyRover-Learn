"""Driving by itself against the real Gate, with made-up eyes. Loopback only. And learning."""
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
import learn                                                # noqa: E402
import test_turn_check as base                              # noqa: E402
from depth_view import BUTTONS, features                    # noqa: E402
from rounds import Rounds                                   # noqa: E402


class RoundsTest(base.TurnCheckTest):
    """Only the tests here: those of the parent run in their own file."""

    async def go(self, steps, blind=False, **world):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        picture = folder / "p.jpg"
        Image.new("RGB", (320, 240)).save(picture)

        def make(car, ranges, *args):
            class Fake(Rounds):
                def look(self):
                    self.latest()
                    return None if blind else (np.full(20, min(3., ranges()[0] / 1000)), .02, picture)

                def same_view(self, a, b):
                    was, self.was = getattr(self, "was", None), (car["x"], car["turn"])
                    return was is not None and math.dist(was, self.was) < 2
            return Fake(folder / "round", None, *args, steps=steps)
        result, car = await self.check(held=True, make=make, radius=(1500, 1500), **world)
        log = folder / "round" / "steps.jsonl"
        return result, car, [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []

    async def test_goes_to_and_fro_without_touching_the_wall(self):
        result, car, rows = await self.go(4, front=1500, rear=900)
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(rows), 4)
        self.assertEqual({r["action"][0] for r in rows}, {"F", "B"})
        self.assertLess(car["far"], 1450)
        self.assertTrue(all(r["driven_ms"] > 0 and "yaw_deg" in r and r["ahead"] for r in rows))

    async def test_stop_ends_the_round_for_good(self):
        result, car, rows = await self.go(6, front=4000, rear=4000, early=4)
        self.assertFalse(result["ok"])
        self.assertLessEqual(len(rows), 2)

    async def test_calls_a_person(self):
        result, car, rows = await self.go(4, front=500, rear=400)
        self.assertEqual((result["why"], rows, car["moved"]), ("needs a person: no room", [], 0))
        result, car, rows = await self.go(4, front=2000, blind=True)
        self.assertEqual((result["why"], rows, car["moved"]), ("needs a person: no picture", [], 0))

    async def test_does_not_push_for_ever(self):
        result, car, rows = await self.go(9, front=2500, rear=900, speed=0)
        self.assertEqual(result["why"], "needs a person: it pushes without moving")
        self.assertLessEqual(len(rows), 4)

    async def test_a_bump_ends_the_round(self):
        result, _, rows = await self.go(5, front=2500, rear=900, bump=1)
        self.assertEqual(result["why"], "impact or tilt during the last step")
        self.assertEqual(rows[-1]["failed"], result["why"])


for name in dir(base.TurnCheckTest):
    if name.startswith("test_") and name not in vars(RoundsTest):
        setattr(RoundsTest, name, None)
del base.TurnCheckTest


class LearnTest(unittest.TestCase):
    def rounds(self, folder, right, n=30, count=4):
        rng = np.random.default_rng(3)
        for k in range(count):
            d = Path(folder) / str(k)
            d.mkdir()
            rows, lessons = [], {}
            for i in range(n):
                ahead = np.full(20, 2.4)
                a = "FL" if rng.random() < .5 else "FR"
                ahead[slice(12, 20) if a == "FL" else slice(0, 8)] = 1.5
                rows.append(dict(step=i, action="F", last=None, ahead=ahead.tolist(), rough=.02, front=None, rear=None))
                lessons[i] = right(a, rng)
            (d / "steps.jsonl").write_text("\n".join(map(json.dumps, rows)))
            (d / "lessons.json").write_text(json.dumps(lessons))

    def test_learns_what_the_rules_do_not_do(self):
        with tempfile.TemporaryDirectory() as d:
            self.rounds(d, lambda a, _: dict(FL="BL", FR="BR")[a])
            report = learn.learn(d, Path(d) / "m.json")
            self.assertTrue(report["candidate"], report)
            lessons, ahead = learn.load(Path(d) / "m.json"), np.r_[np.full(12, 2.4), np.full(8, 1.5)]
            scores = lessons(features(ahead, math.inf, math.inf, None))
            self.assertEqual(max(scores, key=scores.get), "BL")
            text = (Path(d) / "m.json").read_text()
            (Path(d) / "m.json").write_text(text.replace('"lessons": 120', '"lessons": 121'))
            with self.assertRaises(ValueError):
                learn.load(Path(d) / "m.json")

    def test_noise_or_too_little_is_no_candidate(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as e:
            self.rounds(d, lambda a, r: BUTTONS[r.integers(5)])
            self.rounds(e, lambda a, _: "BL", n=5)
            for x in d, e:
                self.assertFalse(learn.learn(x, Path(x) / "m.json")["candidate"])
                self.assertFalse((Path(x) / "m.json").exists())


if __name__ == "__main__":
    unittest.main()
