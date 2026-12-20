import argparse
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
from station import Station, clock


class BrowserBenchTest(unittest.IsolatedAsyncioTestCase):
    async def test_hold_requires_a_live_bench_gesture(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = argparse.Namespace(
                models=Path(tmp), split="bench", shadow=None, allow_drive=False
            )
            station = Station(args, b"fixture-key")
            station.ws = argparse.Namespace(closed=False)
            station.run = argparse.Namespace(split="bench")
            station.session = 9
            station.last = {"mode": "REMOTE", "arm": 4}
            station.last_rx = clock()
            station.send = AsyncMock()
            app = web.Application()
            app.router.add_route("*", "/bench", station.dashboard)
            async with TestClient(TestServer(app)) as client:
                async def post(op, **overrides):
                    params = dict(op=op, a="FL", token="a" * 36, arm="4", session="9")
                    params.update(overrides)
                    response = await client.post(
                        "/bench", params=params,
                        headers={"Host": "127.0.0.1:8787", "X-Station": station.ui},
                    )
                    await response.read()
                    return response.status

                self.assertEqual(await post("begin"), 409)
                station.last["mode"] = "WEB_BENCH"
                station.last_rx = clock()
                self.assertEqual(await post("begin", arm="3"), 409)
                self.assertEqual(await post("hold"), 409)
                self.assertEqual(await post("begin"), 200)
                station.send.assert_not_awaited()
                self.assertEqual(await post("hold"), 200)
                station.send.assert_awaited_once_with("HOLD", {"seq": 1, "arm": 4}, "FL")
                self.assertEqual(await post("release"), 200)
                self.assertEqual(await post("hold"), 409)
                self.assertEqual(station.send.await_count, 2)
                self.assertEqual(station.send.await_args.args, ("REL", {"seq": 1, "arm": 4}))
                self.assertEqual(await post("begin", token="b" * 36), 200)
                self.assertEqual(await post("release"), 200)
                self.assertEqual(await post("hold", token="b" * 36), 200)
                station.send.assert_awaited_with("HOLD", {"seq": 2, "arm": 4}, "FL")
                station.run.split = "train"
                station.send.reset_mock()
                self.assertEqual(await post("hold", token="b" * 36), 409)
                station.send.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
