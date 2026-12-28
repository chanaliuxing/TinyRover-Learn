"""The question "what do you see" through the real console with a simulated rover. Loopback only, no model."""
import asyncio
import contextlib
import json
import socket
import time
from unittest import mock

import ask_look
import mac_preview
import test_mac_controls as fixture
from aiohttp import ClientSession
from ask_look import AskLook, words
from spotter import OLD_MS

LEGS = ["person", .8, 20, 0, 80, 150]          # left; feet well inside the picture


class FakeSpotter:
    ready, tried, wait, found, starts = True, -60, 0, [LEGS], 0

    async def start(self):
        self.starts += 1
        self.tried, self.ready = time.monotonic(), True

    async def ask(self, jpeg):
        self.jpeg = jpeg
        await asyncio.sleep(self.wait)
        return self.found


class Asking(fixture.DriveFixture):
    dual = True

    async def asyncSetUp(self):
        await super().asyncSetUp()
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port = free.getsockname()[1]
        self.spotter = FakeSpotter()
        self.look = AskLook(self.s, self.spotter, fixture.station.clock, self.port)
        self.job = asyncio.create_task(self.look.serve())
        self.http = ClientSession()
        self.addAsyncCleanup(self.http.close)
        self.addAsyncCleanup(self.over)
        for _ in range(100):
            with contextlib.suppress(OSError):
                (await asyncio.open_connection("127.0.0.1", self.port))[1].close()
                break
            await asyncio.sleep(.01)

    async def over(self):
        self.job.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self.job

    async def put(self, body, **headers):
        async with self.http.post(f"http://127.0.0.1:{self.port}/ask", data=body, headers=headers) as r:
            return r.status, await r.json() if r.status == 200 else None

    async def see(self, **more):
        status, got = await self.put(json.dumps(dict(v=1, id="q1", intent="what_do_you_see", age_ms=200,
                                                     source="rover-voice", **more)))
        self.assertEqual(status, 200)
        return got

    async def test_a_person_on_the_left_from_the_newest_picture(self):
        got = await self.see()
        self.assertEqual((got["id"], got["ok"], got["things"][0]["name"], got["things"][0]["side"]),
                         ("q1", True, "person", "left"))
        self.assertGreater(got["things"][0]["metres"], 0)
        self.assertLess(got["age_ms"], OLD_MS)
        self.assertEqual(self.spotter.jpeg, self.jpeg)
        self.assertEqual(set(got["things"][0]), {"name", "side", "metres"})

    async def test_seeing_nothing_is_not_the_same_as_not_seeing(self):
        self.spotter.found = []
        self.assertEqual(((got := await self.see())["ok"], got["things"], words(got)), (True, [], "没看到东西"))
        self.spotter.found = None
        got = await self.see()
        self.assertEqual((got["ok"], got["reason"]), (False, "no_picture"))
        self.assertIn("看不清", words(got))

    async def test_an_old_picture_is_no_answer_and_a_new_one_is_waited_for(self):
        self.s.frames[-1]["ingress_ns"] -= 3_000_000_000
        self.assertEqual((await self.see())["reason"], "no_picture")
        self.s.frames[-1]["ingress_ns"] -= 3_000_000_000
        asked = asyncio.create_task(self.see())
        await asyncio.sleep(.2)
        await self.frame("STOP")
        self.assertTrue((await asked)["ok"])

    async def test_a_picture_that_was_held_up_on_the_way_is_old(self):
        self.s.frames[-1]["age_upper_ns"] = 5_000_000_000
        self.assertEqual((await self.see())["reason"], "no_picture")
        del self.s.frames[-1]["age_upper_ns"]           # clocks not matched yet: age not known
        self.assertEqual((await self.see())["reason"], "no_picture")
        self.s.frames[-1].update(age_upper_ns=900_000_000, ingress_ns=fixture.station.clock())
        self.assertGreaterEqual((await self.see())["age_ms"], 900)

    async def test_the_laser_of_the_same_moment_counts(self):
        self.spotter.found = [["person", .8, 150, 0, 170, 100]]         # straight on, feet far away
        self.s.frames[-1].update(front=[300, self.seq * 60])
        self.assertEqual((await self.see())["things"][0]["metres"], .3)

    async def test_a_drive_that_starts_meanwhile_or_a_picture_from_a_drive_is_no_answer(self):
        self.spotter.wait = .3
        asked = asyncio.create_task(self.see())
        await asyncio.sleep(.15)
        self.assertTrue(self.look.busy)
        self.s.nonstop = object()
        self.assertEqual((await asked)["reason"], "moving")
        self.s.nonstop = None
        self.s.frames[-1].update(active="F", ingress_ns=fixture.station.clock())
        self.assertEqual((await self.see())["reason"], "no_picture")

    async def test_only_this_computer_can_ask(self):
        runner = await AskLook(self.s, self.spotter, fixture.station.clock, 0).open()
        self.assertEqual([a[0] for a in runner.addresses], ["127.0.0.1"])
        await runner.cleanup()

    async def test_the_console_starts_with_it_and_outlives_it(self):
        async def broken(_):
            raise OSError(28, "disk full")
        made = []
        class Kept(mac_preview.Watch):
            def __init__(self, *a):
                super().__init__(*a)
                made.append(self)
        with mock.patch.object(mac_preview, "base", fixture.Path(self.tmp.name)), \
                mock.patch.object(mac_preview, "Watch", Kept), mock.patch.object(ask_look.AskLook, "serve", broken):
            job = asyncio.create_task(mac_preview.run(b"fixture-only", "127.0.0.1", 0, 0, manual=True,
                                                      look=("/nonexistent", "/nonexistent")))
            await asyncio.sleep(.5)
            self.assertTrue(made[0].look.done())
            self.assertIsInstance(made[0].look.exception(), OSError)
            self.assertFalse(job.done())
            job.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await job

    async def test_a_picture_of_an_earlier_link_is_no_answer(self):
        self.s.frames[-1]["session"] = 8
        self.assertEqual((await self.see())["reason"], "no_picture")

    async def test_asking_wakes_the_pictures_of_a_resting_rover(self):
        now = fixture.station.clock()
        self.s.used_at = self.s.view_at = self.s.live_at = self.s.eco_at = now - 400_000_000_000
        self.assertEqual(self.s.video_period(now), 65535)
        await self.see()
        self.assertLess(self.s.video_period(fixture.station.clock()), 1001)

    async def test_while_it_drives_no_picture_is_looked_at(self):
        self.spotter.jpeg = None
        for name in ("roam", "nonstop", "bench_hold"):
            before = getattr(self.s, name)
            setattr(self.s, name, object())
            try:
                self.assertEqual(self.look.driving(), True)
                self.assertEqual((await self.look.reply(dict(v=1, id="q", intent="what_do_you_see")))["reason"], "moving")
            finally:
                setattr(self.s, name, before)
        self.s.last = dict(self.s.last, active="F")
        self.assertEqual((await self.see())["reason"], "moving")
        self.assertIsNone(self.spotter.jpeg)

    async def test_come_and_stop_are_refused_and_nothing_reaches_the_car(self):
        sent, real = [], self.s.send
        async def send(what, *a, **k):
            sent.append(what)
            return await real(what, *a, **k)
        self.s.send = send
        for intent, why in (("come", "refused:not_connected"), ("stop", "refused:not_connected"), ("dance", "unknown")):
            status, got = await self.put(json.dumps(dict(v=1, id="c", intent=intent, session="s", age_ms=0)))
            self.assertEqual((status, got["ok"], got["reason"], got["things"]), (200, False, why, []))
        await self.see()
        self.assertEqual([w for w in sent if w != "HB"], [])
        self.assertIsNone(self.s.roam)

    async def test_browsers_other_names_and_nonsense_are_turned_away(self):
        good = json.dumps(dict(v=1, id="q", intent="what_do_you_see"))
        self.assertEqual((await self.put(good, Origin="http://127.0.0.1:18788"))[0], 403)
        self.assertEqual((await self.put(good, Origin="null"))[0], 403)
        self.assertEqual((await self.put(good, Host="evil.example"))[0], 403)
        for bad in ("", "[]", "{", '{"v":1}', '{"id":7}', json.dumps(dict(id="x" * 65)), "[" * 1500, b"\xff\xfe"):
            self.assertEqual((await self.put(bad))[0], 400, bad)
        self.assertEqual((await self.put("x" * 5000))[0], 413)
        self.assertTrue((await self.see())["ok"])

    async def test_one_question_at_a_time_and_within_two_seconds(self):
        self.spotter.wait = 1
        self.s.frames[-1]["ingress_ns"] -= 600_000_000
        t0 = time.monotonic()
        both = await asyncio.gather(self.see(), self.see())
        self.assertEqual(sorted(g.get("reason", "") for g in both), ["busy", "no_picture"])     # by then the picture is too old
        self.assertLess(time.monotonic() - t0, 2)

    async def test_the_detector_starts_again_but_not_while_driving(self):
        self.spotter.ready = False
        self.assertEqual((await self.see())["reason"], "not_ready")
        self.s.nonstop = object()
        await asyncio.sleep(.7)
        self.assertEqual(self.spotter.starts, 0)
        self.s.nonstop = None
        await asyncio.sleep(.7)
        self.assertEqual(self.spotter.starts, 1)

    async def test_a_taken_port_or_a_broken_detector_leaves_the_console_alone(self):
        second = AskLook(self.s, FakeSpotter(), fixture.station.clock, self.port)
        job = asyncio.create_task(second.serve())
        async def broken():
            raise FileNotFoundError
        self.spotter.ready, self.spotter.start = False, broken
        with mock.patch("builtins.print", side_effect=OSError(28, "disk full")):
            await asyncio.sleep(.8)
        self.assertFalse(job.done() or self.job.done())
        self.assertEqual((await self.client.get("/pad")).status, 200)
        job.cancel()


if __name__ == "__main__":
    fixture.unittest.main()
