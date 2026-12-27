"""What a picture tells the car that drives by itself, and a worker that misbehaves. No model needed."""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "host"))
from depth_view import FAR    # noqa: E402
from roam_eyes import RoamEyes, free_floor, pack    # noqa: E402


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
        e = await self.eyes("while 1:\n n=int.from_bytes(r.read(4),'little');r.read(n);print([1,2,n],flush=True)\n")
        self.assertEqual(await e.ask(b"abc"), [1, 2, 3])
        self.assertEqual(await e.ask(b"abcde"), [1, 2, 5])

    async def test_dead_slow_or_odd(self):
        for body in ("", "time.sleep(9)\n", "r.read(7);print('what',flush=True);time.sleep(9)\n"):
            e = await self.eyes(body)
            t = asyncio.get_running_loop().time()
            self.assertIsNone(await e.ask(b"abc"))
            self.assertLess(asyncio.get_running_loop().time() - t, 1.5)
            self.assertFalse(e.ready)
            self.assertIsNone(await e.ask(b"abc"))


if __name__ == "__main__":
    unittest.main()
