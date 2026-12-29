"""The Deck's own page (Home) against the rover's own Gate: who may ask, one touch starts, and everything that stops it. Loopback only."""
import asyncio
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

from aiohttp import CookieJar, web
from aiohttp.test_utils import TestClient, TestServer

import test_nonstop as nonstop
import test_roam_console as roam
from real_gate import RealRover
from test_mac_controls import station
from web_login import Login

WORD, PROOF = "only-for-this-test", "p" * 64


class HomePage(nonstop.Nonstop):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        proof = Path(self.tmp.name) / "proof"
        proof.write_text(PROOF)
        self.s.home_proof, self.s.login = proof, Login(Path(self.tmp.name) / "web-login.json")
        await self.s.login.set(WORD)
        app = web.Application()         # as run() lays it out with --home-proof
        app.router.add_get("/{path:.*}", self.s.on_the_deck)
        for path in ("/look", "/drive", "/resume", "/bench", "/login"):
            app.router.add_post(path, self.s.on_the_deck)
        app.router.add_post("/pause", self.s.pause)
        self.deck = TestClient(TestServer(app), cookie_jar=CookieJar(unsafe=True))
        await self.deck.start_server()
        self.addAsyncCleanup(self.deck.close)
        web_page, here = self.client.port, self.s.here          # the web page's own server stands for the one in the home network
        self.s.preview = self.deck.port
        self.s.here = lambda req: here(req) or req.host == f"127.0.0.1:{web_page}"
        self.shown, self.view, self.mine = True, {}, {"X-Home": PROOF, "X-Rover": "pause"}
        task = asyncio.create_task(self.lit())
        self.addCleanup(task.cancel)
        await asyncio.sleep(.4)

    async def lit(self):
        while True:
            if self.shown:
                self.view = await self.look()
            await asyncio.sleep(.3)

    async def look(self, age=0):
        return await (await self.deck.post(f"/look?age={age}", headers=self.mine)).json()

    async def tap(self, view=None, token=None, headers=None):
        view = view or await self.look()
        return await self.deck.post("/drive", params={"token": token or str(uuid.uuid4()), **{k: view[k] for k in ("stamp", "session", "arm")}},
                                    headers=self.mine if headers is None else headers)

    async def driving(self):
        r = await self.tap()
        self.assertEqual(r.status, 200, r.headers.get("X-Refused"))
        await asyncio.sleep(.4)
        self.assertEqual((self.mode(), self.head["X-Nonstop"], self.head["X-Roam-Other"]), ("ROAM", "1", "0" if self.s.nonstop.tab is None else "1"))

    async def pause(self):
        return await self.deck.post("/pause", headers={"X-Rover": "pause"})

    async def test_nobody_but_home_without_the_password(self):
        for headers in ({}, {"X-Home": "q" * 64}, {"X-Home": ""}, {"X-Rover": "pause"}, {"X-Home": "\u00e9"}):
            for method, path in (("GET", "/"), ("GET", "/state"), ("GET", "/pad"), ("GET", "/frame"), ("POST", "/bench?op=roam"),
                                 ("POST", "/look"), ("POST", "/drive"), ("POST", "/resume"), ("POST", "/share")):
                r = await self.deck.request(method, path, headers=headers)
                self.assertIn(r.status, (200,) if path == "/" else (401, 405), (headers, path))
                text = await r.text()
                self.assertNotIn(self.s.ui, text)
                self.assertNotIn("battery", text)
        self.assertEqual((await self.tap(headers={})).status, 401)
        self.assertEqual((await self.deck.post("/drive", headers={**self.mine, "Host": "evil.test"})).status, 403)
        self.s.home_proof.write_text("")
        self.assertEqual((await self.tap(self.view, headers={"X-Home": ""})).status, 401)       # an empty file proves nothing
        self.s.home_proof.unlink()
        self.assertEqual((await self.deck.get("/state", headers=self.mine)).status, 401)
        self.assertEqual((await self.pause()).status, 200)      # the stop asks for nothing
        self.shown = False
        origin = {"Origin": f"http://127.0.0.1:{self.deck.port}"}
        r = await self.deck.post("/login", data={"password": WORD}, headers=origin, allow_redirects=False)
        self.assertEqual(r.status, 303)
        page = await (await self.deck.get("/")).text()
        self.assertIn(self.s.ui, page)
        self.assertNotIn("id=share", page)                      # the password is made on the Deck's screen only
        self.assertEqual(self.mode(), "WEB_BENCH")

    async def test_one_touch_goes_on_and_ends_when_the_page_goes(self):
        await self.driving()
        await asyncio.sleep(3.6)
        self.assertEqual((self.mode(), self.view["by_home"], self.view["nonstop"], self.view["no_start"]), ("ROAM", True, True, "busy"))
        self.shown, seen = False, time.monotonic()              # screen off, another page, Home gone
        await self.look()
        seen = time.monotonic()
        await self.ends(3)                                      # the web page still looks: it does not keep this one going
        took = time.monotonic() - seen
        print(f"\nHome's page gone: stops after {took:.2f} s")
        self.assertLess(took, 1.65)
        self.shown = True
        await self.ended("page_gone", 1)
        self.assertEqual((self.view["over"], self.view["by_home"], self.view["no_start"]), ("page_gone", False, ""))

    async def test_a_page_that_home_has_not_drawn_for_a_while_counts_from_then(self):
        await self.driving()
        self.shown = False
        await asyncio.sleep(.5)                                 # the last true look
        seen = time.monotonic()
        polled = self.s.pad_polled
        await self.look(age=1400)                               # only Home's thread still lives
        self.assertEqual(self.s.pad_polled, polled)
        self.assertLess(await self.ends(3), 1.6)
        self.assertLess(time.monotonic() - seen, 1.6)

    async def test_gone_between_two_runs(self):
        await self.driving()
        self.rover.g.halt(self.rover.ms())
        await asyncio.sleep(.3)
        self.shown = False
        await self.ended("page_gone")

    async def test_the_stops(self):
        for name in ("home", "web", "talk"):
            await self.driving()
            t0 = time.monotonic()
            if name == "home":
                job = asyncio.create_task(self.pause())
            elif name == "web":
                job = asyncio.create_task(self.post("stop"))
            else:                                               # the run-file is gone: Talk, heat
                self.s.run_file = Path(self.tmp.name) / "run"
                job = asyncio.create_task(self.s.follow_run_file())
            await self.ends(1)
            took = time.monotonic() - t0
            print(f"\nstop by {name}: {took:.2f} s")
            self.assertLess(took, .4)
            await asyncio.sleep(.4)
            if name == "talk":
                self.assertEqual((await self.tap()).headers["X-Refused"], "paused")
                self.s.run_file.touch()
            else:
                await job
            self.assertIsNone(self.s.nonstop)
            self.assertEqual((await self.deck.post("/resume", headers=self.mine)).status, 200)
            self.assertFalse(await self.again(5))               # nothing drives on by itself
            job.cancel()
            self.s.run_file = None

    async def test_home_stops_a_run_of_the_web_page_and_does_not_keep_it_going(self):
        await self.running(on="1", tab="0123abcd")
        self.view = await self.look()
        self.assertEqual((self.view["nonstop"], self.view["by_home"], self.view["no_start"]), (True, False, "busy"))
        self.assertEqual((await self.tap()).headers["X-Refused"], "busy")
        self.looks = False                                      # the web page is closed, Home's stays
        self.assertLess(await self.ends(3), 1.8)
        await self.ended("page_gone")

    async def test_an_old_a_second_and_a_blind_request_start_nothing(self):
        view, token = await self.look(), str(uuid.uuid4())
        await asyncio.sleep(.25)
        refused = lambda r: (r.status, r.headers.get("X-Refused"))
        self.assertEqual(refused(await self.tap(view)), (409, "expired_request"))
        view = await self.look()
        await self.pause()                                      # the page was left between the look and the start
        await self.deck.post("/resume", headers=self.mine)
        self.s.paused_at = int(view["stamp"])
        self.assertEqual(refused(await self.tap(view)), (409, "expired_request"))
        self.assertEqual(refused(await self.tap(token="short")), (409, "expired_request"))
        self.shown = False
        await asyncio.sleep(1.1)
        state = await (await self.deck.get("/state", headers=self.mine)).json()
        self.assertEqual(refused(await self.tap(state)), (409, "page_gone"))
        self.shown = True
        self.assertEqual((await self.tap(token=token)).status, 200)
        await self.pause()
        await self.deck.post("/resume", headers=self.mine)
        await asyncio.sleep(.4)
        self.assertEqual(refused(await self.tap(token=token)), (409, "expired_request"))
        self.assertEqual(self.mode(), "WEB_BENCH")

    async def held(self, word):
        """Home's side: its word in `home`, and no run-file while there is one."""
        run = Path(self.tmp.name) / "run"
        (run.with_name("home")).write_text(word)
        run.unlink(missing_ok=True) if word else run.touch()

    async def ready_again(self, limit):
        t0 = time.monotonic()
        while self.head.get("X-Roam") != "ready" or self.view.get("no_start"):
            self.assertLess(time.monotonic() - t0, limit, (dict(self.head), self.view))
            await asyncio.sleep(.02)
        return time.monotonic() - t0

    async def rover_restarts(self):
        """Its link breaks and comes back as a new one."""
        import json
        await self.video.close()
        await self.ws.close()
        await asyncio.sleep(.5)
        self.epoch, self.video = "FEDCBA9876543210", None
        self.ws = await self.client.ws_connect("/rover")
        await self.ws.send_bytes(station.sign(self.s.key, json.dumps(dict(type="hello", device="SIM", v=1, video_hint=1, video_channel=1, roam=1,
                                                                          step=300, session=9, epoch=self.epoch)).encode() + b"\n"))
        self.rover = RealRover(self, one_way=.004)
        for job in (self.rover.receive(), self.rover.apply(), self.rover.safety()):
            task = asyncio.create_task(job)
            self.addCleanup(task.cancel)
        await asyncio.sleep(.3)
        self.video, self.seq = await self.client.ws_connect("/video"), 0
        await self.frame("STOP")

    async def test_the_reason_is_told_and_the_buttons_come_back_by_themselves(self):
        self.s.run_file = Path(self.tmp.name) / "run"
        await self.held("")
        task = asyncio.create_task(self.s.follow_run_file())
        self.addCleanup(task.cancel)
        for word, told in (("talk", "talk"), ("rover-answer", "talk"), ("hot", "hot"), ("starting", "home")):
            await self.held(word)
            await asyncio.sleep(.4)
            self.assertEqual((self.head["X-Roam"], self.head["X-Paused"], self.view["why"], self.view["locked"]), ("paused", told, told, False))
            await self.held("")
            print(f"\n{word} is over: buttons back after {await self.ready_again(1):.2f} s")
            self.assertEqual(self.head["X-Paused"], "")
        # The rover starts anew while Talk still speaks.
        await self.driving()
        await self.held("talk")
        await self.ends(1)
        await self.rover_restarts()
        await asyncio.sleep(.5)
        self.assertEqual((self.view["why"], self.view["connected"], self.view["moving"]), ("talk", True, False))
        await self.held("")
        print(f"\ntalk is over, the rover had restarted: buttons back after {await self.ready_again(2):.2f} s")
        self.assertFalse(await self.again(2))
        # A stop that the rover never confirmed.
        self.s.run_file = None
        self.s.at_rest, real = lambda now=None: False, self.s.at_rest
        self.assertEqual((await self.pause()).status, 503)
        await asyncio.sleep(.4)
        self.assertEqual((self.head["X-Paused"], self.view["why"], self.view["locked"], self.view["moving"]), ("lock", "lock", True, True))
        self.s.at_rest = real
        await asyncio.sleep(.4)
        self.assertEqual((self.view["locked"], self.view["connected"], self.view["moving"]), (True, True, False))   # what Home waits for
        self.assertEqual((await self.deck.post("/resume", headers=self.mine)).status, 200)
        await self.ready_again(1)
        self.assertEqual(self.mode(), "WEB_BENCH")

    async def test_the_reasons(self):
        self.usb = 1
        await asyncio.sleep(.1)
        self.assertEqual(((await self.look())["no_start"], (await self.tap()).headers["X-Refused"]), ("on_usb", "on_usb"))
        self.usb, self.level = 0, 20
        await asyncio.sleep(.1)
        self.assertEqual(((await self.look())["no_start"], (await self.tap()).headers["X-Refused"]), ("low_battery", "low_battery"))
        self.level = 80
        self.s.hello["roam"] = 2
        self.s.eyes = roam.FakeEyes()
        await asyncio.sleep(.1)
        self.assertEqual(((await self.look())["no_start"], (await self.tap()).headers["X-Refused"]), ("no_eyes", "no_eyes"))

    async def test_what_was_learned_meanwhile_is_used_once_nobody_drives(self):
        class Eyes:
            folder, tried, stops, ready = Path(self.tmp.name), 5, 0, True
            def stop(self): self.stops += 1
        self.s.eyes, file = Eyes(), Path(self.tmp.name) / "current.json"
        task = asyncio.create_task(self.s.follow_learned())
        self.addCleanup(task.cancel)
        await asyncio.sleep(.1)
        self.s.roam, _ = SimpleNamespace(tab=None, pick=0), file.touch()
        self.s.keep_roam = lambda now: asyncio.sleep(0)
        await asyncio.sleep(2.2)
        self.assertEqual(self.s.eyes.stops, 0)
        self.s.roam = None
        await asyncio.sleep(2.2)
        self.assertEqual((self.s.eyes.stops, self.s.eyes.tried), (1, -60))
        await asyncio.sleep(2.2)
        self.assertEqual(self.s.eyes.stops, 1)


    async def test_web_poll_cannot_renew_home_and_web_stop_cancels_a_pending_tap(self):
        await self.driving()
        self.shown = False
        await asyncio.sleep(.1)
        last = self.s.pad_polled
        await self.client.get("/pad?tab=home")
        self.assertEqual(self.s.pad_polled, last)
        self.assertEqual(await self.post("stop"), 200)
        await self.ends(1)
        await asyncio.sleep(.4)
        view = await self.look()
        self.assertEqual(await self.post("stop"), 200)
        self.assertEqual((await self.tap(view)).headers["X-Refused"], "expired_request")
        self.assertFalse(await self.again(1))


for name in [n for n in dir(nonstop.Nonstop) if n.startswith("test_")]:
    setattr(HomePage, name, None)           # run once, in their own files

if __name__ == "__main__":
    import unittest
    unittest.main()
