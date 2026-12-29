"""Isolated, signed RGB rover fixture. No production port, key or capture directory."""

import asyncio
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
from mac_preview import Watch, station


class DriveFixture(unittest.IsolatedAsyncioTestCase):
    async def saved(self):
        await asyncio.gather(*self.s.saving)

    async def asyncSetUp(self):
        self.tmp = tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addAsyncCleanup(self.saved)         # a lost link still writes its last seconds: before the folder goes
        root = Path(tmp.name)
        args = SimpleNamespace(
            data=root,
            group="sim",
            split="bench",
            models=root / "inactive",
            shadow=None,
            teacher=None,
            manual_bench=True,
            allow_drive=False,
            manual_hold=False,
            no_remote_drive=False,
        )
        self.s = Watch(args, b"fixture-only")
        self.s.enable_learning(root / "learning", sys.executable)
        self.s.timing = lambda m, now: dict(fresh="fresh", age_upper_ns=1000000)
        app = web.Application()
        app.router.add_get("/rover", self.s.accept)
        app.router.add_get("/video", self.s.accept_video)
        app.router.add_get("/{path:.*}", self.s.dashboard)
        app.router.add_post("/bench", self.s.dashboard)
        app.router.add_post("/pause", self.s.pause)
        app.router.add_post("/resume", self.s.pause)
        app.router.add_post("/learning", self.s.dashboard)
        app.router.add_post("/review/{name}/labels", self.s.dashboard)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.s.preview = self.client.port
        self.ws = await self.client.ws_connect("/rover")
        self.epoch = "0123456789ABCDEF"
        self.video = None
        if getattr(self, "dual", False):
            await self.emit(type="hello", device="SIM", v=1, video_hint=1, video_channel=1,
                            **getattr(self, "hello_extra", {}))
            cmd = await self.command("HB")
            self.assertEqual(int(cmd[4]) >> 16, 0x5453)
            await self.pad_ack(cmd)
            self.video = await self.client.ws_connect("/video")
        else:
            await self.emit(type="hello", device="SIM", v=1)
            await self.command("HB")
        image = io.BytesIO()
        Image.new("RGB", (320, 240), (20, 80, 190)).save(image, "JPEG")
        self.jpeg = image.getvalue()
        self.headers = {
            "Origin": str(self.client.make_url("/")).rstrip("/"),
            "X-Station": self.s.ui,
        }
        self.seq = 0
        await self.frame("STOP")

    async def emit(self, pic=b"", **data):
        data.update(epoch=self.epoch, session=9)
        peer = self.video if self.video is not None and data["type"] == "frame" else self.ws
        await peer.send_bytes(
            station.sign(self.s.key, json.dumps(data).encode() + b"\n" + pic)
        )

    async def pad_ack(self, cmd, **changes):
        pad = dict(mode="WEB_BENCH", active="STOP", arm=7, imu_ok=1, hit=0, tilt=0, locked=0)
        pad.update(changes)
        await self.emit(type="ack", serial=int(cmd[1]), result="hb", seq=0, rx_us=1, pad=pad)

    async def frame(self, action):
        self.seq += 1
        await self.emit(
            self.jpeg,
            type="frame",
            seq=self.seq,
            capture_us=self.seq * 60000,
            arm=7,
            mode="WEB_BENCH",
            active=action,
            id=3,
            imu_ok=1,
            hit=0,
            tilt=0,
            front=[800, self.seq * 60],
            rear=[800, self.seq * 60],
            sonar=[-1, 0],
            ms=self.seq * 60,
            imu=[[self.seq * 60, 0, 0, 1, 0, 0, 0]],
            why="released" if action == "STOP" else "hold",
            start=65,
            end=260,
            battery=[42, 3900],
            charging=1,
            vbus=1,
        )
        for _ in range(100):
            if self.s.frames and self.s.frames[-1]["seq"] == self.seq:
                return
            await asyncio.sleep(0.002)
        self.fail("no frame")

    async def command(self, expected):
        for _ in range(10):
            raw = await self.ws.receive_bytes(timeout=1)
            self.assertEqual(station.sign(self.s.key, raw[32:]), raw)
            data = raw[32:].decode().split()
            if data[2] == "HB" and expected != "HB":
                continue
            self.assertEqual(data[2], expected)
            return data
        self.fail(expected)

    async def post(self, op, **kwargs):
        params = dict(
            op=op, token="a" * 36, session=9, arm=7, a="FL", stamp=station.clock()
        )
        params.update(kwargs)
        async with self.client.post("/bench", params=params, headers=self.headers) as r:
            return r.status


class MacDrive(DriveFixture):
    async def test_rgb_hold_release_and_ack(self):
        page = await (await self.client.get("/")).text()
        self.assertIn("按住行驶", page)
        self.assertNotIn("仅观察", page)
        r = await self.client.get("/frame")
        self.assertEqual(r.headers["X-Drive"], "ready")
        self.assertEqual(await r.read(), self.jpeg)
        self.assertEqual(await self.post("begin"), 200)
        for i in range(3):
            self.assertEqual(await self.post("hold"), 200)
            command = await self.command("HOLD")
            self.assertEqual(command[3:6], ["1", "7", "FL"])
            await self.emit(
                type="ack",
                result="holding" if i else "accepted",
                id=3,
                serial=int(command[1]),
                seq=1,
            )
            await self.frame("FL")
        self.assertEqual(await self.post("release"), 200)
        self.assertEqual((await self.command("REL"))[3:5], ["1", "7"])
        await self.frame("STOP")
        self.assertEqual(await self.post("hold"), 409)
        folder = self.s.run.d
        events = [
            json.loads(x) for x in (folder / "events.jsonl").read_text().splitlines()
        ]
        self.assertEqual(sum(x["type"] == "drive_hold" for x in events), 3)
        self.assertTrue(
            any(x["type"] == "ack" and x["result"] == "accepted" for x in events)
        )
        frames = [e for e in events if e["type"] == "frame"]
        self.assertEqual(
            [e["active"] for e in frames], ["STOP", "FL", "FL", "FL", "STOP"]
        )
        for f in frames:
            self.assertEqual(f["jpeg_mode"], "RGB")
            self.assertEqual((folder / f"{f['seq']}.jpg").read_bytes(), self.jpeg)

    async def test_video_jitter_cannot_rearm_or_extend_a_lost_stream(self):
        self.assertEqual(await self.post("begin"), 200)
        await self.frame("FL")
        f = self.s.frames[-1]
        f.update(age_upper_ns=185_000_000, ingress_ns=station.clock()-110_000_000)
        # A 295 ms image cannot start a gesture, but was fresh at ingress.
        self.assertFalse(self.s.ready(station.clock()))
        self.assertEqual(await self.post("hold"), 200)
        await self.command("HOLD")
        await self.frame("FL")
        self.s.frames[-1].update(fresh="expired", age_upper_ns=310_000_000)
        h = (await self.client.get("/frame")).headers
        self.assertEqual((h["X-Drive"], h["X-Hold"]), ("locked", "live"))
        self.assertEqual(await self.post("hold"), 200)
        await self.command("HOLD")
        for frame in list(self.s.frames)[:-1]:
            frame["ingress_ns"] = station.clock()-280_000_000
        self.assertEqual(await self.post("hold"), 409)
        await self.command("REL")
        await self.frame("STOP")
        self.assertEqual(await self.post("hold"), 409)
        self.assertEqual(await self.post("begin"), 409)

    async def test_feedback_bridge_is_bounded_and_belongs_to_one_press(self):
        self.assertEqual(await self.post("begin"), 200)
        self.assertEqual(await self.post("hold"), 200)
        cmd = await self.command("HOLD")
        hold = self.s.bench_hold
        now = station.clock()
        f = self.s.frames[-1]
        self.s.last_rx = f["ingress_ns"] = now-326_000_000
        ack = dict(type="ack", session=9, seq=hold.gesture, serial=int(cmd[1]),
                   result="holding", id=3)
        for bad in (dict(session=10), dict(seq=0), dict(serial=0)):
            self.s.on_ack(dict(ack, **bad), now)
            self.assertEqual(self.s.hold_blocked(hold, now), "telemetry_timeout")
        self.s.on_ack(ack, now)
        self.assertFalse(self.s.ready(now))
        self.assertIsNone(self.s.hold_blocked(hold, now))
        self.assertEqual(await self.post("hold"), 200)
        await self.command("HOLD")
        self.s.last_rx = now
        f["ingress_ns"] = now-500_000_000
        self.assertEqual(self.s.hold_blocked(hold, now), "video_timeout")
        f["ingress_ns"] = now-326_000_000
        self.s.on_ack(ack, now+150_000_000)
        self.assertEqual(self.s.blocked(now+150_000_000, True), "video_timeout")
        self.assertEqual(await self.post("release"), 200)
        await self.command("REL")
        await self.frame("STOP")
        self.assertEqual(await self.post("begin", token="c"*36), 200)
        self.s.on_ack(ack, station.clock())
        self.s.frames[-1]["ingress_ns"] = station.clock()-326_000_000
        self.assertEqual(self.s.blocked(station.clock(), True), "video_timeout")

    async def test_start_requires_new_frame_and_live_pointer(self):
        f = self.s.frames[-1]
        f.update(age_upper_ns=180_000_000, ingress_ns=station.clock()-120_000_000)
        h = (await self.client.get("/frame")).headers
        self.assertEqual((h["X-Drive"], h["X-Start-Wait"]), ("locked", "yes"))
        self.assertEqual(await self.post("begin"), 409)
        self.assertIsNone(self.s.bench_hold)
        f["hit"] = 1
        self.assertFalse(self.s.can_wait(station.clock()))
        f["hit"] = 0
        f["ingress_ns"] = station.clock()-280_000_000
        self.assertFalse(self.s.can_wait(station.clock()))
        await self.frame("STOP")
        self.assertIsNone(self.s.bench_hold)
        self.assertEqual(await self.post("release"), 200)
        self.assertEqual(await self.post("begin"), 409)
        self.assertEqual(await self.post("begin", token="b"*36), 200)
        self.assertEqual(await self.post("hold", token="b"*36), 200)
        await self.command("HOLD")
        self.assertEqual(await self.post("release", token="b"*36), 200)
        await self.command("REL")

    async def test_interlocks_during_hold(self):
        for key, value in (("imu_ok", 0), ("hit", 1), ("tilt", 1), ("arm", 8),
                           ("mode", "LOCK"), ("fresh", "gap"), ("jpeg_mode", "L")):
            await self.frame("STOP")
            token = key.ljust(36, "0")
            self.assertEqual(await self.post("begin", token=token), 200)
            self.assertEqual(await self.post("hold", token=token), 200)
            await self.command("HOLD")
            self.s.last[key] = value
            self.assertEqual(await self.post("hold", token=token), 409)
            await self.command("REL")
            self.assertIsNone(self.s.bench_hold)

    async def test_reject_foreign_stale_and_lost_pointer(self):
        self.assertEqual((await self.client.post("/bench")).status, 403)
        self.assertEqual(await self.post("begin", stamp=0), 409)
        self.assertEqual(await self.post("begin", session=12), 409)
        self.assertEqual(await self.post("begin", arm=8), 409)
        self.assertEqual(await self.post("begin"), 200)
        self.assertEqual(await self.post("hold"), 200)
        await self.command("HOLD")
        task = asyncio.create_task(self.s.watchdog())
        try:
            await self.command("REL")
            self.assertEqual(await self.post("hold"), 409)
            self.assertEqual(await self.post("stop"), 200)
            await self.command("STOP")
        finally:
            task.cancel()
        with self.assertRaises(PermissionError):
            await self.s.send("HOLD", {}, "F", "model")

    async def test_learning_is_separate_and_revisions_trigger_rescan(self):
        station_id = self.s.run
        self.s.lab.dirty.clear()

        async def record(op, role="train"):
            return await self.client.post(
                "/learning",
                params=dict(op=op, role=role, group="room1"),
                headers=self.headers,
            )

        self.assertEqual((await self.client.post("/learning")).status, 403)
        # The signed fixture remains on loopback. Use a reviewable test device name.
        path = station_id.d / "run.json"
        manifest = json.loads(path.read_bytes())
        manifest["device"]["device"] = "FIXTURE-REVIEW"
        path.write_text(json.dumps(manifest))
        self.assertEqual((await record("start")).status, 200)
        await self.frame("STOP")
        self.assertEqual((await record("finish")).status, 200)
        self.assertIs(self.s.run, station_id)
        self.assertTrue(self.s.lab.dirty.is_set())
        self.s.lab.dirty.clear()
        name = self.s.lab.completed["name"]
        folder = self.s.lab.data / name
        self.assertTrue((folder / "DONE").is_file())
        self.assertEqual((folder / f"{self.seq}.jpg").read_bytes(), self.jpeg)
        self.assertEqual((await record("start", "old")).status, 409)
        self.assertEqual((await self.client.get(f"/review/{name}/")).status, 200)
        endpoint = f"/review/{name}/labels"
        body = dict(revision=station.digest(b"{}"), labels={str(self.seq): "STOP"})
        self.assertEqual(
            (await self.client.post(endpoint, json=body, headers=self.headers)).status,
            200,
        )
        self.assertTrue(self.s.lab.dirty.is_set())
        self.assertEqual(
            (await self.client.post(endpoint, json=body, headers=self.headers)).status,
            409,
        )

    async def test_session_loss_does_not_publish(self):
        self.s.lab.start(self.s.run, "train", "room")
        await self.frame("STOP")
        folder = self.s.lab.run.d
        self.s.lab.abort()
        self.assertFalse((folder / "DONE").exists())
        self.assertIsNone(self.s.lab.latest)

    async def test_video_demand_never_changes_drive_key_or_ota_sequence(self):
        s = self.s
        s.hello.update(video_hint=1, trial=0)
        now = station.clock()
        s.live_at = s.view_at = now
        self.assertEqual(s.video_period(now),75)
        s.live_at -= 5_000_000_000
        self.assertEqual(s.video_period(now),200)
        self.assertEqual(s.video_period(now+5_000_000_000),1000)
        self.assertEqual(s.video_period(now+41_000_000_000),65535)
        s.lab.start(s.run,'bench','static')
        self.assertEqual(s.video_period(now+41_000_000_000),0)
        s.lab.abort()
        s.hello['trial']=1
        self.assertEqual(s.video_period(now+41_000_000_000),0)
        proof=dict(seq=123,arm=7)
        await s.send('HB',proof)
        while True:
            hb=await self.command('HB')
            if hb[3]=='123':
                break
        self.assertEqual(int(hb[4]),0x54520000)
        self.assertEqual(proof,dict(seq=123,arm=7))
