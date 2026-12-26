"""Long random presses against the real Gate, with made-up eyes. Loopback only."""
import json
import math
import random
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
import test_turn_check as base                              # noqa: E402
from drive_steps import solid                               # noqa: E402
from rounds import Rounds                                   # noqa: E402
from self_check import Abort                                # noqa: E402
from roam import KEEP_MM, LONGEST, Roam, options, pick, stopping   # noqa: E402

OPEN = np.full(20, 3.)


class RoamTest(base.TurnCheckTest):
    async def go(self, steps, eyes=None, behind=0, blind=False, action=None, **world):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        picture = folder / "p.jpg"
        Image.new("RGB", (320, 240)).save(picture)

        def make(car, ranges, *args):
            class Fake(Roam):
                def look(self):
                    self.pictured = self.latest()["ms"]
                    return np.full(20, min(3., ranges()[0] / 1000)), .02, picture

                def newest(self):
                    return None if blind and car["held"] > 300 else (self.latest()["ms"], picture)

                def judge(self, at, file):
                    return at, (eyes(car) if eyes else np.full(20, min(3., ranges()[0] / 1000))), .02

                def choose(self, *a):
                    a, ms, why = super().choose(*a)
                    return (action, LONGEST, why) if action and a[0] == "F" else (a, ms, why)

                def same_view(self, a, b):
                    return False
            (folder / "round").mkdir()
            tool = Fake(folder / "round", None, *args, steps=steps)
            tool.dice, tool.came = random.Random(3), behind
            return tool
        result, car = await self.check(held=True, make=make, radius=(2500, 2500), **world)
        return result, car, [json.loads(x) for x in (folder / "round" / "steps.jsonl").read_text().splitlines()]

    async def test_runs_up_to_the_wall_and_lets_go_in_time(self):
        result, car, rows = await self.go(1, front=1500, rear=900, action="F", eyes=lambda car: OPEN)
        self.assertIn("front range close", rows[0]["cut"], rows)
        self.assertGreater(car["far"], 500)
        # The model car stops dead. The real one still rolls: that must fit in what is left.
        self.assertGreater(1500 - car["far"], stopping(rows[0]["driven_ms"], 0) - 60)

    async def test_long_press_in_the_open(self):
        result, car, rows = await self.go(1, front=3900, rear=900, action="F")
        self.assertTrue(result["ok"], result)
        self.assertGreater(rows[0]["driven_ms"], LONGEST - 150)

    async def test_lets_go_for_what_only_the_picture_shows(self):
        def eyes(car):
            a = OPEN.copy()
            if car["held"] > 400:
                a[:] = .4
            return a
        result, car, rows = await self.go(1, front=3900, rear=900, action="F", eyes=eyes)
        self.assertIn("in the picture", rows[0]["cut"])
        self.assertLess(rows[0]["driven_ms"], 850)

    async def test_lets_go_when_it_cannot_see(self):
        result, car, rows = await self.go(1, front=3900, rear=900, action="F", blind=True)
        self.assertIn("no picture", rows[0]["cut"])
        self.assertLess(rows[0]["driven_ms"], 1300)

    async def test_backs_away_from_the_wall_and_drives_on(self):
        result, car, rows = await self.go(3, front=600, rear=1000)
        self.assertEqual(rows[0]["action"][0], "B", rows)
        self.assertLess(rows[0]["driven_ms"], 700)
        self.assertGreater(1000 + car["back"], 300)

    async def test_backs_over_floor_known_to_be_free(self):
        result, car, rows = await self.go(3, front=570, rear=1000, floor=True)
        self.assertGreater(car["back"], -60)        # nobody looked: the echoes count
        result, car, rows = await self.go(1, front=570, rear=1000, floor=True, behind=1000)
        self.assertLess(car["back"], -60, rows)

    async def test_a_real_thing_behind_still_stops_it(self):
        result, car, rows = await self.go(3, front=570, rear=260, behind=1000)
        self.assertEqual(car["back"], 0, rows)

    async def test_never_backs_when_it_could_not_tell_that_it_moves(self):
        result, car, rows = await self.go(3, front=600, rear=1000, shaky_front=True)
        self.assertFalse(result["ok"])
        self.assertTrue(all("no steady front range" in r["failed"] for r in rows), rows)
        self.assertEqual(car["back"], 0)

    async def test_stop_and_a_hung_link_end_it(self):
        result, car, rows = await self.go(6, front=3000, rear=900, early=4)
        self.assertFalse(result["ok"])
        self.assertLessEqual(len(rows), 2)
        result, car, rows = await self.go(2, front=3000, rear=900, action="F", stall=400)
        self.assertIn("close or old", rows[0]["cut"])
        self.assertLess(rows[0]["driven_ms"], 1000)


for name in dir(base.TurnCheckTest):
    if name.startswith("test_") and name not in vars(RoamTest):
        setattr(RoamTest, name, None)
del base


class PickTest(unittest.TestCase):
    def test_floor_echoes_are_not_a_thing(self):
        echo = [313, 292, 285, 258, 249, 312, 252, 293, 244, 239, 225, 264, 238, 331, 270, 256, 235, 348, 278, 291]
        self.assertFalse(any(solid(echo[:i], 8) for i in range(8, 21)))
        self.assertTrue(solid([262, 259, 264, 260, 258, 263, 261, 257], 8))
        self.assertTrue(solid([480, 452, 431, 398, 377, 349, 318, 296], 8))     # one that comes nearer
        self.assertTrue(solid([-1, 300, 140, 120], 8))

    def test_age_of_a_picture_counts_from_when_it_was_taken(self):
        self.assertAlmostEqual(Roam.taken(dict(ms=884749, capture_us=884628117)), 884628.117)
        self.assertEqual(Roam.taken(dict(ms=884749)), -math.inf)        # unknown counts as too old

    def test_waits_until_it_no_longer_turns(self):
        tool = Roam("/tmp", None, 1, Path("/tmp"), steps=1)
        tool.rolling, tool.wait_s, began = True, 0, time.monotonic()

        def read():             # turns for 0.6 s more
            ms = int((time.monotonic() - began) * 1000)
            tool.imu[ms] = [0, 1, 0, 0, 10 if ms < 600 else 1, 0]
        tool.read = read
        with mock.patch.object(Rounds, "settle", side_effect=Abort("reached")):
            with self.assertRaises(Abort):
                tool.settle()
        self.assertGreater(time.monotonic() - began, .9)
        self.assertLess(time.monotonic() - began, 1.6)

    def test_room_for_a_link_that_hangs_at_the_worst_moment(self):
        for held in (500, 900, 1300, 1600):
            v = .7 * (held - 60) / 1000
            gone = v * 200 + .7 * .2 * 100          # 200 ms more, still gaining speed
            self.assertGreaterEqual(stopping(held, 0) + 1, KEEP_MM + gone + (v + .14) * 840)

    def test_forward_wherever_there_is_room(self):
        dice, n = random.Random(1), 400
        got = [pick(OPEN, .02, 3., math.inf, None, 0, dice) for _ in range(n)]
        self.assertEqual({a for a, _, _ in got}, {"F", "FL", "FR"})
        self.assertGreater(len({ms for _, ms, _ in got}), 10)
        ahead = np.r_[np.full(14, 3.), np.full(6, .9)]      # something on the right
        got = [pick(ahead, .02, 3., math.inf, None, 0, dice)[0] for _ in range(n)]
        self.assertGreater(got.count("FL"), 2 * got.count("FR"))

    def test_backward_only_without_room_and_never_blind(self):
        near, dice = np.full(20, .5), random.Random(1)
        self.assertEqual(set(options(near, .02, .5, math.inf, "F", 0)), {"BL", "BR"})
        self.assertEqual(options(near, .02, .5, .5, "F", 0), {})
        self.assertEqual(options(near, .02, .5, math.inf, "BL", 4), {})
        self.assertEqual(pick(near, .02, None, math.inf, "F", 0, dice)[0], "STOP")
        self.assertEqual(pick(OPEN, .02, 3., None, "F", 0, dice)[0], "STOP")
        self.assertEqual(options(OPEN, .5, 3., math.inf, None, 4), {})       # a picture that cannot be judged

    def test_leaves_the_distance_the_real_car_rolled(self):
        # (ms held, mm rolled after letting go), the longest of the real presses of 2026-12-26
        for ms, rolled in ((599, 125), (602, 241), (608, 237), (655, 301), (679, 306), (733, 317), (876, 383),
                           (877, 479), (906, 451), (1597, 697), (359, 81), (481, 137)):
            self.assertGreater(stopping(ms, 0) - KEEP_MM, rolled * .95, ms)


if __name__ == "__main__":
    unittest.main()
