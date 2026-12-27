"""The console's "drive by itself" button against the rover's own Gate. Loopback only."""
import asyncio
import time

import test_mac_controls as fixture
from real_gate import RealRover


class RoamConsole(fixture.DriveFixture):
    dual, hello_extra = True, dict(roam=1, roam_v=2, roam_profile=1, step=300)

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.rover = RealRover(self, one_way=.004)
        self.looks, self.usb = True, 0
        for job in (self.s.watchdog(), self.rover.receive(), self.rover.apply(), self.rover.safety(),
                    self.sense(), self.page()):
            task = asyncio.create_task(job)
            self.addCleanup(task.cancel)
        await asyncio.sleep(.6)

    async def pad_ack(self, cmd, **changes):
        changes.setdefault("ms", RealRover.ms())
        await super().pad_ack(cmd, **changes)

    async def sense(self):
        offset = 0
        while True:
            # Synthetic moving targets. During the initial stop both must stay still.
            if self.rover.g.number():
                offset = min(offset + 5, 1250)  # coast, too
            t = self.rover.ms()
            self.rover.g.range(2900-offset, 650+offset, t)
            self.ranges = dict(front=[2900-offset,t], rear=[650+offset,t], front_status=0,rear_status=11)
            if self.s.frames:
                self.s.frames[-1].update(vbus=self.usb, ingress_ns=fixture.station.clock())
            await asyncio.sleep(.02)

    async def page(self):
        while True:
            if self.looks:
                self.head = (await self.client.get("/pad?sight=1&tab=abcd1234")).headers
            await asyncio.sleep(.04)

    async def press(self, token="a" * 36, **more):
        h = self.head
        q = dict(op="roam", token=token, a="AUTO", ms="120000", field="0", tab="abcd1234", clear="1", stamp=h["X-Stamp"],
                 session=h["X-Session"], arm=h["X-Arm"])
        q.update(more)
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

    async def test_runs_on_until_stop_and_never_again(self):
        await self.running()
        await asyncio.sleep(3.6)                        # longer than the rover's 3 s: it was renewed
        self.assertEqual(self.mode(), "ROAM", self.rover.g.roam_why())
        self.assertGreater(self.rover.g.number(), 0)
        self.assertGreater(self.rover.ops["ROAM"], 8)
        self.assertEqual(self.rover.commands[0], ("AUTO",120000))
        self.assertTrue(all(ms == 0 for _,ms in self.rover.commands[1:]))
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
        self.assertLess(await self.ends(6), 5)
        self.assertEqual(self.rover.g.roam_why(), b"stop")
        self.assertIsNone(self.s.roam)

    async def test_the_rover_ending_it_is_final(self):
        await self.running()
        self.rover.g.halt(self.rover.ms())              # as a touch or a knock does
        await asyncio.sleep(1)
        self.assertIsNone(self.s.roam)
        self.assertEqual(self.mode(), "WEB_BENCH")
        self.assertEqual(self.rover.g.active(), b"STOP")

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

    async def test_no_calibration_no_auto_and_no_legacy_start(self):
        self.s.hello["roam_profile"] = 0
        self.assertEqual((await self.press()).headers["X-Refused"], "uncalibrated")
        self.assertEqual((await self.press("b"*36, a="STOP")).status, 409)
        self.assertEqual((await self.press("c"*36, a="L", ms=10000)).status, 409)
        self.assertEqual((await self.press("d"*36, a="FL", ms=10000, field=1)).status, 409)
        self.assertEqual((await self.press("e"*36, clear=0)).status, 409)
        self.assertNotIn("ROAM", self.rover.ops)

    async def test_diagnostic_and_tail_receipt(self):
        self.s.hello["roam_profile"] = 0
        await self.running(a="FL",ms=10000)
        await self.ends(4)
        self.assertEqual(self.rover.g.roam_why(), b"test_complete")
        self.assertEqual((await self.press("f"*36)).status, 409)
        self.assertTrue(await asyncio.to_thread(self.s.capture.wait, 4))
        report = self.s.capture.summary
        self.assertTrue(report["stop_seen"],report)
        self.assertEqual(report["state"], "saved", report)
        self.assertGreater(report["powered_ms"], 500)
        self.assertEqual(report["usable"],0)
        self.assertIn("diagnostic",report["path"])

    async def test_simulation_cannot_become_field_and_no_parallel_record(self):
        bad = await self.press(field=1, site="A", battery="B1", surface="wood",origin="east")
        self.assertEqual(bad.headers["X-Refused"],"field_requires_rover")
        await self.running(token="b"*36,ms=30000)
        r = await self.client.post("/learning?op=start&role=train&group=A",headers=self.headers)
        self.assertEqual(r.status,409)
        self.assertEqual(await self.post("stop"), 200)

    async def test_stale_request_and_unrelated_tab_cannot_keep_alive(self):
        await self.running(ms=10000)
        self.looks=False
        for _ in range(35):
            await self.client.get("/pad?tab=ffffffff")
            await asyncio.sleep(.06)
        self.assertNotEqual(self.mode(),"ROAM")
        self.assertEqual(self.rover.g.roam_why(),b"stop")

    async def test_video_disconnect_sends_stop_and_quarantines(self):
        await self.running(ms=10000)
        await self.video.close()
        self.assertLess(await self.ends(.6),.5)
        self.assertEqual(self.rover.g.roam_why(), b"stop")
        self.assertTrue(await asyncio.to_thread(self.s.capture.wait,4))
        self.assertIn("video_lost", self.s.capture.summary["issues"])

    async def test_stop_invalidates_pending_browser_request(self):
        prior = self.head["X-Stamp"]
        self.assertEqual(await self.post("stop"),200)
        self.assertEqual((await self.press(stamp=prior)).headers["X-Refused"], "expired_request")
        self.assertNotIn("ROAM",self.rover.ops)
