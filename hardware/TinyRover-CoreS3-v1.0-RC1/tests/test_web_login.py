"""Opening the page from other devices: nothing without the password, one driver, anybody may stop. Loopback only."""
import asyncio
import socket
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import ClientConnectorError, ClientSession, CookieJar, web
from aiohttp.test_utils import TestClient, TestServer

import test_mac_controls as fixture
import test_roam_console as roam
from web_login import COOKIE, TRIES, Login

WORD = "only-for-this-test"


async def other_device(case):
    s = case.s
    s.login = Login(Path(case.tmp.name) / "web-login.json")
    app = web.Application()
    app.router.add_get("/{path:.*}", s.from_lan)
    for path in ("/login", "/bench", "/learning"):
        app.router.add_post(path, s.from_lan)
    c = TestClient(TestServer(app), cookie_jar=CookieJar(unsafe=True))
    await c.start_server()
    case.addAsyncCleanup(c.close)
    s.lan_host = f"127.0.0.1:{c.port}"
    return c, {"Origin": "http://" + s.lan_host}


async def enter(c, origin, word=WORD):
    return await c.post("/login", data=dict(password=word), headers=origin, allow_redirects=False)


class Lan(fixture.DriveFixture):
    dual = True

    async def test_nothing_without_the_password(self):
        c, origin = await other_device(self)
        self.assertIn("还没有设密码", await (await c.get("/")).text())
        self.assertEqual((await enter(c, origin, "")).status, 401)
        await self.s.login.set(WORD)
        page = await (await c.get("/")).text()
        self.assertIn("type=password", page)
        self.assertNotIn(self.s.ui, page)
        for path in ("/frame", "/pad?sight=1", "/learning", "/reviews", "/share"):
            self.assertEqual((await c.get(path)).status, 401, path)
        for path in ("/bench?op=stop", "/learning"):
            self.assertEqual((await c.post(path, headers={**origin, "X-Station": self.s.ui})).status, 401)
        self.assertEqual((await enter(c, {"Origin": "http://evil.test"})).status, 403)
        self.assertEqual((await c.get("/", headers={"Host": "evil.test"})).status, 403)
        self.assertEqual((await enter(c, origin, "wrong word")).status, 401)

        async def pieces(*parts):
            for part in parts:
                yield part
                await asyncio.sleep(.05)
        big = await c.post("/login", data=pieces(b"password=", b"x" * 4096), headers=origin)
        self.assertEqual(big.status, 413)
        r = await enter(c, origin)
        self.assertEqual(r.status, 303)
        for word in ("HttpOnly", "SameSite=Strict"):
            self.assertIn(word, r.headers["Set-Cookie"])
        page = await (await c.get("/")).text()
        self.assertIn(self.s.ui, page)
        self.assertNotIn("newPassword", page)                   # another device cannot change the password
        self.assertEqual((await c.get("/frame")).status, 200)
        drive = {**origin, "X-Station": self.s.ui}
        self.assertEqual((await c.post("/bench?op=stop", headers=drive)).status, 200)
        self.assertEqual((await c.post("/bench?op=stop", headers=origin)).status, 403)
        await self.s.login.set("another password")              # logs every device out
        self.assertEqual((await c.get("/frame")).status, 401)

    async def test_only_this_computer_sets_the_password(self):
        c, origin = await other_device(self)
        app = web.Application()
        app.router.add_get("/{path:.*}", self.s.dashboard)
        app.router.add_post("/share", self.s.share)
        async with TestClient(TestServer(app)) as here:
            self.s.preview = here.port
            mine = {"Origin": str(here.make_url("/")).rstrip("/"), "X-Station": self.s.ui}
            page = await (await here.get("/")).text()
            self.assertIn("http://" + self.s.lan_host, page)
            for head in ({}, {**mine, "Origin": "http://evil.test"}, {**mine, "X-Station": "no"}):
                self.assertEqual((await here.post("/share", data=WORD, headers=head)).status, 403)
            self.assertEqual((await here.post("/share", data="short", headers=mine)).status, 400)
            self.assertFalse(self.s.login.ready)
            self.assertEqual((await here.post("/share", data=WORD.encode(), headers=mine)).status, 204)

            async def slow():
                yield WORD[:9].encode()
                await asyncio.sleep(.05)
                yield WORD[9:].encode()
            self.assertEqual((await here.post("/share", data=slow(), headers=mine)).status, 204)
        file = self.s.login.path
        self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
        self.assertNotIn(WORD, file.read_text())
        self.assertEqual((await enter(c, origin)).status, 303)


class Guessing(unittest.IsolatedAsyncioTestCase):
    async def test_guessing_is_slow_and_cookies_cannot_be_made(self):
        with tempfile.TemporaryDirectory() as d:
            a = Login(Path(d) / "x.json")
            self.assertFalse(a.valid("99999999999."))
            await a.set(WORD)
            got = await asyncio.gather(*(a.check("wrong", "1.2.3.4") for _ in range(TRIES + 3)))
            self.assertEqual(set(got), {None})
            self.assertEqual(a.failed["1.2.3.4"][0], TRIES)
            self.assertIsNone(await a.check(WORD, "1.2.3.4"))       # even the right one has to wait now
            cookie = await a.check(WORD, "1.2.3.5")                 # another device does not
            self.assertTrue(a.valid(cookie))
            self.assertTrue(Login(a.path).valid(cookie))            # still good after a restart
            until, _, mark = cookie.partition(".")
            for bad in (None, "", ".", until, f"{int(until) + 1}.{mark}", "²." + mark, "1." + mark, cookie + "0", "é"):
                self.assertFalse(a.valid(bad), bad)
            self.assertFalse(a.valid(a.cookie(int(time.time()) - 1)))
            now = time.monotonic()
            with patch("web_login.time.monotonic", return_value=now + 61):
                self.assertIsNone(await a.check("wrong", "1.2.3.4"))
                self.assertGreater(a.wait("1.2.3.4"), 50)           # one try, then wait again


class RunBelongsToItsPage(roam.RoamConsole):
    async def page(self):
        while True:
            for tab in self.tabs:
                self.head = (await self.client.get(f"/pad?sight=1&tab={tab}")).headers
            await asyncio.sleep(.04)

    async def asyncSetUp(self):
        self.tabs = ["aaaaaaaa", "bbbbbbbb"]
        await super().asyncSetUp()

    async def test_hidden_page_stops_only_its_own_run_and_old_requests_expire(self):
        await self.running(tab="aaaaaaaa")
        self.assertEqual(await self.post("leave", tab="bbbbbbbb"), 204)
        self.assertEqual(self.mode(), "ROAM")
        self.assertEqual(await self.post("leave", tab="aaaaaaaa"), 200)
        self.assertLess(await self.ends(.5), .4)
        await asyncio.sleep(.4)
        r = await self.press(tab="aaaaaaaa", token="b" * 36)
        self.assertEqual(r.headers.get("X-Refused"), "expired_request")
        self.assertEqual(self.mode(), "WEB_BENCH")

    async def test_a_run_ends_when_the_page_that_started_it_goes(self):
        await self.running(tab="aaaaaaaa")
        self.tabs = ["aaaaaaaa"]
        await asyncio.sleep(1.8)
        self.assertEqual(self.mode(), "ROAM")                       # a watcher may leave
        for tab, other in (("aaaaaaaa", "0"), ("bbbbbbbb", "1")):
            r = await self.client.get(f"/pad?sight=1&tab={tab}")
            self.assertEqual(r.headers["X-Roam-Other"], other)
        self.tabs = ["bbbbbbbb"]
        self.assertLess(await self.ends(6), 5)                      # the starter may not
        self.assertEqual(self.rover.g.roam_why(), b"stop")


class OtherProgramsOnThisComputer(unittest.IsolatedAsyncioTestCase):
    """The console as it starts. Another program here (Claude on the Deck) is kept off 127.0.0.0/8 by its sandbox, not off this
    computer's own address in the home network: there the page must ask even this computer for the password."""

    async def test_deck_loopback_requires_login_in_the_actual_server(self):
        """Use the production route registration, with only ephemeral loopback listeners."""
        import mac_preview
        with tempfile.TemporaryDirectory() as t, patch.object(mac_preview, "base", Path(t)):
            secret = Path(t) / "proof"
            secret.write_text("c" * 64)
            await Login(Path(t) / "web-login.json").set(WORD)
            sites = []
            ready = asyncio.Event()
            original = web.TCPSite

            class Loopback(original):
                async def start(self):
                    await super().start()
                    sites.append(self)
                    if len(sites) == 2:
                        ready.set()

            with socket.create_server(("127.0.0.1", 0)) as free:
                page = free.getsockname()[1]
            with patch.object(web, "TCPSite", Loopback):
                job = asyncio.create_task(mac_preview.run(b"x" * 32, "127.0.0.1", 0, page, manual=True, share=False, home_proof=secret))
                try:
                    await asyncio.wait_for(ready.wait(), 3)
                    async with ClientSession() as c:
                        where = f"http://127.0.0.1:{page}"
                        for method, path in (("GET", "/state"), ("GET", "/pad"), ("POST", "/bench"), ("POST", "/drive"),
                                             ("POST", "/resume"), ("POST", "/look"), ("POST", "/share")):
                            async with c.request(method, where + path, headers={"X-Rover": "pause"}) as r:
                                self.assertEqual(r.status, 405 if path == "/share" else 401, path)
                        async with c.get(where + "/state", headers={"X-Home": secret.read_text()}) as r:
                            self.assertEqual(r.status, 200)
                            self.assertFalse((await r.json())["connected"])
                        async with c.post(where + "/pause", headers={"X-Rover": "pause"}) as r:
                            self.assertEqual(r.status, 503)    # no rover to confirm the stop
                finally:
                    job.cancel()
                    await asyncio.gather(job, return_exceptions=True)
                    for site in sites:
                        await site._runner.cleanup()

    async def test_only_loopback_needs_no_password(self):
        import mac_preview
        own = "127.0.0.2"           # stands for the address in the home network
        ports = []
        for address in ("127.0.0.1", own):
            try:
                with socket.create_server((address, 0)) as free:
                    ports.append(free.getsockname()[1])
            except OSError:
                self.skipTest("this computer has one loopback address only")
        page, rover = ports
        with tempfile.TemporaryDirectory() as t, patch.object(mac_preview, "base", Path(t)):
            self.assertTrue(await Login(Path(t) / "web-login.json").set(WORD))
            job = asyncio.create_task(mac_preview.run(b"0" * 32, own, rover, page, manual=True))
            try:
                async with ClientSession() as c:
                    for _ in range(100):
                        await asyncio.sleep(.05)
                        try:
                            async with c.get(f"http://127.0.0.1:{page}/state") as r:
                                self.assertEqual(r.status, 200)
                            async with c.get(f"http://{own}:{page}/") as r:
                                login = await r.text()
                            break
                        except ClientConnectorError:
                            pass
                    self.assertIn("type=password", login.replace('"', ""))
                    self.assertNotIn("X-Station", login)
                    for host in (f"{own}:{page}", f"127.0.0.1:{page}", f"localhost:{page}"):        # a Host header proves nothing
                        for method, path in (("GET", "/state"), ("GET", "/pad"), ("GET", "/frame"), ("POST", "/bench"), ("POST", "/pause"),
                                             ("POST", "/resume"), ("POST", "/share")):
                            async with c.request(method, f"http://{own}:{page}{path}", headers={"Host": host, "X-Rover": "pause",
                                                                                               "Origin": "http://" + host}) as r:
                                self.assertIn(r.status, (401, 403, 405), (host, method, path))
            finally:
                job.cancel()
                await asyncio.gather(job, return_exceptions=True)


for name in [n for n in dir(roam.RoamConsole) if n.startswith("test_")]:
    setattr(RunBelongsToItsPage, name, None)                        # run once, in their own file

if __name__ == "__main__":
    unittest.main()
