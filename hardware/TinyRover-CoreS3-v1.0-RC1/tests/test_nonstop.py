"""One press, run after run, until the S3's battery is low. Against the rover's own Gate. Loopback only."""
import asyncio

import test_roam_console as base
from test_mac_controls import station


class Nonstop(base.RoamConsole):
    level = 80

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.why, self.bumps, self.touch, self.gyro = "no_room", 5, None, 1
        self.froze = 0                                  # the car's time in the pictures stands still
        task = asyncio.create_task(self.tells())
        self.addCleanup(task.cancel)
        await asyncio.sleep(.1)

    async def tells(self):
        """The real car repeats its battery and why its last run ended in every status."""
        while True:
            if self.s.frames:
                self.s.frames[-1]["battery"] = [self.level, 3800]
                self.s.frames[-1]["imu"] = [[(self.froze or station.clock()) // 1_000_000 + i, 0, 0, 1, i * self.gyro, 0, 0]
                                                for i in range(3)] if self.gyro else []
            self.s.roam_why = "" if self.mode() == "ROAM" else self.why
            self.s.roam_told = dict(bumps=self.bumps, **({} if self.touch is None else dict(touch=self.touch)))
            self.s.roam_told_at = station.clock()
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

    async def test_every_run_of_one_press_draws_as_the_first(self):
        self.s.hello["pick"] = 1
        await self.running(on="1", pick="25")
        self.assertEqual(self.rover.g.pick(), 25)
        self.rover.g.halt(self.rover.ms())
        await asyncio.sleep(1)
        self.assertTrue(await self.again(8))
        self.assertEqual(self.rover.g.pick(), 25)
        self.assertEqual(await self.post("stop"), 200)
        await self.ends(.5)
        await self.ended("stop")
        await self.running(token="b" * 36)              # the next press says nothing of it: off again
        self.assertEqual(self.rover.g.pick(), 0)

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

    async def pause(self, why="no_room", wait=1.0, **more):
        """One run that has just ended by itself; the next would follow about three seconds later."""
        self.why = why
        for name, value in more.items():
            setattr(self, name, value)
        await self.running(on="1")
        self.s.nonstop.run.at -= 60_000_000_000         # not a short one
        self.rover.g.halt(self.rover.ms())
        await asyncio.sleep(wait)

    async def silence(self, seconds, eyes=False):
        """No status arrives, then the link is back. The car ended its run after three seconds."""
        real, self.rover.t.pad_ack = self.rover.t.pad_ack, lambda *a, **k: asyncio.sleep(0)
        await asyncio.sleep(seconds)
        self.rover.t.pad_ack = real

    async def test_a_lost_link_never_starts_it_again(self):
        for seconds in (3.4, 5):
            await self.running(on="1", token=str(seconds)[0] * 36)
            self.why = "link_timeout"
            await self.silence(seconds)
            await self.ended("link_timeout", 1)
            self.assertFalse(await self.again(5))
            self.rover.g.halt(self.rover.ms())
            await asyncio.sleep(1)

    async def test_a_lost_link_in_a_pause_never_starts_it_again(self):
        await self.pause()
        await self.silence(3.4)
        await self.ended("link_timeout", 1)

    async def test_picked_up(self):
        await self.pause("impact", bumps=1)
        await self.ended("shaken", 5)

    async def test_the_fifth_knock_goes_on(self):
        await self.pause("impact")
        self.assertTrue(await self.again(5))

    async def test_tilted_in_a_pause(self):
        await self.pause()
        real = self.rover.t.pad_ack
        self.rover.t.pad_ack = lambda cmd, **k: real(cmd, **{**k, "tilt": 1})
        await self.ended("tilt", 1)
        self.rover.t.pad_ack = real
        self.assertFalse(await self.again(5))

    async def rocks(self, *spans):
        """The run ends while a knock rocks the car; it leans during these spans, in seconds from then."""
        await self.running(on="1")
        real, t0 = self.rover.t.pad_ack, asyncio.get_running_loop().time()
        self.rover.t.pad_ack = lambda cmd, **k: real(cmd, **{**k, "tilt": int(any(
            a <= asyncio.get_running_loop().time()-t0 < b for a, b in spans))})
        self.rover.g.halt(self.rover.ms())

    async def test_a_knock_that_rocks_it_goes_on(self):
        await self.rocks((0, 2.6))
        await asyncio.sleep(5.2)
        self.assertEqual((self.mode(), bool(self.s.nonstop)), ("WEB_BENCH", True))      # rolls out, then stands 3 s first
        self.assertTrue(await self.again(5))

    async def test_a_hand_that_holds_it_level_after_a_knock(self):
        await self.rocks((0, 2.6))
        await asyncio.sleep(2)
        self.gyro = 4                                   # 8 degrees/s to and fro
        await self.ended("tilt", 4)
        self.gyro = 1
        self.assertFalse(await self.again(5))

    async def test_one_calm_picture_is_not_three_seconds(self):
        await self.rocks((0, 1))
        self.froze = station.clock()                    # pictures stall, control goes on
        await asyncio.sleep(6.5)
        self.assertEqual((self.mode(), bool(self.s.nonstop)), ("WEB_BENCH", True))
        self.froze = 0
        await asyncio.sleep(2.5)
        self.assertEqual((self.mode(), bool(self.s.nonstop)), ("WEB_BENCH", True))
        self.assertTrue(await self.again(3))

    async def test_no_gyroscope_no_start(self):
        self.gyro = None
        await self.rocks((0, 1))
        await self.ended("tilt", 22)

    async def test_rocking_twice_goes_on(self):
        await self.rocks((0, 1), (1.4, 2))
        self.assertTrue(await self.again(10))

    async def test_lies_over_after_a_knock(self):
        await self.rocks((0, 60))
        await self.ended("tilt", 7)

    async def test_lifted_after_a_knock(self):
        await self.rocks((0, 1), (2.5, 3))
        await self.ended("tilt", 4)

    async def test_stop_on_the_car_in_a_pause(self):
        await self.pause()
        self.rover.g.halt(self.rover.ms())              # firmware V28: only the raised number tells
        await self.ended("touch_or_link", 1)
        self.assertFalse(await self.again(5))

    async def test_v29_tells_a_finger_from_a_gap(self):
        await self.pause(touch=4)
        self.rover.g.halt(self.rover.ms())              # a gap: nobody touched
        self.assertTrue(await self.again(5))
        self.rover.g.halt(self.rover.ms())
        await asyncio.sleep(2.8)
        self.rover.g.halt(self.rover.ms())              # a finger at the last moment, its count comes later
        await asyncio.sleep(.2)
        self.touch = 5
        await self.ended("touch", 1)

    async def test_stop_while_the_first_start_is_being_sent(self):
        real = self.s.send_roam
        async def slow():
            await real()
            self.s.roam = None                          # what a stop does meanwhile
        self.s.send_roam = slow
        r = await self.press(on="1")
        self.assertEqual((r.status, r.headers.get("X-Refused"), self.s.nonstop), (409, "stopped", None))

    async def test_a_fault_leaves_no_run_behind(self):
        await self.pause()
        real = self.s.write
        def full(obj):
            if obj.get("type") == "roam_start":
                raise OSError(28, "disk full")
            real(obj)
        self.s.write = full
        await self.ended("fault", 5)
        self.assertIsNone(self.s.roam)
        self.assertFalse(await self.again(2))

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

    async def test_a_page_closed_while_it_drives(self):
        await self.running(on="1")
        self.looks = False
        self.assertLess(await self.ends(6), 2)
        await self.ended("page_gone", 1)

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
