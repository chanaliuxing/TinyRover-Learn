"""The console's stall recorder."""
import asyncio
import time
import unittest

import stalls


def disk_is_slow():
    time.sleep(.8)


class Stalls(unittest.IsolatedAsyncioTestCase):
    async def test_names_the_line_that_blocks_and_nothing_else(self):
        said = []
        task = asyncio.create_task(stalls.watch(said.append))
        await asyncio.sleep(.5)
        quiet = list(said)
        disk_is_slow()
        await asyncio.sleep(.5)
        self.assertFalse([q for q in quiet if "disk_is_slow" in q])
        mine = [s for s in said if "disk_is_slow" in s]
        self.assertEqual(len(mine), 1, said)
        self.assertRegex(mine[0], r"^stall: \d\d:\d\d:\d\d \d\.\d s, watcher late \d\.\d s, at test_stalls.py:\d+ disk_is_slow")
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task


if __name__ == "__main__":
    unittest.main()
