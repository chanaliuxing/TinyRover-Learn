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
from depth_view import BUTTONS, MOST_BACKS, features                    # noqa: E402
from test_depth_view import scene                           # noqa: E402
from drive_steps import MOVES                               # noqa: E402
from self_check import Abort                                # noqa: E402
from rounds import Rounds                                   # noqa: E402


class RoundsTest(base.TurnCheckTest):
    """Only the tests here: those of the parent run in their own file."""

    async def go(self, steps, blind=False, slow=0, only_look=False, meddle=None, late=False, explore=0, lose=None, **world):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        picture = folder / "p.jpg"
        Image.new("RGB", (320, 240)).save(picture)

        def make(car, ranges, *args):
            class Fake(Rounds):
                def look(self):
                    self.pictured = self.latest()["ms"] - slow
                    return None if blind else (np.full(20, min(3., ranges()[0] / 1000)), .02, picture)

                def same_view(self, a, b):
                    was, self.was = getattr(self, "was", None), (car["x"], car["turn"])
                    return was is not None and math.dist(was, self.was) < 2

                def missing(self, since, until):
                    return (400, 400) if lose and lose(self) else super().missing(since, until)

                def calmly(self):
                    if meddle and len(self.steps) == 1:
                        meddle(self)
                    super().calmly()

                def get(self, path, conn=None):
                    if late and path.startswith("/pad?") and len(self.steps) == 1:
                        self.calm = [1, 1]          # knocked after the steering press
                    return super().get(path, conn)
            (folder / "round").mkdir()
            tool = Fake(folder / "round", None, *args, steps=steps, explore=explore)
            tool.only_look = only_look
            return tool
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

    async def test_random_presses_have_room_too(self):
        result, car, rows = await self.go(6, front=1500, rear=900, explore=1)
        self.assertEqual({r["why"] for r in rows}, {"random"})
        self.assertLess(car["far"], 1450)
        self.assertGreater(car["back"], -850)

    async def test_third_press_backward_only_after_short_ones(self):
        for grown, most in ((.3, 4), (.9, 2)):
            tool, shown = Rounds("/", None, 0, "/", steps=9), []
            tool.out = Path(self.enterContext(tempfile.TemporaryDirectory()))
            (tool.out / "p.jpg").write_bytes(b"x")
            e = dict(ms=1000, why="released")
            tool.calmly, tool.same_view = lambda: None, lambda a, b: False

            def decide(last, backs):
                shown.append(backs)
                if backs >= MOST_BACKS:
                    raise Abort("needs a person: no room")
                return (np.full(20, 1.), .01, tool.out / "p.jpg"), 1., math.inf, "BR", 1600, "back"

            def drive(action, ms):
                tool.cut = MOVES
                return (1 + grown) * 1000, dict(driven_ms=1100, yaw_deg=1.), e
            tool.decide, tool.drive = decide, drive
            with self.assertRaises(Abort):
                tool.train(0, {})
            self.assertEqual(len(shown) - 1, most)

    async def test_a_press_forward_that_goes_nowhere_does_not_allow_more_backs(self):
        for gained, most in ((.02, 4), (.4, 0)):
            tool = Rounds("/", None, 0, "/", steps=6)
            tool.out, shown = Path(self.enterContext(tempfile.TemporaryDirectory())), []
            (tool.out / "p.jpg").write_bytes(b"x")
            tool.calmly, tool.same_view = lambda: None, lambda a, b: False

            def decide(last, backs):
                shown.append(backs)
                a = "BR" if len(shown) < 5 else "FL"
                return (np.full(20, 1.), .01, tool.out / "p.jpg"), 1., math.inf, a, 600, "x"

            def drive(action, ms):
                tool.cut = MOVES if action == "BR" else None
                after = 1300 if action == "BR" else (1 - gained) * 1000
                return after, dict(driven_ms=600, yaw_deg=1.), dict(ms=1000, why="released")
            tool.decide, tool.drive = decide, drive
            tool.train(0, {})
            self.assertEqual(shown, [0, 1, 2, 3, 4, most])

    async def test_backs_for_a_second_when_nothing_tells_when_it_starts(self):
        result, car, rows = await self.go(1, front=500, stray=True, shaky_front=True)
        self.assertTrue(result["ok"], result)
        self.assertIn("at most 1 s", rows[0]["cut"])
        self.assertLess(rows[0]["driven_ms"], 1150)

    async def test_one_turn_not_measured_is_no_reason_to_end(self):
        for lose, why, n in ((lambda tool: not tool.steps, None, 3), (lambda tool: True, "two turns in a row not measured", 2)):
            result, car, rows = await self.go(3, front=1500, rear=900, lose=lose)
            self.assertEqual((result.get("why"), len(rows)), (why, n))
            self.assertIsNone(rows[0]["yaw_deg"])

    async def test_goes_back_over_ground_it_came_over_in_spite_of_floor_echoes(self):
        # It may still end with "no room" after a few echoes that happen to lie on a line.
        # 0.6 s took the real car 320 mm.
        result, car, rows = await self.go(5, front=1150, rear=5000, floor=True, speed=.7)
        self.assertEqual(rows[0]["action"][0], "F")
        self.assertTrue(any(r["action"][0] == "B" and r.get("cut") == MOVES for r in rows[1:]), rows)
        self.assertLess(car["far"], 1100)

    async def test_a_refused_press_is_no_person(self):
        # The steering press shakes the car, then the range behind is not free after all.
        result, car, rows = await self.go(3, front=700, rear=5000, shake=True)
        self.assertTrue(any("needs" in (r.get("failed") or "") for r in rows), rows)
        self.assertNotIn("someone moved it", str(result))

    async def test_a_thing_behind_still_stops_it_there(self):
        result, car, rows = await self.go(4, front=1150, rear=5000, floor=True, speed=.7, thing=280)
        self.assertFalse(any(r["action"][0] == "B" and (r.get("driven_ms") or 0) > 450 for r in rows if r["step"]), rows)

    async def test_stop_ends_the_round_for_good(self):
        result, car, rows = await self.go(6, front=4000, rear=4000, early=4)
        self.assertFalse(result["ok"])
        self.assertLessEqual(len(rows), 2)

    async def test_calls_a_person(self):
        result, car, rows = await self.go(4, front=500, rear=400)
        self.assertEqual((result["why"], rows, car["moved"]), ("needs a person: no room", [], 0))
        result, car, rows = await self.go(4, front=2000, blind=True)
        self.assertEqual((result["why"], rows, car["moved"]), ("needs a person: no picture", [], 0))

    async def test_never_presses_on_an_old_picture_or_when_only_looking(self):
        result, car, rows = await self.go(4, front=2500, slow=1600)
        self.assertEqual((result["why"], rows, car["moved"]), ("needs a person: too slow", [], 0))
        result, car, rows = await self.go(2, front=2500, only_look=True)
        self.assertEqual((result["ok"], len(rows), car["seen"]), (True, 2, []))

    async def test_lifted_or_knocked_between_presses(self):
        def knocked(tool):
            tool.calm = [1, 1]

        def turned(tool):
            t = max(tool.imu)
            tool.imu.update({t + 500: [0, 1, 0, 0, 40, 0], t + 510: [0, 1, 0, 0, 40, 0]})
        for meddle, why in ((knocked, "impact or tilt since the round began"), (turned, "someone moved it")):
            result, car, rows = await self.go(4, front=2500, rear=900, meddle=meddle)
            self.assertEqual((result["why"], len(rows), len(car["seen"])), (why, 2, 1))
            self.assertEqual(rows[-1]["failed"], why)

    async def test_knocked_just_before_it_drives(self):
        result, car, rows = await self.go(4, front=2500, rear=900, late=True)
        self.assertEqual((result["why"], len(rows)), ("impact or tilt since the round began", 2))
        self.assertLess(car["moved"], 1000)
        self.assertNotIn("driven_ms", rows[-1])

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
del base  # Never remove tests from the imported module during full discovery.


class LookTest(unittest.TestCase):
    def look(self, change=lambda rows, folder: None, flip=False, asleep=False):
        a = np.full((240, 320, 3), 90, np.uint8)
        a[205:, 20:160] = 180, 40, 40
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            for i in range(8):
                Image.fromarray(a[:, ::-1] if flip else a).save(d / f"{i}.jpg")
            rows = [dict(type="frame", seq=i, ms=10_000 + 100 * i, end=5000, active="STOP") for i in range(8)]
            change(rows, d)
            with (d / "events.jsonl").open("w+") as f:
                tool = Rounds(d, lambda images: [scene((160, 320, .8))] * len(images), 1, d)
                tool.file, tool.rows, tool.latest, tool.ask_s = f, rows, lambda: rows[-1], .25
                sent = rows[:]
                if asleep:              # no pictures until somebody asks
                    rows[:] = [dict(rows[0], type="state")]
                self.asked = []

                def get(path, conn):
                    self.asked.append(path)
                    if asleep and len(self.asked) > 1:
                        rows[:] = sent
                    if len(self.asked) == 1:
                        raise TimeoutError
                tool.get = get
                view = tool.look()
                return view and (view[0], view[2].name, tool.pictured)

    def test_uses_the_newest_pictures(self):
        ahead, name, at = self.look()
        self.assertEqual((name, at), ("7.jpg", 10_700))
        self.assertGreater(ahead[2], 2.9)
        self.assertAlmostEqual(ahead[15], .8, delta=.15)

    def test_asks_for_pictures_only_when_it_needs_them(self):
        self.assertEqual(self.look(asleep=True)[1], "7.jpg")
        self.assertEqual(self.asked, ["/frame"] * 2)      # the first one timed out
        self.look()
        self.assertEqual(self.asked, [])

    def test_newest_picture_not_written_yet(self):
        _, name, at = self.look(lambda _, d: (d / "7.jpg").unlink())
        self.assertEqual((name, at), ("6.jpg", 10_600))

    def test_no_view_while_rolling_moving_or_without_pictures(self):
        rolling = lambda rows, _: [r.update(end=8500) for r in rows]
        moving = lambda rows, _: [r.update(active="F") for r in rows]
        only_states = lambda rows, _: [r.update(type="state") for r in rows]
        old = lambda rows, _: rows.append(dict(rows[-1], type="state", ms=13_000))
        gone = lambda _, d: [f.unlink() for f in d.glob("*.jpg")]
        for change in (rolling, moving, only_states, old, gone):
            self.assertIsNone(self.look(change))

    def test_mirrored_picture_ends_it(self):
        with self.assertRaisesRegex(Exception, "mirrored"):
            self.look(flip=True)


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
