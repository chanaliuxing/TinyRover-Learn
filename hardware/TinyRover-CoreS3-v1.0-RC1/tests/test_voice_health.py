"""Firmware 34 observations. Fabricated numbers only. No server, real key, control, camera or microphone."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from aiohttp import web
from mac_preview import Watch
from voice_health import MS, VoiceHealth


def report(at, **fields):
    return dict(dict(type="state", ms=at, voice=1, ram=[50000, 30000, 14000]), **fields)


class Health(unittest.TestCase):
    def setUp(self):
        self.h = VoiceHealth()
        self.ws = web.WebSocketResponse()

    def test_ten_minutes_including_rest_and_wrap(self):
        for at in range(0, 600001, 2000):
            self.h.observe(self.ws, report((2**32 - 123 + at) % 2**32), at * MS)
        x = self.h.summary(self.ws, 600999 * MS)
        self.assertEqual((x["span_ms"], x["age_ms"], x["samples"], x["max_gap_ms"]), (600000, 999, 301, 2000))
        self.assertIsNone(x["max_frame_gap_ms"])
        self.assertIsNone(x["max_ack_gap_ms"])
        self.assertIsNone(self.h.summary(self.ws, 603000 * MS))
        self.h.observe(self.ws, report(603000), 603000 * MS)
        self.assertEqual(self.h.summary(self.ws, 603000 * MS)["span_ms"], 0)

    def test_ack_cannot_sustain_stale_telemetry(self):
        self.h.observe(self.ws, report(1), 0)
        self.h.observe(self.ws, dict(type="pad_status"), 2999 * MS)
        self.assertIsNone(self.h.summary(self.ws, 3000 * MS))
        self.h.observe(self.ws, report(3001), 3000 * MS)
        self.assertIsNone(self.h.summary(self.ws, 3000 * MS)["ack_age_ms"])

    def test_late_frame_cannot_create_or_extend_an_observation(self):
        for stamp in (4100 * MS, 5111 * MS, 8112 * MS, None, True):
            with self.subTest(stamp=stamp):
                self.h.observe(self.ws, report(4100, type="frame", ingress_ns=stamp), 8111 * MS)
                self.assertIsNone(self.h.summary(self.ws, 8111 * MS))
        self.h.observe(self.ws, report(8100), 8100 * MS)
        self.h.observe(self.ws, report(8200, type="frame", ingress_ns=4100 * MS), 8200 * MS)
        self.h.observe(self.ws, report(8300), 8300 * MS)
        self.assertEqual(self.h.summary(self.ws, 8300 * MS)["samples"], 1)

    def test_frame_age_gaps_and_expiry_use_ingress(self):
        for at, done in ((1000, 1010), (2000, 2300)):
            self.h.observe(self.ws, report(at, type="frame", ingress_ns=at * MS), done * MS)
        x = self.h.summary(self.ws, 2300 * MS)
        self.assertEqual((x["age_ms"], x["span_ms"], x["max_gap_ms"], x["max_frame_gap_ms"]), (300, 1000, 1000, 1000))
        self.assertIsNone(self.h.summary(self.ws, 5000 * MS))
        self.h.observe(self.ws, report(4100, type="frame", ingress_ns=4100 * MS), 5090 * MS)
        x = self.h.summary(self.ws, 5090 * MS)
        self.assertEqual((x["age_ms"], x["span_ms"], x["samples"]), (990, 0, 1))

    def test_each_change_or_reconnection_starts_over(self):
        for voice in range(6):
            t = voice * 100
            self.h.observe(self.ws, report(t, voice=voice), t * MS)
            x = self.h.summary(self.ws, t * MS)
            self.assertEqual((x["voice"], x["span_ms"]), (voice, 0))
        new = web.WebSocketResponse()
        self.assertIsNone(self.h.summary(new, 550 * MS))
        self.h.observe(new, report(600, voice=5), 600 * MS)
        self.assertEqual(self.h.summary(new, 600 * MS)["samples"], 1)
        with patch.object(type(new), "closed", True):
            self.assertIsNone(self.h.summary(new, 600 * MS))

    def test_missing_bad_stale_and_reordered_samples(self):
        for bad in ({}, report(2, voice=True), report(2, voice=6), report(2, ram=[1]),
                    report(2, ram=[1, False, 2]), report(2, ram=[1, -1, 2]), report(None)):
            self.h.observe(self.ws, report(1), 10 * MS)
            self.h.observe(self.ws, dict(bad, type="state"), 20 * MS)
            self.assertIsNone(self.h.summary(self.ws, 20 * MS))
        for tick in (90, 100, 3200):
            self.h.observe(self.ws, report(100), 100 * MS)
            self.h.observe(self.ws, report(tick), 200 * MS)
            self.assertEqual(self.h.summary(self.ws, 200 * MS)["span_ms"], 0)


class Home(unittest.IsolatedAsyncioTestCase):
    async def test_authenticated_state_excludes_late_video_and_slow_logging(self):
        with TemporaryDirectory() as tmp:
            s = Watch(SimpleNamespace(models=Path(tmp), shadow=None), None)
            s.preview, s.ws = 18788, web.WebSocketResponse()
            s.home_proof = Path(tmp) / "proof"
            s.home_proof.write_text("a" * 64)
            req = SimpleNamespace(host="127.0.0.1:18788", path="/state", method="GET", headers={"X-Home": "a" * 64})
            with patch("station.clock", return_value=8111 * MS):
                s.write(report(4100, type="frame", ingress_ns=4100 * MS))
                self.assertIsNone(json.loads((await s.on_the_deck(req)).text)["voice_health"])
            with patch("station.clock", return_value=8200 * MS) as clock:
                with patch("station.Station.write", side_effect=lambda _: setattr(clock, "return_value", 11200 * MS)):
                    s.write(report(8200))
                self.assertIsNone(json.loads((await s.on_the_deck(req)).text)["voice_health"])

    async def test_authenticated_get_only_and_no_heartbeat_renewal(self):
        with TemporaryDirectory() as tmp:
            s = Watch(SimpleNamespace(models=Path(tmp), shadow=None), None)
            s.preview, s.ws = 18788, web.WebSocketResponse()
            s.home_proof = Path(tmp) / "proof"
            s.home_proof.write_text("a" * 64)
            s.login = SimpleNamespace(refresh=lambda: None, valid=lambda cookie: False)
            req = SimpleNamespace(host="127.0.0.1:18788", path="/state", method="GET", headers={}, cookies={}, query={})
            for at, item in [(1, report(1, type="frame", ingress_ns=MS, extra="private")),
                             (5, dict(type="pad_status")), (50, dict(type="pad_status")),
                             (66, report(66, ram=[42000, 30000, 11000])), (120, report(120, type="frame", ingress_ns=120 * MS))]:
                with patch("station.clock", return_value=at * MS):
                    s.write(item)
            original = (s.home_seen, s.view_at, s.pad_polled, s.used_at, s.last_rx, s.req)
            for headers in ({}, {"X-Home": "b" * 64}):
                req.headers = headers
                with self.assertRaises(web.HTTPUnauthorized):
                    await s.on_the_deck(req)
            with self.assertRaises(web.HTTPNotFound):
                await s.dashboard(req, lan=True)
            self.assertNotIn("voice_health", json.loads((await s.dashboard(req)).text))
            req.headers = {"X-Home": "a" * 64}
            with patch("station.clock", return_value=125 * MS):
                response = await s.on_the_deck(req)
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertEqual(json.loads(response.text)["voice_health"], dict(
                    voice=1, ram=[50000, 30000, 14000], min_free=42000, min_block=11000,
                    span_ms=119, age_ms=5, samples=3, max_gap_ms=65, frames=2,
                    ack_age_ms=75, max_ack_gap_ms=45, max_frame_gap_ms=119))
                req.method, req.path = "POST", "/look"
                self.assertNotIn("voice_health", json.loads((await s.on_the_deck(req)).text))
            self.assertEqual((s.home_seen, s.view_at, s.pad_polled, s.used_at, s.last_rx, s.req), original)
            with patch.object(s.voice_health, "observe", side_effect=RuntimeError):
                s.write(report(128))
            self.assertIsNone(s.voice_health.summary(s.ws, 129 * MS))
