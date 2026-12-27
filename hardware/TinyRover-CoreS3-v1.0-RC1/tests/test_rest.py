"""An unused rover rests but stays on Wi-Fi, and the page always wakes it. Loopback only."""
import asyncio
import time

import test_mac_controls as fixture
from mac_preview import REST_NS


class Rest(fixture.DriveFixture):
    dual = True

    async def beats(self, seconds, **pad):
        """Answer as the rover does; return (time, asked picture period) of every heartbeat."""
        got, end = [], time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                raw = await self.ws.receive_bytes(timeout=max(.01, end - time.monotonic()))
            except asyncio.TimeoutError:
                break
            cmd = raw[32:].decode().split()
            if cmd[2] == "HB":
                got.append((time.monotonic(), int(cmd[4]) & 0xffff))
                await self.pad_ack(cmd, **pad)
        return got

    async def look(self):
        return (await self.client.get("/pad?sight=1")).headers

    async def watch(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            await self.client.get("/frame?view=auto&after=")
            await asyncio.sleep(.05)

    async def test_a_page_left_open_lets_it_rest_and_one_click_wakes_it(self):
        self.s.used_at = fixture.station.clock() - REST_NS
        watching = asyncio.create_task(self.watch(6))
        self.addCleanup(watching.cancel)
        awake = await self.beats(.6)
        self.assertEqual({p for _, p in awake[2:]}, {65535})            # no pictures, though a page is open
        self.assertGreater(len(awake), 4)                               # normal pace until the rover says it rests
        await self.beats(.2, rest=1, locked=1)
        quiet = await self.beats(2.6, rest=1, locked=1)
        self.assertIn(len(quiet), (2, 3))
        self.assertEqual({p for _, p in quiet}, {65535})
        self.assertEqual((await self.look())["X-Rest"], "1")
        self.assertEqual(await self.post("begin"), 409)        # locked: nothing moves before it is awake
        self.s.used_at = fixture.station.clock() - REST_NS              # (that press was a use as well)
        await self.beats(.1, rest=1, locked=1)
        t0 = time.monotonic()
        self.assertEqual(await self.post("wake"), 204)
        woken = await self.beats(.5, rest=1, locked=1)
        self.assertLess(woken[0][0] - t0, .3)
        self.assertNotIn(65535, {p for _, p in woken})
        self.assertGreater(len(woken), 4)
        self.assertEqual((await self.look())["X-Rest"], "waking")
        await self.beats(.3)
        self.assertEqual((await self.look())["X-Rest"], "0")

    async def test_opening_the_page_wakes_it(self):
        self.s.used_at = self.s.view_at = self.s.live_at = fixture.station.clock() - REST_NS
        await self.beats(.3, rest=1, locked=1)
        self.assertLess(len(await self.beats(1.5, rest=1, locked=1)), 3)
        t0 = time.monotonic()
        await self.client.get("/")
        await self.client.get("/frame?view=auto")
        woken = await self.beats(.5, rest=1, locked=1)
        self.assertLess(woken[0][0] - t0, 1)
        self.assertEqual(woken[-1][1], 75)

    async def test_a_tool_or_a_press_counts_as_use(self):
        for ask in (lambda: self.client.get("/frame?view=auto"), lambda: self.post("begin")):
            self.s.used_at = self.s.view_at = self.s.live_at = fixture.station.clock() - REST_NS
            await self.beats(1.2, rest=1, locked=1)
            job = asyncio.create_task(ask())
            woken = await self.beats(.5, rest=1, locked=1)
            await job
            self.assertNotEqual(woken[-1][1], 65535)

    async def test_an_awake_rover_never_gets_slow_heartbeats(self):
        self.s.used_at = self.s.view_at = self.s.live_at = fixture.station.clock() - REST_NS
        got = await self.beats(1.5)
        self.assertLess(max(b[0] - a[0] for a, b in zip(got, got[1:])), .25)


if __name__ == "__main__":
    import unittest
    unittest.main()
