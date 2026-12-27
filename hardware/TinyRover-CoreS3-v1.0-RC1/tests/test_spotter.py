"""Where a detected person stands, and a detector process that misbehaves. No model needed."""
import asyncio
import io
import math
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "host"))
from depth_view import FAR, GROUND    # noqa: E402
from spotter import Spotter, answer, apple, degrees, place, spot    # noqa: E402

try:
    import Vision    # noqa: F401
    HAS_VISION = True
except ImportError:
    HAS_VISION = False


def person(left, right, bottom, score=.9):
    return "person", score, left, 0, right, bottom


class Place(unittest.TestCase):
    def test_feet_give_the_distance_and_left_is_left(self):
        row = int(np.argmin(abs(GROUND - 1.5)))
        t = place(person(20, 60, row))
        self.assertEqual((t["side"], t["by"]), ("left", "feet"))
        self.assertAlmostEqual(t["metres"], 1.5, delta=.1)
        self.assertGreater(t["degrees"], 20)
        self.assertEqual(place(person(260, 300, row))["side"], "right")
        self.assertEqual(place(person(140, 180, row))["side"], "middle")

    def test_the_nearest_answer_counts(self):
        row = int(np.argmin(abs(GROUND - 2)))
        ahead = np.full(20, FAR)
        ahead[8:12] = 1.4
        self.assertEqual(place(person(140, 180, row), math.inf, ahead)["by"], "depth")
        self.assertEqual(place(person(140, 180, row), .9, ahead)["metres"], .9)
        self.assertEqual(place(person(140, 180, row), 3.5, ahead)["by"], "depth")

    def test_the_laser_does_not_look_sideways(self):
        self.assertEqual(place(person(20, 60, 120), .4)["by"], "feet")

    def test_feet_below_the_picture_are_near(self):
        self.assertLess(place(person(100, 200, 240))["metres"], .25)

    def test_above_the_horizon_there_is_no_distance(self):
        self.assertIsNone(place(person(100, 200, 40))["metres"])

    def test_unsure_is_left_out_and_words_have_no_place(self):
        found = [person(0, 50, 120, .3), ("chair", .8, None, None, None, None), person(100, 200, 120)]
        out = spot(lambda jpeg: found, b"")
        self.assertEqual([t["name"] for t in out], ["person", "chair"])
        self.assertIsNone(out[1]["side"])

    def test_what_the_voice_gets(self):
        ask = dict(v=1, id="x", intent="what_do_you_see", age_ms=200)
        things = spot(lambda jpeg: [person(100, 200, 120), ("chair", .8, None, None, None, None)], b"")
        out = answer(ask, things, 300)
        self.assertEqual((out["id"], out["ok"], out["age_ms"]), ("x", True, 300))
        self.assertEqual(out["things"][1], dict(name="chair", side=None, metres=None))
        self.assertEqual(set(out["things"][0]), {"name", "side", "metres"})
        self.assertEqual(answer(ask, [], 300)["ok"], True)              # nobody there is an answer
        self.assertEqual(answer(ask, None, 300)["reason"], "no_picture")
        self.assertEqual(answer(ask, things, 5000)["reason"], "no_picture")
        self.assertEqual(answer(dict(ask, intent="come"), things, 300)["reason"], "unknown")

    def test_degrees(self):
        self.assertAlmostEqual(degrees(160), 0)
        self.assertAlmostEqual(degrees(0), -degrees(320))


class Worker(unittest.IsolatedAsyncioTestCase):
    async def spotter(self, body):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        script = Path(folder.name) / "w.py"
        script.write_text("import sys,time\nr=sys.stdin.buffer\nprint('ready',flush=True)\n" + body)
        s = Spotter(sys.executable)
        s.command = [sys.executable, str(script)]
        self.addCleanup(s.stop)
        await s.start()
        return s

    async def test_answers_and_nobody_is_not_no_answer(self):
        s = await self.spotter("while 1:\n n=int.from_bytes(r.read(4),'little');r.read(n)\n"
                               " print('[[\"person\",0.9,1,2,3,4]]' if n==3 else '[]' if n==4 else 'null',flush=True)\n")
        self.assertEqual(await s.ask(b"abc"), [["person", .9, 1, 2, 3, 4]])
        self.assertEqual(await s.ask(b"abcd"), [])
        self.assertIsNone(await s.ask(b"abcde"))
        self.assertTrue(s.ready)

    async def test_dead_slow_or_odd(self):
        for body in ("", "time.sleep(9)\n", "r.read(7);print('[[1]]',flush=True);time.sleep(9)\n",
                     "r.read(7);print('{\"a\":1}',flush=True);time.sleep(9)\n"):
            s = await self.spotter(body)
            t = asyncio.get_running_loop().time()
            self.assertIsNone(await s.ask(b"abc"))
            self.assertLess(asyncio.get_running_loop().time() - t, 1.5)
            self.assertFalse(s.ready)

    @unittest.skipUnless(HAS_VISION, "macOS with pyobjc only")
    async def test_the_built_in_detector_runs(self):
        from PIL import Image
        b = io.BytesIO()
        Image.new("RGB", (320, 240), (90, 80, 70)).save(b, "JPEG")
        self.assertEqual(apple()(b.getvalue()), [])
        s = Spotter(sys.executable)
        self.addCleanup(s.stop)
        await s.start()
        self.assertEqual(await s.ask(b.getvalue()), [])
        self.assertIsNone(await s.ask(b"no picture"))
        self.assertTrue(s.ready)


if __name__ == "__main__":
    unittest.main()
