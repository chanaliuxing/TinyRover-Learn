import argparse
import asyncio
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
from review import local_demo_notes
from station import Run, Station, clock, sign
from policy import canon, digest
from train import examples


class CaptureTest(unittest.IsolatedAsyncioTestCase):
    async def test_deck_host_freezes_context_into_new_recordings(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            original = dict(purpose="demo", profile="mount-a", task="hallway")
            context = root / "profile.json"
            context.write_bytes(canon(original))
            args = argparse.Namespace(data=root, models=root / "models", group="first", split="train",
                                      shadow=None, teacher=None, allow_drive=False, capture_context=context)
            station = Station(args, b"fixture-key")
            context.write_bytes(canon(dict(original, profile="other")))
            app = web.Application()
            app.router.add_get("/rover", station.accept)
            async with TestClient(TestServer(app)) as client:
                ws = await client.ws_connect("/rover")
                hello = dict(type="hello", v=1, epoch="0123456789ABCDEF", session=7, device="TEST")
                await ws.send_bytes(sign(station.key, canon(hello) + b"\n"))
                await ws.receive(timeout=2)
                self.assertEqual(json.loads((station.run.d / "context.json").read_text()), original)
                await ws.close()

    async def test_preview_expires_while_telemetry_is_still_connected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            station = Station(argparse.Namespace(data=root, models=root / "models",
                              shadow=None, teacher=None, allow_drive=False,
                              split="bench", group="bench"), b"fixture-key")
            app = web.Application()
            app.router.add_route("GET", "/{path:.*}", station.dashboard)
            frame = dict(type="frame", seq=4, ingress_ns=1_000_000_000,
                         fresh="fresh", age_upper_ns=30_000_000)
            station.last = frame
            station.frames.append(frame)
            station.pic = b"fixture-picture"
            headers = {"Host": "127.0.0.1:8787", "X-Station": station.ui}
            async with TestClient(TestServer(app)) as client:
                with patch("station.clock", return_value=1_100_000_000):
                    state = await (await client.get("/state", headers=headers)).json()
                    self.assertEqual((state["camera"], state["frame"]["age_upper_ns"]),
                                     ("live", 130_000_000))
                with patch("station.clock", return_value=1_500_000_000):
                    state = await (await client.get("/state", headers=headers)).json()
                    self.assertEqual((state["camera"], state["frame"]["fresh"]), ("live", "expired"))
                with patch("station.clock", return_value=2_000_000_000):
                    station.last = dict(type="state", active="STOP")
                    state = await (await client.get("/state", headers=headers)).json()
                    self.assertEqual((state["camera"], state["frame"]["type"]), ("stalled", "state"))
                    image = await client.get("/image", headers=headers)
                    self.assertEqual((image.headers["X-Frame"], await image.read()), ("0", b""))
                station.frames.append(dict(frame, seq=5, ingress_ns=2_010_000_000))
                station.last = station.frames[-1]
                with patch("station.clock", return_value=2_020_000_000):
                    image = await client.get("/image", headers=headers)
                    self.assertEqual((image.headers["X-Frame"], await image.read()),
                                     ("5", b"fixture-picture"))
                self.assertEqual(frame["age_upper_ns"], 30_000_000)

    async def test_only_finish_with_matching_stop_receipt_marks_done(self):
        key = b"capture-test"
        hello = dict(type="hello", v=1, epoch="0123456789ABCDEF", session=7, device="TEST",
                     reset_reason=4)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            station = Station(argparse.Namespace(data=root, models=root / "models",
                              shadow=None, teacher=None, allow_drive=False,
                              split="train", group="road"), key)
            app = web.Application()
            app.router.add_get("/rover", station.accept)
            app.router.add_get("/state", station.dashboard)
            app.router.add_post("/input", station.dashboard)
            async with TestClient(TestServer(app)) as client:
                async def wait_for(condition):
                    for _ in range(100):
                        if condition():
                            return
                        await asyncio.sleep(0.01)
                    self.fail("station did not reach the expected state")

                async def send(ws, event, jpeg=b""):
                    await ws.send_bytes(sign(key, json.dumps(event).encode() + b"\n" + jpeg))

                async def start():
                    ws = await client.ws_connect("/rover")
                    await send(ws, hello)
                    await wait_for(lambda: station.run is not None)
                    jpeg = io.BytesIO()
                    Image.new("L", (320, 240), 50).save(jpeg, "JPEG")
                    await send(ws, dict(type="frame", epoch=hello["epoch"], session=7, seq=871,
                                        capture_us=100000, arm=1, mode="LOCK", active="STOP"),
                               jpeg.getvalue())
                    await wait_for(lambda: bool(station.frames))
                    self.assertEqual(station.frames[-1]["gap"], 0)
                    await send(ws, dict(type="frame", epoch=hello["epoch"], session=7, seq=873,
                                        capture_us=300000, arm=1, mode="LOCK", active="STOP"),
                               jpeg.getvalue())
                    await wait_for(lambda: station.frames[-1]["seq"] == 873)
                    self.assertEqual(station.frames[-1]["gap"], 1)
                    return ws

                ws = await start()
                interrupted = station.run.d
                await ws.close()
                await wait_for(lambda: station.run is None)
                self.assertFalse((interrupted / "DONE").exists())
                self.assertTrue(station.status.startswith("离线"))

                ws = await start()
                finished = station.run.d
                headers = {"Host": "127.0.0.1:8787", "X-Station": station.ui}
                view = await client.get("/state", headers=headers)
                self.assertEqual((await view.json())["reset_reason"], 4)
                response = await client.post(
                    "/input?a=FINISH&next_split=eval&next_group=..", headers=headers
                )
                self.assertEqual(response.status, 400)
                self.assertIsNone(station.next_capture)
                response = await client.post(
                    "/input?a=FINISH&next_split=eval&next_group=heldout-new", headers=headers
                )
                self.assertEqual(response.status, 200)
                await response.read()
                serial = station.finish_serial
                station.cut = clock() - 1
                stopped = dict(type="state", epoch=hello["epoch"], session=7,
                               mode="WEB_BENCH", active="STOP", why="ready")
                await send(ws, dict(type="ack", session=7, serial=serial + 1, id=0, result="stop"))
                await send(ws, dict(stopped, ms=2))
                await wait_for(lambda: station.last.get("ms") == 2)
                self.assertFalse((finished / "DONE").exists())
                self.assertEqual(station.run.d, finished)
                self.assertEqual(station.run.split, "train")
                await send(ws, dict(type="ack", session=7, serial=serial, id=0, result="stop"))
                await send(ws, dict(stopped, ms=3))
                await wait_for(lambda: (finished / "DONE").is_file())
                events = [json.loads(line) for line in (finished / "events.jsonl").read_text().splitlines()]
                self.assertEqual(events[-1]["type"], "capture_end")
                self.assertEqual(events[-1]["stop_serial"], serial)
                self.assertEqual(station.completed_capture, finished.name)
                original = json.loads((finished / "run.json").read_text())
                self.assertEqual((original["split"], original["group"]), ("train", "road"))
                self.assertEqual(original["device"]["reset_reason"], 4)
                opened = json.loads((station.run.d / "run.json").read_text())
                self.assertEqual((opened["split"], opened["group"]), ("eval", "heldout-new"))
                await ws.close()

    def test_local_review_requires_a_pre_action_frame_and_exact_release(self):
        common = dict(epoch="boot", session=9, id=4, start=1000)
        before = dict(common, type="frame", fresh="fresh", seq=12, capture_us=955000, active="STOP")
        after = dict(common, type="frame", fresh="fresh", seq=13, capture_us=1010000, active="FL")
        hold = dict(common, type="state", mode="LOCAL", why="hold", active="FL")
        released = dict(common, type="state", mode="LOCK", why="released",
                        active="STOP", last="FL", duration=700, end=1700)
        self.assertEqual(local_demo_notes([before, after, hold, released]),
                         {"12": ["本机按住 FL 700 ms，已观察到释放。待人工确认"]})
        self.assertEqual(local_demo_notes([after, hold, released]), {})
        self.assertEqual(local_demo_notes([before, hold, dict(released, why="touch_timeout")]), {})
        self.assertEqual(local_demo_notes([before, hold, dict(released, session=10)]), {})

    async def test_review_saves_labels_for_completed_episodes_and_preserves_newer_edits(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            station = Station(argparse.Namespace(data=root, models=root / "models",
                              shadow=None, teacher=None, allow_drive=False,
                              split="bench", group="bench"), b"fixture-key")
            jpeg = io.BytesIO()
            Image.new("L", (320, 240), 80).save(jpeg, "JPEG")
            pixels = jpeg.getvalue()
            hello = dict(epoch="0123456789ABCDEF", session=8, device="Rover-TEST")
            run = Run(root, hello, "eval", "heldout-new")
            (run.d / "1.jpg").write_bytes(pixels)
            for seq in range(1, 10):
                ms = seq * 100
                run.log(dict(type="frame", seq=seq, capture_us=ms * 1000, ms=ms,
                             epoch=hello["epoch"], session=hello["session"],
                             front=[800, ms], rear=[800, ms], sonar=[-1, 0], hit=0, tilt=0,
                             imu_ok=1, imu=[[ms, 0, 0, 1, 0, 0, 0]], fresh="fresh", why="ready",
                             active="FL", sha256=digest(pixels)))
            run.log(dict(type="prediction", seq=1, action="BR"))
            run.close(True)
            bench = Run(root, hello, "bench", "bench")
            bench.close(True)
            interrupted = Run(root, hello, "train", "train-a")
            interrupted.close(False)

            app = web.Application()
            app.router.add_route("*", "/{path:.*}", station.dashboard)
            async with TestClient(TestServer(app)) as client:
                host = {"Host": "127.0.0.1:8787"}
                headers = {**host, "X-Station": station.ui}
                path = f"/review/{run.d.name}/"
                listing = await client.get("/reviews", headers=host)
                self.assertIn(path, await listing.text())
                self.assertEqual((await client.get(f"/review/{interrupted.d.name}/",
                                                   headers=host)).status, 404)
                page = await client.get(path, headers=host)
                html = await page.text()
                self.assertEqual(page.status, 200)
                self.assertIn(station.ui, html)
                self.assertIn("rotate(180deg)", html)
                self.assertNotIn('"active":', html)
                self.assertNotIn('prediction BR', html)
                image = await client.get(path + "1.jpg", headers=host)
                self.assertEqual(await image.read(), pixels)

                body = {"revision": digest(canon({})), "labels": {"1": "STOP"}}
                self.assertEqual((await client.post(path + "labels", json=body,
                                                    headers=host)).status, 403)
                bench_save = await client.post(f"/review/{bench.d.name}/labels", json=body,
                                               headers=headers)
                self.assertEqual(bench_save.status, 403)
                invalid = await client.post(path + "labels", headers=headers,
                                            json=dict(body, labels={"99": "STOP"}))
                self.assertEqual(invalid.status, 400)
                saved = await client.post(path + "labels", json=body, headers=headers)
                self.assertEqual(saved.status, 200)
                version = (await saved.json())["revision"]
                self.assertEqual(version, digest(canon(body["labels"])))
                self.assertEqual([(row["y"], row["camera_rotation"])
                                  for row in examples(run.d, include_replay=True)], [("STOP", 180)])
                stale = await client.post(path + "labels", headers=headers,
                                          json=dict(body, labels={"1": "SKIP"}))
                self.assertEqual(stale.status, 409)
                self.assertEqual(json.loads((run.d / "labels.json").read_text()), {"1": "STOP"})


if __name__ == "__main__":
    unittest.main()
