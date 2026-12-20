import argparse
import asyncio
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
from review import local_demo_notes
from station import Station, clock, sign


class CaptureTest(unittest.IsolatedAsyncioTestCase):
    async def test_only_finish_with_matching_stop_receipt_marks_done(self):
        key = b"capture-test"
        hello = dict(type="hello", v=1, epoch="0123456789ABCDEF", session=7, device="TEST")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            station = Station(argparse.Namespace(data=root, models=root / "models",
                              shadow=None, teacher=None, allow_drive=False,
                              split="train", group="road"), key)
            app = web.Application()
            app.router.add_get("/rover", station.accept)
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


if __name__ == "__main__":
    unittest.main()
