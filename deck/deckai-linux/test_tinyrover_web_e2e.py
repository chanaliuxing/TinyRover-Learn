"""Loopback only. HTTPS -> Deck console -> real manual station -> fake CoreS3.
Set TINYROVER_MANUAL_HOST to a prepared host tree if using a separate snapshot.
"""
import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import tinyrover_e2e_harness as H
import tinyrover_fake_s3 as F
import tinyrover_station as S
from tinyrover_drive_panel import Console
from tinyrover_web import WebConsole
from tinyrover_web_data import Source


@unittest.skipUnless(all(importlib.util.find_spec(dep) for dep in ("aiohttp", "numpy", "PIL")),
                     "needs the station dependencies aiohttp, numpy and Pillow")
class WebDrive(unittest.TestCase):
    def setUp(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        src = Path(os.environ.get("TINYROVER_MANUAL_HOST", H.HERE.parents[1] / H.PACKAGE / "host"))
        if not (src / "station.py").is_file():
            self.skipTest("set TINYROVER_MANUAL_HOST to the prepared manual host")
        host = root / "host"
        host.mkdir()
        for path in src.glob("*.py"):
            shutil.copyfile(path, host / path.name)
        shutil.copyfile(src / "dashboard.html", host / "dashboard.html")

        # Redirect both fixed listeners, the startup/shutdown probes and the UDP route hint.
        with socket.socket() as rover, socket.socket() as dashboard:
            for sock in (rover, dashboard):
                sock.bind(("127.0.0.1", 0))
            ports = {8765: rover.getsockname()[1], 8787: dashboard.getsockname()[1]}
            self.assertTrue(set(ports).isdisjoint(ports.values()))
            script = host / "station.py"
            data = script.read_text().replace("192.168.1.1", "127.0.0.1")
            script.write_text(re.sub(r"\b(8765|8787)\b", lambda m: str(ports[int(m[0])]), data))
        check = H.port_free
        for obj, key, value in ((H, "port_free", lambda port: check(ports[port])),
                                (S, "CONSOLE", f"http://127.0.0.1:{ports[8787]}")):
            change = patch.object(obj, key, value)
            change.start()
            self.addCleanup(change.stop)
        self.station = H.Station(host, root / "store", manual=True)
        self.assertIn("--manual-hold", self.station.argv)
        self.assertIn("--no-remote-drive", self.station.argv)
        self.addCleanup(self.station.stop)
        self.station.start()
        self.s3 = F.FakeS3(self.station.key, url=f"ws://127.0.0.1:{ports[8765]}/rover")
        self.addCleanup(self.s3.stop)
        self.s3.start()
        console = Console(self.station.root)
        self.assertTrue(console.state()["manual_hold"])
        source = Source(root, self.station.root)
        source.observe.step = lambda now: {}  # no worker/systemd, actual station JPEG
        self.web = WebConsole(source, console, manual=True, busy=lambda: False).start("127.0.0.1", 0)
        self.addCleanup(self.web.close)
        url = urlsplit(self.web.url)
        self.assertEqual((url.scheme, url.hostname), ("https", "127.0.0.1"))
        self.assertNotIn(url.port, ports)
        self.port = url.port
        self.context = ssl._create_unverified_context()  # ephemeral self-signed loopback fixture
        # Match browser keep-alive. Two fresh handshakes per tick can stall the lease.
        self.conn = http.client.HTTPSConnection("127.0.0.1", self.port, context=self.context, timeout=2)
        self.addCleanup(self.conn.close)
        self.token = None
        self.token = self.request("/login", {"code": self.web.code})["token"]

    def request(self, path, body=None, refused=False):
        conn = self.conn
        headers = {"Origin": self.web.url, "Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        conn.request("GET" if body is None else "POST", path,
                     None if body is None else json.dumps(body), headers)
        response = conn.getresponse()
        result = json.loads(response.read())
        self.assertEqual(response.status // 100, 4 if refused else 2,
                         (path, response.status, result.get("error")))
        return result


    def ready(self, after=0):
        def fresh():
            s = self.request("/state")
            if s["live"] and s["drive"] and s["image"] and s["seq"] > after:
                return s
        result = H.wait_for(fresh, 5, step=0.05)
        self.assertTrue(result, "missing live drive frame")
        return result

    def test_missing_renewal_stops_and_cannot_resume(self):
        state = self.ready(self.ready()["seq"])
        # No release packet: a lost browser must still lose its lease.
        self.request("/drive", dict(op="down", gesture=1, action="F", ticket=state["ticket"]))
        self.assertTrue(H.wait_for(lambda: self.s3.moving() == "F", 0.15))
        self.assertTrue(H.wait_for(lambda: self.s3.moving() == "STOP", 0.4))
        total = len(self.s3.ops("HOLD"))
        time.sleep(0.3)
        state = self.ready(state["seq"])
        self.request("/drive", dict(op="hold", gesture=1, action="F", ticket=state["ticket"]), refused=True)
        time.sleep(0.2)
        self.assertEqual(len(self.s3.ops("HOLD")), total)
        self.assertEqual("STOP", self.s3.moving())

    def test_watch_hold_release_and_late_packet(self):
        state = self.ready()
        for _ in range(4):
            state = self.ready(state["seq"])
        self.assertEqual([], self.s3.motion_commands())
        self.assertEqual("STOP", state["active"])
        for i in range(8):
            if i:
                time.sleep(H.HOLD_EVERY)
                state = self.request("/state")
            msg = dict(op="hold" if i else "down", gesture=1, action="FL", ticket=state["ticket"])
            self.request("/drive", msg)
            if i >= 2:
                self.assertEqual("FL", self.s3.moving())
        self.assertGreaterEqual(len(self.s3.ops("HOLD")), 3)
        self.request("/drive", dict(op="up", gesture=1, action="FL"))
        self.assertTrue(H.wait_for(lambda: self.s3.moving() == "STOP" and self.s3.ops("REL"), 0.16))
        total = len(self.s3.ops("HOLD"))
        time.sleep(0.4)
        fresh = self.ready(state["seq"])
        self.request("/drive", msg, refused=True)
        self.request("/drive", dict(msg, op="down", ticket=fresh["ticket"]), refused=True)
        time.sleep(0.3)
        self.assertEqual(len(self.s3.ops("HOLD")), total)
        self.assertFalse(self.s3.ops("MOVE"))
        self.assertEqual("STOP", self.s3.moving())


    @unittest.skipUnless(os.environ.get("TINYROVER_TEST_BROWSER"), "optional Playwright headless shell")
    def test_mouse_and_touch_handoff(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, executable_path=os.environ["TINYROVER_TEST_BROWSER"])
            pages = []
            for w, h in [(1440, 900), (390, 844)]:
                page = browser.new_page(viewport=dict(width=w, height=h), ignore_https_errors=True, has_touch=w < 500)
                pages.append(page)
                page.goto(self.web.url)
                page.fill("#code", self.web.code)
                page.click("#connect")
                page.wait_for_selector("#pad [data-action=F]:enabled", timeout=5500)
                self.assertLessEqual(page.evaluate("document.body.scrollWidth"), w)
            self.assertFalse(self.s3.motion_commands())
            desktop, mobile = pages
            desktop.locator("[data-action=F]").hover()
            desktop.mouse.down()
            desktop.wait_for_timeout(1100)
            self.assertEqual(self.s3.moving(), "F")
            self.assertTrue(mobile.is_disabled("[data-action=F]"))
            desktop.mouse.up()
            mobile.wait_for_timeout(400)
            self.assertEqual(self.s3.moving(), "STOP")
            self.assertTrue(self.s3.ops("REL"))
            mobile.wait_for_selector("#pad [data-action=FL]:enabled", timeout=2000)
            pos = mobile.locator("[data-action=FL]").bounding_box()
            touch = mobile.context.new_cdp_session(mobile)
            point = dict(x=pos["x"] + 15, y=pos["y"] + 15)
            touch.send("Input.dispatchTouchEvent", dict(type="touchStart", touchPoints=[point]))
            mobile.wait_for_timeout(700)
            self.assertEqual(self.s3.moving(), "FL", mobile.inner_text("#reason"))
            touch.send("Input.dispatchTouchEvent", dict(type="touchEnd", touchPoints=[]))
            mobile.wait_for_timeout(250)
            self.assertEqual(self.s3.moving(), "STOP")
            browser.close()


if __name__ == "__main__":
    unittest.main()
