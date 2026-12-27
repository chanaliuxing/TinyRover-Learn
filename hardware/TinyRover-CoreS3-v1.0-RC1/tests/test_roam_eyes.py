"""What a picture tells the car that drives by itself, and a worker that misbehaves. No model needed."""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "host"))
from depth_view import FAR    # noqa: E402
from roam_eyes import RoamEyes, anchor, free_floor, laser_of, pack    # noqa: E402


class Free(unittest.TestCase):
    def test_open_and_a_leg(self):
        v = np.full(20, FAR)
        self.assertEqual(free_floor(v, .01), [FAR] * 3)
        v[9:11] = .8                                    # straight ahead
        left, middle, right = free_floor(v, .01)
        self.assertEqual(middle, .8)
        v = np.full(20, FAR)
        v[4:7] = .8                                     # a leg to the left
        left, middle, right = free_floor(v, .01)
        self.assertLess(left, 1)
        self.assertEqual(right, FAR)

    def test_a_picture_it_cannot_judge(self):
        self.assertIsNone(free_floor(np.full(20, FAR), .2))
        self.assertIsNone(free_floor(np.full(20, np.nan), .01))

    def test_the_laser_stretches_a_short_picture(self):
        v = np.full(20, 1.)
        v[0], v[1], v[2] = FAR, .29, .4                 # open, a leg close by, one a little further
        w = anchor(v, 1.3)
        self.assertAlmostEqual(w[10], 1.3)
        self.assertEqual((w[0], w[1]), (FAR, .29))
        self.assertAlmostEqual(w[2], .46)
        self.assertAlmostEqual(anchor(v, 2.)[10], 1.5)  # never more than this
        for laser in (.8, 0, .15):                      # never nearer, and nothing without a reading
            self.assertTrue((anchor(v, laser) == v).all())
        self.assertTrue((anchor(np.full(20, FAR), 1.) == FAR).all())
        self.assertTrue(np.isnan(anchor(np.full(20, np.nan), 1.)).all())
        d = np.linspace(.2, FAR, 200)                   # further stays further
        s = np.r_[[np.where(np.isin(np.arange(20), range(7, 13)), .8, x) for x in d]]
        self.assertTrue((np.diff([anchor(x, 1.2)[0] for x in s]) >= 0).all())

    def test_a_leg_before_a_far_wall_still_counts(self):
        v = np.full(20, 1.)
        v[9] = .3                                       # thin: the laser measures the wall behind it
        self.assertEqual(free_floor(anchor(v, 1.5), .01)[1], .3)

    def test_a_thing_the_laser_looks_past_is_let_nearer_but_not_lost(self):
        for true, laser, stretched in ((.3, .9, .3), (.4, 1.5, .5), (.5, .8, .75), (.6, .95, .9)):   # known price, see the docs
            v = np.full(20, 1.)
            v[9] = true                                 # a leg
            leg = free_floor(anchor(v, laser), .01)[1]
            bar = free_floor(anchor(np.full(20, true), laser), .01)[1]      # a low bar across the whole view
            self.assertAlmostEqual(bar, stretched)
            self.assertTrue(true - 1e-6 <= leg <= stretched + 1e-6)

    def test_only_a_reading_of_that_moment(self):
        f = dict(front=[900, 5100], capture_us=5_000_000)
        self.assertEqual(laser_of(f), 900)
        for other in (dict(front=[900, 5200]), dict(front=[-1, 5000]), dict(front=None)):
            self.assertEqual(laser_of({**f, **other}), 0)
        self.assertEqual(laser_of({}), 0)
        wrapped = dict(front=[900, 40], capture_us=(2**32 - 60) * 1000)
        self.assertEqual(laser_of(wrapped), 900)

    def test_pack(self):
        self.assertEqual(pack([2.45, .39, 12]), 240399)


class Worker(unittest.IsolatedAsyncioTestCase):
    async def eyes(self, body):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        script = Path(folder.name) / "w.py"
        script.write_text("import sys,time\nr=sys.stdin.buffer\nprint('ready',flush=True)\n" + body)
        e = RoamEyes(sys.executable, "none")
        e.command = [sys.executable, str(script)]
        self.addCleanup(e.stop)
        await e.start()
        self.assertTrue(e.ready)
        return e

    async def test_answers(self):
        e = await self.eyes("while 1:\n n=int.from_bytes(r.read(4),'little');l=int.from_bytes(r.read(4),'little');r.read(n);print([1,l,n],flush=True)\n")
        self.assertEqual(await e.ask(b"abc"), [1, 0, 3])
        self.assertEqual(await e.ask(b"abcde", 1234), [1, 1234, 5])

    async def test_dead_slow_or_odd(self):
        for body in ("", "time.sleep(9)\n", "r.read(11);print('what',flush=True);time.sleep(9)\n"):
            e = await self.eyes(body)
            t = asyncio.get_running_loop().time()
            self.assertIsNone(await e.ask(b"abc"))
            self.assertLess(asyncio.get_running_loop().time() - t, 1.5)
            self.assertFalse(e.ready)
            self.assertIsNone(await e.ask(b"abc"))


if __name__ == "__main__":
    unittest.main()
