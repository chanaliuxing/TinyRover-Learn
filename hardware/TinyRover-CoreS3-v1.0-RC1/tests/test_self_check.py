"""The self-check against the real Gate and a simulated car. Loopback only."""
import asyncio
import contextlib
import time
import uuid

import test_mac_controls as fixture
from real_gate import RealRover
from self_check import SelfCheck


class SelfCheckTest(fixture.DriveFixture):
    async def asyncSetUp(self):
        self.dual = True
        await super().asyncSetUp()

    async def check(self, front=900, speed=.6, sign=1, lose=None, dead_ms=40, train=False,
                    rear=156, fade=1, tool_does=None):
        """speed in mm/ms after dead_ms of relay and motor delay, then a short coast."""
        rover = RealRover(self, one_way=.004)
        start = front
        car = dict(front=front, low=front, pressed=None, moved=0, number=0, start=0, end=0)

        def ranges():
            shown = -1 if lose and car["front"] < lose else round(car["front"])
            return shown, round(rear + (start - car["front"] if train else 0))

        async def physics():
            last = time.monotonic()
            while True:
                await asyncio.sleep(.004)
                now = time.monotonic()
                a = rover.g.active()
                if rover.g.number() != car["number"]:
                    car["power"] = fade ** rover.g.number()
                    car.update(number=rover.g.number(), start=rover.ms(), end=rover.ms())
                rover.g.range(*ranges(), rover.ms())
                if a == b"STOP":
                    car["pressed"] = None
                else:
                    car["pressed"] = car["pressed"] or now
                    car["moved"] += 1
                    car["end"] = rover.ms()
                    if (now - car["pressed"]) * 1000 > dead_ms:
                        car["front"] -= (1 if a == b"F" else -1) * sign * speed * car.get("power", 1) * (now - last) * 1000
                        car["low"] = min(car["low"], car["front"])
                        car["far"] = max(car.get("far", 0), car["front"])
                last = now

        async def pictures():
            while True:
                ms = rover.ms()
                self.seq += 1
                await self.emit(self.jpeg, type="frame", seq=self.seq, capture_us=ms * 1000,
                                arm=rover.g.arm(), mode=rover.g.mode().decode(),
                                active=rover.g.active().decode(), id=car["number"], imu_ok=1, hit=0, tilt=0,
                                front=[ranges()[0], ms], rear=[ranges()[1], ms], sonar=[-1, 0], ms=ms,
                                imu=[[ms, 0, 1, 0, 0, 0, 0]], why=rover.g.why().decode(), start=car["start"], end=car["end"],
                                battery=[90, 3900], charging=0, vbus=0)
                await asyncio.sleep(.04)

        jobs = [asyncio.create_task(x()) for x in (rover.receive, rover.apply, rover.safety, physics, pictures)]
        jobs.append(asyncio.create_task(self.s.watchdog()))
        try:
            await asyncio.sleep(.6)
            tool = SelfCheck(self.client.port, self.s.args.data, note=lambda x: None)
            result = await asyncio.to_thread(tool_does or tool.run, *((tool,) if tool_does else (train,)))
            await asyncio.sleep(.3)
            self.assertEqual(rover.g.active(), b"STOP")
            timed = getattr(self, "hello_extra", {}).get("step")
            self.assertNotIn("HOLD" if timed else "STEP", rover.ops)
            if car["moved"]:
                self.assertIn("STEP" if timed else "HOLD", rover.ops)
            return result, car
        finally:
            for j in jobs:
                j.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.gather(*jobs, return_exceptions=True)

    async def test_measures_both_directions(self):
        result, car = await self.check()
        self.assertTrue(result["ok"], result)
        for name in ("forward", "backward"):
            self.assertEqual(result[name]["n"] + result[name]["late"], 4 if name == "forward" else 3)
            self.assertTrue(10 < result[name]["median_mm"] < 90, result)
        self.assertGreater(car["low"], 600)

    async def trains(self, **car_is):
        result, car = await self.check(front=1200, rear=800, train=True, **car_is)
        self.assertTrue(result["ok"], result)
        self.assertGreater(car["low"], 600)
        self.assertLess(car["far"], 1200 + 60)
        self.assertGreaterEqual(len(result["steps"]), 20)

    async def test_training_strong(self):
        await self.trains(speed=.45, dead_ms=90)

    async def test_training_weak(self):
        await self.trains(speed=.17, dead_ms=110)

    async def test_training_fading(self):
        await self.trains(speed=.4, dead_ms=90, fade=.97)

    async def test_training_stops_for_something_behind(self):
        result, _ = await self.check(front=1200, rear=250, train=True)
        self.assertEqual(result["why"], "something behind, or rear range lost")
        self.assertFalse([s for s in result["steps"] if s["action"] == "B"])

    async def test_close_board_never_moves(self):
        result, car = await self.check(front=220)
        self.assertIn("board at 220", result["why"])
        self.assertEqual(car["moved"], 0)

    async def test_wrong_direction_stops_after_one_press(self):
        result, _ = await self.check(sign=-1)
        self.assertEqual(result["why"], "moved the wrong way")
        self.assertEqual(sum(abs(s["moved_mm"]) > 10 for s in result["steps"]), 1)

    async def test_fast_car_aborts_after_one_press(self):
        result, car = await self.check(speed=10)
        self.assertEqual(result["why"], "moved too far or turned")
        self.assertEqual(sum(abs(s["moved_mm"]) > 10 for s in result["steps"]), 1)
        self.assertGreater(car["low"], 100)

    async def test_board_lost_during_a_press(self):
        result, _ = await self.check(lose=890)
        self.assertFalse(result["ok"])
        self.assertIn(result["why"], ("board too close or lost", "front range not steady: is the board in place?"))


class TimedStepTest(SelfCheckTest):
    """The same checks with firmware that times each press itself."""
    hello_extra = dict(step=300)

    async def check(self, rear=700, **kwargs):      # STEP also needs a clear rear sensor
        return await super().check(rear=rear, **kwargs)

    async def test_steps_are_exact(self):
        result, _ = await self.check()
        self.assertTrue(result["ok"], result)
        for s in result["steps"]:
            self.assertLess(abs(s["driven_ms"] - s["asked_ms"]), 25, s)

    async def test_board_lost_during_a_press(self):
        result, _ = await self.check(lose=890)
        self.assertIn(result["why"], ("the rover stopped the step early",
                                      "front range not steady: is the board in place?"))

    async def test_training_stops_for_something_behind(self):
        result, car = await self.check(front=1200, rear=60, train=True)
        self.assertFalse(result["ok"])
        self.assertFalse([s for s in result["steps"] if s["action"] == "B"])


class StepGuardTest(fixture.DriveFixture):
    """The host sends STEP once, only when idle and ready."""
    dual, hello_extra = True, dict(step=300)

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.sent = []
        self.pump = asyncio.create_task(self.rover())
        self.addAsyncCleanup(self.close)
        await asyncio.sleep(.2)

    async def close(self):
        self.pump.cancel()
        await asyncio.gather(self.pump, return_exceptions=True)

    async def rover(self):
        while True:
            cmd = (await self.ws.receive_bytes())[32:].decode().split()
            if cmd[2] == "HB":
                await self.pad_ack(cmd, ms=5000)
            else:
                self.sent.append(cmd)

    async def fresh(self):
        await asyncio.sleep(.25)
        await self.frame("STOP")
        self.sent.clear()

    async def assert_refused(self, *args, **kwargs):
        before = len(self.sent)
        self.assertEqual(await self.post(*args, **kwargs), 409)
        await asyncio.sleep(.03)
        self.assertEqual(len(self.sent), before)

    async def test_guards(self):
        for bad in (dict(ms=49), dict(ms=301), dict(ms="x"), dict(a="STOP"), dict(a="Q"), dict(arm=8),
                    dict(session=8), dict(stamp=fixture.station.clock() - 300_000_000)):
            await self.fresh()
            await self.assert_refused("step", **{"ms": 100, "token": str(uuid.uuid4()), **bad})
        await self.fresh()
        self.assertEqual(await self.post("step", ms=100, a="F", token="b" * 36), 200)
        await asyncio.sleep(.02)
        self.assertEqual([x[2:3] + x[4:] for x in self.sent], [["STEP", "7", "F", "100", "5000"]])
        await self.assert_refused("step", ms=100, token="c" * 36)      # no proof of rest yet
        await self.fresh()
        await self.assert_refused("step", ms=100, token="b" * 36)      # one request, one step
        self.assertEqual(await self.post("begin", token="d" * 36), 200)
        await self.assert_refused("step", ms=100, token="e" * 36)      # never during a hold

    async def test_eco_slows_the_stream_for_steps_only(self):
        await self.fresh()
        self.s.live_at = fixture.station.clock()
        self.assertEqual(self.s.video_period(self.s.live_at), 75)
        self.assertEqual(await self.post("step", ms=100, a="F", token="f" * 36, eco=1), 200)
        now = fixture.station.clock()
        self.s.live_at = now
        self.s.last = dict(self.s.last, active="F")
        self.assertEqual(self.s.video_period(now), 1000)
        self.s.lab.run = object()                               # demonstrations stay at full rate
        self.assertEqual(self.s.video_period(now), 0)
        self.s.lab.run = None
        self.assertEqual(self.s.video_period(now + 4_000_000_000), 0)


class YawTest(fixture.unittest.TestCase):
    def yaw(self, rate, gap=(), shake=0):
        tool = SelfCheck(1, ".")
        tool.imu = {t: [0, 1, 0, 0, rate(t), 0] for t in range(0, 1200, 15) if not (gap and gap[0] < t < gap[1])}
        if gap:
            tool.imu[max(t for t in tool.imu if t <= gap[0])] = [0, 1, 0, 0, shake, 0]
        return tool.yaw(0, 1200)

    def test_one_shake_before_missing_samples_is_no_turn(self):
        self.assertLess(abs(self.yaw(lambda t: 0, (500, 740), -45)), 1)

    def test_a_real_turn_is_measured_with_and_without_missing_samples(self):
        for gap in ((), (500, 740)):
            self.assertAlmostEqual(self.yaw(lambda t: -20, gap, -20), -23.7, delta=.5)


class MissingGyroTest(fixture.unittest.TestCase):
    def drive(self, times, rate=0):
        tool = SelfCheck(1, ".")
        e = dict(hit_ms=0, tilt_ms=0, start=0, end=700, id=2, ms=2000)
        tool.rows, tool.bias = [e], 0
        tool.latest, tool.settle, tool.press = lambda: e, lambda: 1000, lambda a, ms: (1, 0)
        tool.imu = {t: [0, 1, 0, 0, rate, 0] for t in times}
        return tool.drive("FL", 700)[1]

    def test_too_much_missing_is_not_no_turn(self):
        every = range(0, 2001, 15)
        for times in ([], [t for t in every if t > 400], [t for t in every if t < 1600],
                      [t for t in every if not 500 < t < 900], [t for t in every if t % 400 > 200]):
            with self.assertRaisesRegex(Exception, "turn not measured"):
                self.drive(times, -20)

    def test_a_little_missing_is_recorded(self):
        got = self.drive([t for t in range(0, 2001, 15) if not 500 < t < 740], -20)
        self.assertAlmostEqual(got["yaw_deg"], -39.9, delta=.5)
        self.assertGreater(got["gyro_lost_ms"], 200)
        self.assertEqual(self.drive(range(0, 2001, 15))["gyro_lost_ms"], 0)


class OldFirmwareTest(fixture.DriveFixture):
    async def test_step_is_refused_without_support(self):
        self.assertEqual(await self.post("step", ms=100), 409)


if __name__ == "__main__":
    fixture.unittest.main()
