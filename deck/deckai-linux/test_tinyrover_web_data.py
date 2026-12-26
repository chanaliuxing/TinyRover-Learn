"""Offline only: fabricated loopback GETs, temporary worker record and queue."""
import base64
import contextlib
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
import zlib

import tinyrover_live as live
import tinyrover_web_data as W


class WebDataTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.state = root / "state"
        self.state.mkdir()
        self.source = W.Source(root, root)
        self.jpg = bytes.fromhex("ffd8 ffc0 0008 08 00f0 0140 01 ffd9")
        self.f = dict(type="frame", mode="WEB_BENCH", fresh="fresh", seq=20, session=12, epoch="private", age_upper_ns=50000000,
                      sha256=hashlib.sha256(self.jpg).hexdigest(), arm=5, active="STOP", ms=500,
                      front=[410, 490], rear=[320, 280], sonar=[0, 500], imu_ok=True)
        self.s = dict(frame=self.f, camera="live", manual_hold=True, bench=True, msg="private")
        self.source.link.get = Mock(side_effect=self.get)
        self.source.observe.start = Mock(return_value="busy")
        self.source.observe.publish = Mock()
        self.folder = root / "ram"
        for p in [patch.object(live, "live_dir", return_value=self.folder),
                  patch.object(self.source.link.S, "_READY", {}),
                  patch.object(self.source.link.S, "read_ui_token", return_value="private")]:
            p.start()
            self.addCleanup(p.stop)

    def get(self, path, token, timeout):
        self.assertEqual(token, "private")
        if path == "/state":
            return {}, json.dumps(self.s).encode()
        self.assertEqual(path, "/image")
        return {"X-Frame": "20"}, self.jpg

    def record(self, **override):
        now = time.time()
        m = dict(status="live", n=1, wall=now, frame_age_ms=45, w=160, h=120, hash_ok=True,
                 picture=dict(seq=19, session=12, wall=now), seq=19, session=12, shown="STOP", raw_top1="FL",
                 conf=.85, filter="sensor_block", model_kind="diagnostic", model_sha256="a"*64,
                 judged_sha256="a"*64, model_label="private")
        m.update(override)
        self.folder.mkdir(exist_ok=True)
        (self.folder / live.FRAME).write_bytes(live.pack(m, b"p"*19200))

    def test_observe_same_picture_and_prediction(self):
        self.record()
        out = self.source.read()
        self.assertTrue(out["live"] and out["manual_hold"] and out["bench"])
        self.assertEqual((out["seq"], out["session"], out["arm"], out["active"]), (19, 12, 5, "STOP"))
        self.assertEqual((out["front_mm"], out["rear_mm"], out["sonar_mm"]), (410, None, None))
        self.assertEqual(out["model"], dict(status="diagnostic", id="a"*12, raw="FL", confidence=.85,
                                            action="STOP", filter="sensor_block"))
        self.assertNotIn("private", json.dumps(out))
        png = base64.b64decode(out["image"].split(",")[1])
        self.assertEqual(zlib.decompress(png[41:-16]), (b"\x00" + b"p"*160)*120)
        self.assertTrue((self.folder / live.WATCH).exists())
        self.source.link.get.assert_called_once()
        self.source.observe.start.assert_not_called()

    def test_missing_starts_observe_and_raw_fallback(self):
        out = self.source.read()
        self.source.observe.start.assert_called_once()
        self.assertIsNone(out["model"]["action"])
        self.assertEqual(out["image"], W.data_url("jpeg", self.jpg))
        self.assertEqual(out["seq"], 20)

    def test_mismatch_or_expired_never_shows_prediction(self):
        for fields in [dict(seq=18), dict(session=13), dict(hash_ok=False), dict(judged_sha256="b"*64),
                       dict(picture=dict(seq=19, session=12, wall=time.time()-2)), dict(ended=True)]:
            self.record(**fields)
            out = self.source.read()
            self.assertIsNone(out["model"]["action"])
            self.assertEqual(out["seq"], 20)

    def test_frame_advances_during_image_read(self):
        def race(path, token, timeout):
            if path == "/image" and self.f["seq"] == 20:
                self.f["seq"] = 21
            if path == "/image":
                return {"X-Frame": "21"}, self.jpg
            return self.get(path, token, timeout)
        self.source.link.get.side_effect = race
        self.assertEqual(self.source.read()["seq"], 21)
        self.assertEqual(self.source.link.get.call_count, 5)

    def test_reject_unverified_image_and_stale_state(self):
        self.f["sha256"] = "wrong"
        self.assertFalse(self.source.read()["live"])
        self.record()
        self.f["age_upper_ns"] = 280000000
        out = self.source.read()
        self.assertFalse(out["live"] or out["manual_hold"])
        self.assertIsNone(out["image"])
        self.assertIsNone(out["arm"])

    def test_training_uses_only_counts_and_decisions(self):
        (self.state / "intake").mkdir()
        (self.state / "intake" / "summary.json").write_text('{"labels":{"train":4,"eval":2},"private":1}')
        self.assertEqual(self.source.read()["training"]["status"], "waiting")
        dbpath = self.state / "training.sqlite"
        self.assertFalse(dbpath.exists())
        with contextlib.closing(sqlite3.connect(dbpath, isolation_level=None)) as db:
            db.execute("CREATE TABLE visual_jobs(seq INTEGER PRIMARY KEY, receipt BLOB)")
            db.execute("INSERT INTO visual_jobs VALUES(1, ?), (2, NULL)", (b'{"decision":"improved"}',))
            self.source.next_training = 0
            t = self.source.read()["training"]
            self.assertEqual((t["status"], t["samples"], t["progress"]), ("queued", 6, .5))
            db.execute("UPDATE visual_jobs SET receipt=? WHERE seq=2", (b'{"decision":"tie_only","private":1}',))
            self.source.next_training = 0
            t = self.source.read()["training"]
            self.assertEqual((t["status"], t["progress"]), ("tie_only", 1))
            self.assertNotIn("private", json.dumps(t))
