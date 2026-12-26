"""The station as the Deck runs it: station.Station itself, one connection, RGB.

Loopback only, no hardware, no Mac console. Needs aiohttp, Pillow, numpy and a
C++ compiler (CXX, default c++). Link tests drive the firmware's own Gate.h.
"""
import asyncio
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
import station
from capture_context import validate_capture_scope
from donkey_replay import preprocess
from policy import camera_rotation, canon, digest, features
from real_gate import RealRover
from train import examples

FIRMWARE = Path(__file__).resolve().parents[1] / "firmware/cores3/TinyRover"
TOKEN = "a" * 36


def picture(mode="RGB", size=(320, 240), fmt="JPEG", color=(200, 60, 20)):
    out = io.BytesIO()
    Image.new("RGB", size, color).convert(mode).save(out, fmt)
    return out.getvalue()


class DeckStation(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name) / "captures"
        self.s = station.Station(SimpleNamespace(
            data=self.data, models=self.data / "none", shadow=None, teacher=None,
            allow_drive=False, split="bench", group="bench", camera_mount="inverted"), b"fixture")
        self.s.timing = lambda m, now: dict(fresh="fresh", age_upper_ns=1000000)
        app = web.Application()
        app.router.add_get("/rover", self.s.accept)
        app.router.add_route("*", "/{path:.*}", self.s.dashboard)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.seq = 0
        await self.connect()

    async def connect(self):
        self.ws = await self.client.ws_connect("/rover")
        # A V16 hello, including the offer to split video that is not taken up.
        await self.emit(type="hello", v=1, device="Rover-TEST", camera=1, video_hint=1,
                        video_channel=1)

    async def emit(self, pic=b"", **data):
        data.update(epoch="0123456789ABCDEF", session=9)
        await self.ws.send_bytes(station.sign(b"fixture", canon(data) + b"\n" + pic))

    async def frame(self, pic, active="STOP", arm=7, mode="WEB_BENCH"):
        self.seq += 1
        ms = self.seq * 100
        await self.emit(pic, type="frame", seq=self.seq, capture_us=ms * 1000, ms=ms, arm=arm,
                        mode=mode, active=active, why="", id=1, imu_ok=1, hit=0, tilt=0,
                        front=[800, ms], rear=[800, ms], sonar=[-1, 0],
                        imu=[[ms, 0, 0, 1, 0, 0, 0]])

    async def until(self, what, seconds=2):
        for _ in range(int(seconds * 200)):
            if what():
                return
            await asyncio.sleep(.005)
        self.fail("timeout")

    async def pad_ack(self, cmd, **pad):
        await self.emit(type="ack", serial=int(cmd[1]), seq=0, id=0, rx_us=1, result="hb")

    async def post(self, op, action="F"):
        async with self.client.post(
            "/bench", params=dict(op=op, token=TOKEN, session=9, arm=self.s.last.get("arm", 0), a=action),
            headers={"Host": "127.0.0.1:8787", "X-Station": self.s.ui}) as r:
            return r.status


class Images(DeckStation):
    async def test_gray_and_color_are_recorded_byte_for_byte(self):
        for mode in ("L", "RGB"):
            pic = picture(mode)
            await self.frame(pic)
            await self.until(lambda: self.s.frames and self.s.frames[-1]["seq"] == self.seq)
            f = self.s.frames[-1]
            self.assertEqual((f["jpeg_mode"], f["sha256"]), (mode, digest(pic)))
            self.assertEqual((self.s.run.d / f"{self.seq}.jpg").read_bytes(), pic)
        self.assertEqual(json.loads((self.s.run.d / "run.json").read_bytes())["device"]["camera_mount"],
                         "inverted")

    async def test_bad_images_close_the_link_and_are_not_stored(self):
        good = picture()
        bad = dict(size=picture(size=(640, 480)), portrait=picture(size=(240, 320)),
                   truncated=good[:len(good) // 2], header=good[:4] + b"\xff\xd9",
                   garbage=b"\x00" * 400 + b"\xff\xd9", png=picture(fmt="PNG"),
                   cmyk=picture("CMYK"), oversize=good[:-2] + bytes(65000) + b"\xff\xd9")
        for name, pic in bad.items():
            with self.subTest(name):
                await self.until(lambda: self.s.run is not None)
                folder = self.s.run.d
                await self.frame(good)
                await self.until(lambda: self.s.frames)
                await self.frame(pic)
                await self.until(lambda: self.s.ws is None)
                self.assertEqual([p.name for p in folder.glob("*.jpg")], [f"{self.seq - 1}.jpg"])
                self.assertFalse((folder / "DONE").exists())
                await self.connect()


class SingleLink(DeckStation):
    async def test_heartbeats_never_select_the_video_channel(self):
        self.assertFalse(self.s.split_video())
        beats = []
        while len(beats) < 6:
            cmd = (await self.ws.receive_bytes(timeout=1))[32:].decode().split()
            if cmd[2] == "HB":
                beats.append(int(cmd[4]))
                await self.pad_ack(cmd)
                await self.frame(picture(), arm=7)
        self.assertEqual(beats, [0] * 6)
        # The firmware switches on this one condition and nowhere else.
        link = (FIRMWARE / "Link.h").read_text()
        self.assertEqual(link.count("videoLink::selected.store(tag)"), 1)
        self.assertIn("if ((key >> 16) == 0x5453u) {\n        videoLink::selected.store(tag);", link)


class RealGateLink(DeckStation):
    """/bench presses through the station to Gate.h over a link that loses packets."""

    async def drive(self, hold_ms, beat_ms, every=0, actions=("F",), seconds=1.5, dead=False):
        self.s.heartbeat_period = lambda: beat_ms / 1000
        rover = RealRover(self, every=every)

        async def pictures():
            while True:
                await self.frame(picture(), rover.g.active().decode(), rover.g.arm(), rover.g.mode().decode())
                await asyncio.sleep(.08)

        jobs = [asyncio.create_task(x()) for x in (rover.receive, rover.apply, rover.safety, pictures)]
        completed = 0
        self.moved = []     # what the Gate really drove during each press
        try:
            await self.until(lambda: self.s.last.get("mode") == "WEB_BENCH")
            for action in actions:
                before, number, seen = len(rover.stops), rover.g.number(), set()
                self.assertEqual(await self.post("begin", action), 200)
                loop = asyncio.get_running_loop()
                start = due = loop.time()
                while loop.time() - start < seconds and len(rover.stops) == before:
                    if await self.post("hold") != 200:
                        break
                    if dead and loop.time() - start > .5:
                        rover.dead = True
                    seen.add(rover.g.active().decode())
                    due += hold_ms / 1000
                    await asyncio.sleep(max(0, due - loop.time()))
                self.moved.append((seen - {"STOP"}, rover.g.number() - number))
                if loop.time() - start >= seconds and len(rover.stops) == before:
                    completed += 1
                await self.post("release")
                await asyncio.sleep(.5)
        finally:
            for job in jobs:
                job.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.gather(*jobs, return_exceptions=True)
        return completed, rover

    def assert_drove(self, actions):
        self.assertEqual(self.moved, [({a}, 1) for a in actions])

    async def test_clean_link_holds_all_directions(self):
        completed, rover = await self.drive(50, 90, actions=station.ACTIONS[1:], seconds=.8)
        self.assertEqual(completed, 8, rover.stops)
        self.assert_drove(station.ACTIONS[1:])
        self.assertEqual({why for _, why, _, _ in rover.stops}, {"released"})

    async def test_lossy_link_with_close_spacing(self):
        completed, rover = await self.drive(25, 45, every=23, actions=station.ACTIONS[1:])
        self.assertGreater(rover.losses, 10)
        self.assert_drove(station.ACTIONS[1:])
        self.assertEqual(completed, 8, rover.stops)

    async def test_dead_link_stops(self):
        # Late packets after the cutoff are covered by hold_burst.cpp.
        _, rover = await self.drive(25, 45, seconds=1.2, dead=True)
        self.assert_drove(["F"])
        self.assertEqual(len(rover.stops), 1)
        _, why, since, _ = rover.stops[0]
        self.assertIn(why, ("hold_timeout", "link_timeout"))
        self.assertTrue(195 <= since <= 260, since)
        self.assertEqual(rover.g.active(), b"STOP")


class ModelInput(unittest.TestCase):
    def test_color_converts_only_at_the_model_input(self):
        ms = 100
        meta = dict(ms=ms, front=[800, ms], rear=[800, ms], sonar=[-1, 0], imu_ok=1,
                    imu=[[ms, 0, 0, 1, 0, 0, 0]])
        gray, color = picture("L"), picture("RGB")
        # The linear baseline sees luminance either way.
        np.testing.assert_allclose(features(gray, meta), features(color, meta), atol=.03)
        # The CNN gets three channels: equal for gray, the real color for RGB.
        g, c = preprocess(gray), preprocess(color)
        self.assertEqual((g.shape, c.shape), ((120, 160, 3),) * 2)
        self.assertEqual(float(np.ptp(g[0, 0])), 0)
        np.testing.assert_allclose(c[0, 0] * 255, [200, 60, 20], atol=6)

    def test_shadow_accepts_both_modes(self):
        from donkey_shadow import observe
        model = lambda x, training: np.eye(9)[None, 1]
        for i, mode in enumerate(("L", "RGB")):
            pic = picture(mode)
            frame = dict(type="frame", epoch="e", session=1, seq=i, fresh="fresh", age_upper_ns=1,
                         sha256=digest(pic))
            console = SimpleNamespace(state=lambda: dict(frame=frame), image=lambda: (frame["seq"], pic))
            self.assertEqual(observe(console, model, None)[1]["status"], "prediction")

    def episode(self, root, name, mode, **device):
        d = root / name
        d.mkdir()
        pic = picture(mode)
        (d / "1.jpg").write_bytes(pic)
        (d / "run.json").write_bytes(canon(dict(split="train", group=name,
                                                device=dict(device="Rover-TEST", **device))))
        (d / "labels.json").write_bytes(canon({"1": "STOP"}))
        rows = []
        for seq in range(1, 11):
            ms = seq * 100
            row = dict(type="frame", seq=seq, capture_us=ms * 1000, ms=ms, front=[800, ms],
                       rear=[800, ms], sonar=[-1, 0], imu_ok=1, imu=[[ms, 0, 0, 1, 0, 0, 0]],
                       hit=0, tilt=0, fresh="fresh", why="stop", sha256=digest(pic))
            if mode != "L":
                row["jpeg_mode"] = mode     # Old stations did not write the field.
            rows.append(row)
        (d / "events.jsonl").write_bytes(b"\n".join(map(canon, rows)))
        found = list(examples(d))
        self.assertEqual(len(found), 1)
        return found

    def test_old_gray_and_new_color_episodes_do_not_mix(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = self.episode(root, "old", "L")
            new = self.episode(root, "new", "RGB", camera_mount="inverted")
            # The Deck's two builds label the same upright picture differently.
            marked = self.episode(root, "marked", "L", camera_mount="inverted")
            self.assertEqual([r[0]["color"] for r in (old, marked, new)], ["L", "L", "RGB"])
            validate_capture_scope(old + marked)
            validate_capture_scope(new)
            for rows in (old + new, marked + new):
                with self.assertRaisesRegex(ValueError, "mixed grayscale"):
                    validate_capture_scope(rows)
        self.assertEqual(camera_rotation(dict(device="Rover-TEST", camera_mount="inverted")), 0)


if __name__ == "__main__":
    unittest.main()
