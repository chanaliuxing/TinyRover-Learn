"""Synthetic browser clients. No station, device or physical outputs."""
import http.client
import json
import ssl
import time
import unittest
from unittest.mock import Mock, patch

from tinyrover_web import WebConsole


class Web(unittest.TestCase):
    def setUp(self):
        self.state = dict(live=True, image="synthetic", age_ms=10, session=42, arm=7, seq=20,
                          bench=True, manual_hold=True)
        self.sent = []
        self.web = WebConsole(self, self, manual=True, busy=lambda: False)
        self.a, self.b = self.login(), self.login()

    def read(self):
        return self.state.copy()

    def post(self, path):
        self.sent.append(path.split("&")[0])
        return 200, "ok"

    def login(self):
        return self.web.route("/login", "", {"code": self.web.code})[1]["token"]

    def view(self, who):
        self.web.snapshot = None
        return self.web.route("/state", who, None)[1]

    def drive(self, who, op, ticket="", gesture=1):
        return self.web.route("/drive", who, dict(op=op, gesture=gesture, action="F", ticket=ticket))[0]

    def test_one_driver_anyone_can_stop(self):
        ticket = self.view(self.b)["ticket"]
        self.assertEqual(200, self.drive(self.a, "down", self.view(self.a)["ticket"]))
        self.assertTrue(self.view(self.b)["busy"])
        self.assertEqual(409, self.drive(self.b, "down", ticket))
        self.assertEqual(200, self.drive(self.b, "stop"))
        self.assertEqual(409, self.drive(self.a, "hold", self.view(self.a)["ticket"]))
        self.assertEqual(409, self.drive(self.b, "down", ticket, gesture=2))
        self.assertEqual(self.sent, ["/bench?op=begin", "/bench?op=hold", "/bench?op=release", "/input?a=STOP"])

    def test_hold_overtaking_down_cannot_start_late(self):
        ticket = self.view(self.a)["ticket"]
        self.assertEqual(409, self.drive(self.a, "hold", ticket))
        self.assertEqual(409, self.drive(self.a, "down", ticket))
        self.assertFalse(self.sent)

    def test_up_before_down_and_logout(self):
        ticket = self.view(self.a)["ticket"]
        self.drive(self.a, "up")
        self.assertEqual(409, self.drive(self.a, "down", ticket))
        self.assertFalse(self.sent)
        self.drive(self.a, "down", ticket, 2)
        self.web.route("/logout", self.a, {})
        self.assertEqual("/input?a=STOP", self.sent[-1])
        self.assertEqual(401, self.drive(self.a, "down", ticket, 3))

    def test_stale_and_changed_link(self):
        ticket = self.view(self.a)["ticket"]
        self.state["arm"] += 1
        self.view(self.b)
        self.assertEqual(409, self.drive(self.a, "down", ticket))
        self.web.frame_at -= .3
        self.assertFalse(self.view(self.b)["live"])
        self.state["seq"] += 1
        self.assertTrue(self.view(self.a)["drive"])
        self.web.busy = lambda: True
        self.assertFalse(self.view(self.a)["drive"])
        self.assertFalse(self.sent)

    def test_build_and_station_must_both_opt_in(self):
        for web, station in [(False, True), (True, False), (False, False)]:
            self.web.manual, self.state["manual_hold"] = web, station
            state = self.view(self.a)
            self.assertTrue(state["live"])
            self.assertFalse(state["drive"])
            self.assertEqual(409, self.drive(self.a, "down", state["ticket"]))
        self.assertFalse(self.sent)

    def test_https_boundaries(self):
        with self.assertRaises(ValueError):
            self.web.start("0.0.0.0", 0)
        self.web.start("127.0.0.1", 0)
        self.addCleanup(self.web.close)
        for path, method, headers, status in [
                ("/state", "GET", {}, 401), ("/login", "POST", {"Origin": "https://other.invalid"}, 400),
                ("/", "GET", {"Host": "other.invalid"}, 400), ("/", "GET", {}, 200),
                ("/bench", "GET", {"Authorization": "Bearer " + self.a}, 404)]:
            conn = http.client.HTTPSConnection("127.0.0.1", self.web.server.server_port,
                                               timeout=2, context=ssl._create_unverified_context())
            try:
                conn.request(method, path, json.dumps({}) if method == "POST" else None,
                             dict(headers, **{"Content-Type": "application/json"}))
                response = conn.getresponse()
                self.assertEqual(response.status, status)
                self.assertEqual(response.getheader("Cache-Control"), "no-store")
                self.assertNotIn(self.web.code.encode(), response.read())
            finally:
                conn.close()
        for i in range(7):
            self.assertEqual(429 if i == 6 else 401, self.web.route("/login", "", {"code": "wrong"})[0])
        self.assertFalse(self.sent)

    def test_local_menu_entry_and_exit(self):
        import tinyrover_menu as menu
        learn = Mock(open=False)
        m = menu.RoverMenu("/unused", learn, drive_loader=lambda home: (None, "off"))
        m.show()
        with patch("tinyrover_web.WebPage") as page:
            m.act(("web", None), time.monotonic(), local=False)
            page.assert_not_called()
            m.act(("web", None), time.monotonic())
            self.assertEqual(m.page(), "web")
            self.assertEqual(len(m.controls()), 1)
            m.act(("go", "drive"), time.monotonic())
            self.assertEqual(m.page(), "web")
            m.leave()
            page.return_value.close.assert_called_once()
