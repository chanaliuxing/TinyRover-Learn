"""The console's "drive by itself" button against the rover's own Gate. Loopback only."""
import asyncio
import time
from unittest import mock

import test_mac_controls as fixture
from real_gate import RealRover


class FakeEyes:
    ready, tried, free, wait, laser = False, -60, [2.4, 1.1, .35], .03, None

    async def start(self):
        self.ready = True

    async def ask(self, jpeg, laser=0):
        self.laser = laser
        await asyncio.sleep(self.wait)
        return self.free


class RoamConsole(fixture.DriveFixture):
    dual, hello_extra = True, dict(roam=1, step=300)

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.rover = RealRover(self, one_way=.004)
        self.looks, self.usb = True, 0
        for job in (self.s.watchdog(), self.rover.receive(), self.rover.apply(), self.rover.safety(),
                    self.sense(), self.page()):
            task = asyncio.create_task(job)
            self.addCleanup(task.cancel)
        await asyncio.sleep(.6)

    async def sense(self):
        while True:
            self.rover.g.range(2000, 900, self.rover.ms())
            if self.s.frames:
                self.s.frames[-1].update(vbus=self.usb, ingress_ns=fixture.station.clock())
            await asyncio.sleep(.02)

    async def page(self):
        while True:
            if self.looks:
                self.head = (await self.client.get("/pad?sight=1")).headers
            await asyncio.sleep(.04)

    async def press(self, token="a" * 36, **more):
        h = self.head
        q = dict(op="roam", token=token, a="STOP", ms="120000", stamp=h["X-Stamp"],
                 session=h["X-Session"], arm=h["X-Arm"], **more)
        return await self.client.post("/bench", params=q, headers=self.headers)

    def mode(self):
        return self.rover.g.mode().decode()

    async def ends(self, limit):
        t0 = time.monotonic()
        while self.mode() == "ROAM":
            self.assertLess(time.monotonic() - t0, limit)
            await asyncio.sleep(.01)
        return time.monotonic() - t0

    async def running(self, **more):
        self.assertEqual(self.head["X-Roam"], "ready")
        r = await self.press(**more)
        self.assertEqual(r.status, 200, r.headers.get("X-Refused"))
        await asyncio.sleep(.3)
        self.assertEqual((self.mode(), self.head["X-Roam"]), ("ROAM", "run"))

    async def test_a_pause_is_confirmed_only_when_it_stands_and_starts_nothing_after(self):
        self.s.preview = self.client.port
        go = {"X-Rover": "pause"}
        ask = lambda path, h: self.client.post(path, headers=h)
        self.assertEqual((await ask("/pause", {})).status, 403)
        await self.running()
        r = await ask("/pause", go)
        self.assertEqual((r.status, await r.text()), (200, "standing"))
        self.assertEqual((self.mode(), self.rover.g.active()), ("WEB_BENCH", b"STOP"))
        await asyncio.sleep(.2)
        self.assertEqual(self.head["X-Roam"], "paused")
        self.assertEqual((await self.press("b" * 36)).status, 409)
        self.assertEqual((await ask("/resume", go)).status, 200)
        await asyncio.sleep(1)
        self.assertEqual((self.mode(), self.head["X-Roam"]), ("WEB_BENCH", "ready"))     # nothing went on by itself

    async def test_a_pause_without_an_answer_from_the_rover_is_no_yes(self):
        self.s.preview = self.client.port
        self.s.at_rest = lambda now: False
        r = await self.client.post("/pause", headers={"X-Rover": "pause"})
        self.assertEqual((r.status, self.s.paused), (503, True))

    async def test_a_file_nobody_touches_stops_it_and_a_fresh_one_starts_nothing(self):
        import os
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            self.s.run_file = Path(d) / "run"
            task = asyncio.create_task(self.s.follow_run_file())
            self.addCleanup(task.cancel)
            await asyncio.sleep(.2)
            self.assertEqual(self.head["X-Roam"], "paused")             # no file
            self.s.run_file.touch()
            await asyncio.sleep(.2)
            await self.running()
            self.s.preview = self.client.port
            state = await (await self.client.get("/state")).json()
            self.assertEqual((state["paused"], state["moving"]), (False, True))
            old = time.time() - 4
            os.utime(self.s.run_file, (old, old))
            self.assertLess(await self.ends(1), 1)
            self.s.run_touched = (self.s.run_file.stat().st_mtime_ns, 0)       # known for long, whatever the wall clock says
            with mock.patch('mac_preview.time.time_ns', lambda: self.s.run_file.stat().st_mtime_ns):
                self.assertTrue(self.s.held())
            await asyncio.sleep(.4)
            state = await (await self.client.get("/state")).json()
            self.assertEqual((state["paused"], state["moving"], state["refused"]), (True, False, "paused"))
            self.s.run_file.touch()
            await asyncio.sleep(1)
            self.assertEqual((self.mode(), self.head["X-Roam"]), ("WEB_BENCH", "ready"))

    async def test_stop_reaches_the_car_when_the_log_cannot_be_written(self):
        await self.running()
        def full(_):
            raise OSError(28, "disk full")
        self.s.write = full
        stops = self.rover.ops.get("STOP", 0)
        r = await self.client.post("/bench", params=dict(op="stop"), headers=self.headers)
        self.assertEqual(r.status, 200)
        self.assertLess(await self.ends(.5), .5)        # far sooner than its own 3 s
        self.assertGreater(self.rover.ops.get("STOP", 0), stops)

    async def test_runs_on_until_stop_and_never_again(self):
        await self.running()
        await asyncio.sleep(3.6)                        # longer than the rover's 3 s: it was renewed
        self.assertEqual(self.mode(), "ROAM")
        self.assertGreater(self.rover.g.number(), 0)
        self.assertGreater(self.rover.ops["ROAM"], 8)
        self.assertEqual((await self.press("b" * 36)).status, 409)      # one at a time
        self.assertEqual(await self.post("stop"), 200)
        self.assertLess(await self.ends(.5), .3)
        self.assertEqual(self.rover.g.roam_why(), b"stop")
        n = self.rover.ops["ROAM"]
        self.assertEqual((await self.press()).status, 409)              # the same press again
        await asyncio.sleep(.8)
        self.assertEqual((self.rover.ops["ROAM"], self.mode()), (n, "WEB_BENCH"))

    async def test_closing_the_page_ends_it(self):
        await self.running()
        self.looks = False
        took = await self.ends(6)
        self.assertTrue(1.2 < took < 2, took)           # 1.5 s without the page, then a STOP: not the rover's own 3 s on top
        self.assertEqual(self.rover.g.roam_why(), b"stop")
        self.assertIsNone(self.s.roam)
        self.looks = True
        self.s.roam_why = "stop"                        # as the real car repeats it
        await asyncio.sleep(1)
        self.assertEqual((self.mode(), self.head["X-Roam"], self.head["X-Roam-Why"]), ("WEB_BENCH", "ready", "page_gone"))

    async def test_a_closed_page_whose_stop_is_lost_still_ends_it(self):
        await self.running()
        send = self.s.send
        async def lost(what, *a, **k):
            if what != "STOP":
                await send(what, *a, **k)
        self.s.send = lost
        self.looks = False
        self.assertLess(await self.ends(6), 5)
        self.assertEqual(self.rover.g.roam_why(), b"link_timeout")

    async def test_the_rover_ending_it_is_final(self):
        await self.running()
        self.rover.g.halt(self.rover.ms())              # as a touch or a knock does
        await asyncio.sleep(1)
        self.assertIsNone(self.s.roam)
        self.assertEqual(self.mode(), "WEB_BENCH")
        self.assertEqual(self.rover.g.active(), b"STOP")

    async def see(self, **changes):
        self.s.hello["roam"] = 2
        self.s.eyes = FakeEyes()
        vars(self.s.eyes).update(changes)
        task = asyncio.create_task(self.s.watch_roam())
        self.addCleanup(task.cancel)

        async def pictures():
            while True:
                f = dict(self.s.frames[-1], session=self.s.session, ingress_ns=fixture.station.clock(),
                         capture_us=(self.rover.ms() - 60) * 1000, front=[1234, self.rover.ms() - 50])
                self.s.frames.append(f)
                await asyncio.sleep(.05)
        task = asyncio.create_task(pictures())
        self.addCleanup(task.cancel)
        await asyncio.sleep(.1)                         # no run starts before the eyes are ready

    async def test_the_way_by_lot_only_when_asked_for_and_only_by_firmware_that_can(self):
        await self.see()
        said, real = [], self.s.write
        self.s.write = lambda obj: (said.append(obj) if obj.get("type") == "roam_start" else None, real(obj))
        for i, (can, asked, got) in enumerate(((1, None, 0), (1, "25", 25), (1, "50", 50), (1, "99", 0), (1, "-5", 0), (1, "x", 0), (None, "25", 0))):
            self.s.hello.pop("pick", None)
            if can:
                self.s.hello["pick"] = can
            await asyncio.sleep(.1)
            self.assertEqual(self.head["X-Roam-Pick"], "0" if can else "")      # the page shows it only then, and off
            await self.running(token=str(i) * 36, **({"pick": asked} if asked else {}))
            self.assertEqual((self.rover.g.pick(), said[-1]["pick"], self.head["X-Roam-Pick"]), (got, got, str(got) if can else ""))
            self.assertEqual(await self.post("stop"), 200)
            await self.ends(.5)
            await asyncio.sleep(.6)

    async def test_pictures_reach_the_rover_only_during_a_run(self):
        await self.see()
        await asyncio.sleep(.3)
        self.assertNotIn("EYE", self.rover.ops)
        await self.running()
        await asyncio.sleep(1)
        self.assertGreater(self.rover.ops["EYE"], 5)
        self.assertEqual(self.s.eyes.laser, 1234)           # of the same moment as the picture
        self.assertEqual([self.rover.g.eye(i) for i in range(3)], [2400, 1100, 300])
        self.assertEqual(await self.post("stop"), 200)
        await asyncio.sleep(.2)
        n = self.rover.ops["EYE"]
        await asyncio.sleep(.5)
        self.assertEqual((self.rover.ops["EYE"], self.mode()), (n, "WEB_BENCH"))

    async def test_pictures_do_not_keep_a_run_going(self):
        await self.see()
        await self.running()
        self.looks = False
        self.assertLess(await self.ends(6), 2)
        self.assertEqual(self.rover.g.roam_why(), b"stop")

    async def test_it_drives_on_without_a_judged_picture(self):
        await self.see(free=None)
        await self.running()
        await asyncio.sleep(1)
        self.assertNotIn("EYE", self.rover.ops)
        self.assertEqual(self.mode(), "ROAM")
        self.assertLess(await self.ends(9), 7)          # but not for long: the laser does not see table legs

    async def test_a_picture_it_cannot_judge_means_no_way_ahead(self):
        await self.see()
        await self.running()
        await asyncio.sleep(.6)
        self.assertEqual(self.rover.g.eye(1), 1100)
        self.s.eyes.free = []
        await asyncio.sleep(.3)
        self.assertEqual(self.rover.g.eye(1), 1100)     # one bad picture says nothing
        await asyncio.sleep(.6)
        self.assertEqual([self.rover.g.eye(i) for i in range(3)], [0, 0, 0])
        self.assertEqual(self.mode(), "ROAM")
        self.s.eyes.free = [2.4, 1.1, .35]              # it backed off and sees again
        await asyncio.sleep(.3)
        self.assertEqual(self.rover.g.eye(1), 1100)

    async def test_a_covered_camera_backs_off_and_still_ends_the_run(self):
        await self.see(free=[])
        t0 = time.monotonic()
        await self.running()
        while self.rover.g.eye(1):                      # -1: nothing said yet
            self.assertLess(time.monotonic() - t0, 3)
            await asyncio.sleep(.005)
        await asyncio.sleep(.05)
        while (move := self.rover.g.active()) == b"STOP":
            self.assertLess(time.monotonic() - t0, 5)
            await asyncio.sleep(.005)
        self.assertIn(move, (b"B", b"BL", b"BR"))       # its next move is away from what it cannot judge
        self.assertLess(await self.ends(9), 8)          # no later than without any answer
        self.assertEqual(self.s.roam_over, "no_eyes")

    async def test_no_run_without_the_cameras_help(self):
        await self.see(tried=time.monotonic() + 60)     # it is not started for now
        await asyncio.sleep(.2)
        self.assertEqual(self.head["X-Roam"], "no_eyes")
        self.assertEqual((await self.press()).headers["X-Refused"], "no_eyes")
        self.assertNotIn("ROAM", self.rover.ops)

    async def test_answers_too_old_for_the_car_do_not_count(self):
        await self.see(wait=1)
        await self.running()
        self.assertLess(await self.ends(9), 8.5)
        self.assertEqual(self.rover.g.roam_why(), b"link_timeout")
        self.s.roam_why = "link_timeout"                # the car says so in its next status
        await asyncio.sleep(.2)
        self.assertEqual(self.head["X-Roam-Why"], "no_eyes")

    async def test_a_run_ends_when_the_eyes_die(self):
        await self.see()
        await asyncio.sleep(.1)
        await self.running()
        vars(self.s.eyes).update(ready=False, tried=time.monotonic() + 60)
        self.assertLess(await self.ends(6), 4)
        self.assertIsNone(self.s.roam)
        self.s.eyes.ready = True
        await asyncio.sleep(.5)
        self.assertEqual(self.mode(), "WEB_BENCH")      # and it does not go on by itself

    async def test_refusals(self):
        self.usb = 1
        await asyncio.sleep(.1)
        self.assertEqual(self.head["X-Roam"], "on_usb")
        self.assertEqual((await self.press()).headers["X-Refused"], "on_usb")
        self.usb = 0
        await asyncio.sleep(.1)
        self.s.hello.pop("roam")                        # older firmware
        self.assertEqual((await self.press("c" * 36)).headers["X-Refused"], "no_roam")
        self.s.hello["roam"] = 1
        self.head = dict(self.head, **{"X-Arm": "99"})
        self.assertEqual((await self.press("d" * 36)).headers["X-Refused"], "expired_request")
        self.assertNotIn("ROAM", self.rover.ops)
        self.assertEqual(self.mode(), "WEB_BENCH")
