"""The page's move to another computer: asked once, answered by the rover, never while it drives. Loopback only."""
import asyncio
import unittest

import test_mac_controls as fixture


class MoveHost(fixture.DriveFixture):
    dual, hello_extra = True, dict(roam=2, other="10.0.0.11")

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.answer, self.asked = "accepted", []
        job = asyncio.create_task(self.rover())
        watch = asyncio.create_task(self.s.watchdog())
        for t in (job, watch):
            self.addCleanup(t.cancel)
        await asyncio.sleep(.5)
        self.head = (await self.client.get("/pad?sight=1")).headers

    async def rover(self):
        n = 0
        while True:
            cmd = (await self.ws.receive_bytes())[32:].decode().split()
            n += 1
            if cmd[2] == "HB":
                await self.pad_ack(cmd, ms=n)
            elif cmd[2] == "HOST":
                self.asked.append(cmd)
                if self.answer:
                    await self.emit(type="ack", serial=int(cmd[1]), seq=int(cmd[3]), id=1, rx_us=1, result=self.answer)

    async def press(self, host, token="a" * 36):
        h = (await self.client.get("/pad?sight=1")).headers
        q = dict(op="host", token=token, a="STOP", host=host, stamp=h["X-Stamp"], session=h["X-Session"], arm=h["X-Arm"])
        r = await self.client.post("/bench", params=q, headers=self.headers)
        return r.status, r.headers.get("X-Refused")

    async def test_the_address_reaches_the_rover_once(self):
        self.assertEqual(self.head["X-Other-Host"], "10.0.0.11")
        self.assertEqual(await self.press("10.0.0.11"), (200, None))
        self.assertEqual(await self.press("10.0.0.11"), (409, "expired_request"))
        self.assertEqual([c[3:7] for c in self.asked], [[self.asked[0][3], "7", "STOP", str(0x0a00000b)]])

    async def test_a_no_or_silence_is_told(self):
        self.answer = "busy"
        self.assertEqual(await self.press("10.0.0.11"), (409, "busy"))
        self.answer = None
        self.assertEqual(await self.press("10.0.0.11", "b" * 36), (409, "no_answer"))

    async def test_nonsense_old_firmware_and_a_pressed_button_send_nothing(self):
        self.assertEqual(await self.press("deck.local"), (409, "invalid"))
        self.s.bench_hold = object()
        self.assertEqual(await self.s.move("10.0.0.11", fixture.station.clock()), "busy")
        self.s.bench_hold = None
        del self.s.hello["other"]
        self.assertEqual(await self.press("10.0.0.11", "c" * 36), (409, "no_move"))
        self.assertEqual(self.asked, [])


class PadClock(fixture.DriveFixture):
    dual, hello_extra = True, dict(roam=1, other="10.0.0.11")

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.sent = []
        async def send(op, *args, **kw):
            self.sent.append((op, kw.get("ttl")))
        self.s.send = send
        self.s.rest_at = fixture.station.clock() - 300_000_000
        self.s.frames[-1]["vbus"] = 0

    def pad(self, mode="WEB_BENCH", **fields):
        s, now = self.s, fixture.station.clock()
        serial = s.pad_serial + 1
        s.acks[serial] = now
        pad = dict(arm=7, active="STOP", mode=mode, imu_ok=1, hit=0, tilt=0, locked=0, **fields)
        s.on_ack(dict(serial=serial, result="hb", rx_us=1, pad=pad), now)
        self.assertIs(s.last, pad)
        s.pad_polled = now
        return now

    async def test_missing_or_malformed_time_cannot_start_or_move(self):
        self.pad(ms=60)
        for fields in ({}, dict(ms=None), dict(ms=True), dict(ms=2.0), dict(ms=-1), dict(ms=2**32)):
            now = self.pad(**fields)
            self.assertEqual(await self.s.move("10.0.0.11", now), "control_pending")
            self.assertEqual(await self.s.start_roam(5000, now), "control_pending")
            self.assertIsNone(self.s.moving_house)
            self.assertIsNone(self.s.roam)
        self.assertEqual(self.sent, [])
        self.assertEqual(await self.post("stop"), 200)
        self.assertIn(("STOP", None), self.sent)

    async def test_wrap_and_invalid_renewal(self):
        self.assertIsNone(await self.s.start_nonstop(self.pad(ms=0xffffffff)))
        self.s.roam.sent -= 250_000_000
        await self.s.keep_roam(self.pad("ROAM", ms=0))
        self.s.roam.sent -= 250_000_000
        await self.s.keep_roam(self.pad("ROAM"))
        self.assertEqual(self.sent, [("ROAM", 0xffffffff), ("ROAM", 0), ("STOP", None)])
        self.assertIsNone(self.s.roam)
        self.assertIsNone(self.s.nonstop)


if __name__ == "__main__":
    unittest.main()
