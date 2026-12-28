"""What a picture tells the car that drives by itself, and a worker that misbehaves. No model needed."""
import asyncio
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "host"))
from depth_view import FAR    # noqa: E402
from roam_eyes import RoamEyes, anchor, free_floor, laser_of, narrow, pack, settle    # noqa: E402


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

    def test_what_only_the_camera_sees_within_a_metre_is_never_moved_away(self):
        for near in (.4, .6, .8, 1.):
            for laser in (0, 2.45 * near, 3 * near):            # nothing, or the wall far behind a leg or a bar
                for learned in (None, np.full(20, 1.5 * near)):
                    v = np.full(20, near)
                    self.assertTrue(np.allclose(settle(v, laser, learned), near), (near, laser))
        v = np.full(20, .8)                                     # one wall for both: moved as before
        self.assertTrue(np.allclose(settle(v, 1.1), 1.1))
        self.assertTrue(np.allclose(settle(v, 1.1, np.full(20, .5)), anchor(np.full(20, .5), 1.1)))      # learned may say nearer
        self.assertTrue(np.allclose(settle(np.full(20, 1.5), 2.), 2.))

    def test_nothing_learned_moves_a_near_leg(self):
        v = np.full(20, 1.2)
        v[9:11] = .8
        for learned in (np.full(20, .8), np.full(20, 1.2), v * 1.5):
            self.assertTrue((settle(v, 1.2, learned)[9:11] <= settle(v, 1.2)[9:11] + 1e-9).all())

    def test_one_leg_before_a_wall_and_the_most_it_moves(self):
        v = np.full(20, 1.2)
        for i in (4, 9):                                        # beside the beam and in it
            v[i] = .6
        for learned in (None, v * 1.5):
            out = settle(v, 1.7, learned)
            self.assertTrue(np.allclose(out[[4, 9]], .6))
            self.assertGreater(out[8], 1.4)
        rng = np.random.default_rng(0)
        for _ in range(300):
            v = rng.uniform(.1, 2.4, 20)
            out = settle(v, rng.uniform(0, 2.2), v * rng.uniform(.5, 1.5))
            self.assertTrue((out <= 1.5 * v + 1e-9).all())

    def test_only_what_is_not_near_follows_what_was_learned(self):
        far = np.full(20, 1.8)
        self.assertTrue(np.allclose(settle(np.full(20, 1.), 1.7, None, far)[7:13], 1.7))      # up to the laser where it looks
        self.assertTrue(np.allclose(settle(np.full(20, 1.), 1.75, None, np.full(20, 9.))[7:13], 1.75))
        self.assertTrue((settle(np.full(20, .8), 1.5, None, far) == settle(np.full(20, .8), 1.5)).all())  # the laser may look past it
        self.assertTrue((settle(np.full(20, .8), 0, None, far) == settle(np.full(20, .8), 0)).all())     # not without the laser
        rng = np.random.default_rng(0)
        for _ in range(500):
            v, laser, told = rng.uniform(.1, 2.6, 20), rng.choice([0, rng.uniform(.1, 2.2)]), rng.uniform(.1, 3, 20)
            learned = v * rng.uniform(.5, 1.5)
            old, new = settle(v, laser, learned), settle(v, laser, learned, told)
            self.assertTrue((new[:7] == old[:7]).all() and (new[13:] == old[13:]).all())       # nor beside it
            near = (v < .75) | (narrow(v) & (v < 1))
            self.assertTrue((new[near] == old[near]).all())                 # near things and legs: not a hair
            self.assertTrue((new >= old - 1e-9).all() and (new <= np.maximum(old, 2.5 * v) + 1e-9).all())
            if laser > .2:
                self.assertTrue((new[7:13] <= np.maximum(old[7:13], laser) + 1e-9).all())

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

    async def test_a_picture_it_cannot_judge_is_an_answer(self):
        e = await self.eyes("while 1:\n n=int.from_bytes(r.read(4),'little');r.read(4+n);print([],flush=True)\n")
        self.assertEqual(await e.ask(b"abc"), [])
        self.assertTrue(e.ready)

    async def test_one_slow_answer_does_not_cost_the_eyes(self):
        e = await self.eyes("k=0\nwhile 1:\n n=int.from_bytes(r.read(4),'little');r.read(4+n);k+=1;time.sleep(1.4*(k==2));print([k,k,n],flush=True)\n")
        self.assertEqual([await e.ask(b"abc"), await e.ask(b"abcd"), await e.ask(b"a")], [[1, 1, 3], [2, 2, 4], [3, 3, 1]])
        self.assertTrue(e.ready)

    @mock.patch("roam_eyes.SLOW", 1)
    async def test_dead_hanging_or_odd(self):
        for body in ("", "time.sleep(9)\n", "r.read(11);print('what',flush=True);time.sleep(9)\n"):
            e = await self.eyes(body)
            t = asyncio.get_running_loop().time()
            self.assertIsNone(await e.ask(b"abc"))
            self.assertLess(asyncio.get_running_loop().time() - t, 1.5)
            self.assertFalse(e.ready)
            self.assertIsNone(await e.ask(b"abc"))


if __name__ == "__main__":
    unittest.main()
