"""One press, run after run, until the S3's battery is low. Against the rover's own Gate. Loopback only."""
import asyncio

import test_roam_console as base


class Nonstop(base.RoamConsole):
    level = 80

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.why = "no_room"
        task = asyncio.create_task(self.tells())
        self.addCleanup(task.cancel)
        await asyncio.sleep(.1)

    async def tells(self):
        """The real car repeats its battery and why its last run ended in every status."""
        while True:
            if self.s.frames:
                self.s.frames[-1]["battery"] = [self.level, 3800]
            self.s.roam_why = "" if self.mode() == "ROAM" else self.why
            await asyncio.sleep(.01)

    async def again(self, limit):
        for _ in range(int(limit * 50)):
            if self.mode() == "ROAM":
                return True
            await asyncio.sleep(.02)
        return False

    async def ended(self, why, seconds=3):
        for _ in range(seconds * 50):
            if not self.s.nonstop:
                break
            await asyncio.sleep(.02)
        self.assertIsNone(self.s.nonstop)
        self.assertEqual(self.s.nonstop_why, why)
        self.assertFalse(await self.again(1))

    async def test_goes_on_after_a_run_that_ended_by_itself_until_stop(self):
        await self.running(on="1")
        self.rover.g.halt(self.rover.ms())
        await asyncio.sleep(1)
        self.assertEqual((self.mode(), self.head["X-Roam"], self.head["X-Nonstop"]), ("WEB_BENCH", "run", "1"))
        self.assertTrue(await self.again(8))
        self.assertEqual(await self.post("stop"), 200)
        self.assertLess(await self.ends(.5), .3)
        await self.ended("stop")

    async def test_stop_between_two_runs(self):
        await self.running(on="1")
        self.rover.g.halt(self.rover.ms())
        await asyncio.sleep(1)
        self.assertEqual(await self.post("stop"), 200)
        self.assertFalse(await self.again(7))

    async def final(self, why):
        await self.running(on="1")
        self.why = why
        self.rover.g.halt(self.rover.ms())
        await self.ended(why, 8)

    async def test_final_touch(self):
        await self.final("touch")

    async def test_final_tilt(self):
        await self.final("tilt")

    async def test_final_link(self):
        await self.final("link_timeout")

    async def test_final_imu(self):
        await self.final("imu_stale")

    async def test_low_battery_stops_it_at_once_but_one_low_reading_does_not(self):
        await self.running(on="1")
        self.level = 15
        await asyncio.sleep(3)
        self.level = 60
        await asyncio.sleep(4)
        self.assertEqual(self.mode(), "ROAM")
        self.level = 20
        self.assertLess(await self.ends(7), 6.5)
        await self.ended("low_battery")
        await asyncio.sleep(.2)
        self.assertEqual((await self.press("b" * 36, on="1")).headers["X-Refused"], "low_battery")

    async def test_an_unknown_battery_is_not_a_full_one(self):
        for level in (-1, None, 400):
            self.level = level
            await asyncio.sleep(.1)
            self.assertEqual((await self.press(str(level)[0] * 36, on="1")).headers["X-Refused"], "low_battery")

    async def test_closed_page_and_no_way_out(self):
        await self.running(on="1")
        self.rover.g.halt(self.rover.ms())
        await asyncio.sleep(.5)
        self.looks = False
        await self.ended("page_gone")
        self.looks = True
        await asyncio.sleep(.2)
        await self.running(on="1", token="c" * 36)
        self.s.nonstop.short = 7
        self.rover.g.halt(self.rover.ms())
        await asyncio.sleep(.2)
        self.assertEqual(self.s.nonstop.wait, 27_000_000_000)
        self.s.nonstop.wait = 0
        await self.ended("cannot_leave")

    async def test_an_ordinary_run_is_never_repeated(self):
        await self.running()
        self.rover.g.halt(self.rover.ms())
        self.assertFalse(await self.again(5))


for name in [n for n in dir(base.RoamConsole) if n.startswith("test_") and n not in Nonstop.__dict__]:
    setattr(Nonstop, name, None)            # those run in their own file
del base
