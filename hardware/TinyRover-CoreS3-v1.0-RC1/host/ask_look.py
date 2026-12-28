""""What do you see?", answered from the console's newest picture. Never moves the car.

    python ask_look.py            ask the running console once and print the answer

The console opens it with --look PYTHON FOLDER (docs/Summon.md): 127.0.0.1:18789, POST /ask. Only
`what_do_you_see` is answered. `come` and `stop` are refused: they are not connected, and nothing here
holds a way to send the car anything. While the car drives no picture is looked at, because the network
that watches the floor needs the computer then. A failure here must never reach the console: it drives.
"""
import asyncio
import contextlib
import json
import sys
import time

from aiohttp import web

from roam_eyes import laser_of
from spotter import OLD_MS, answer, spot

PORT = 18789
FRESH_MS = 500                  # younger than this is now; else wait for the next picture
WAIT_S = .8                     # with the detector's own limit of 1 s the answer stays within 2 s


class AskLook:
    def __init__(self, watch, spotter, clock, port=PORT):
        self.watch, self.spotter, self.clock, self.port = watch, spotter, clock, port
        self.busy = False

    def driving(self):
        w = self.watch
        return bool(w.roam or w.nonstop or w.bench_hold or w.last.get("active", "STOP") != "STOP")

    def newest(self):
        """(frame, JPEG, age in ms since it was taken, at most) of this session, or None when that is not known.

        Frame and JPEG are set together by the console. One taken while the car moved shows another place."""
        w = self.watch
        f = w.frames[-1] if w.frames else None
        if f is None or w.ws is None or w.ws.closed or not w.pic or f.get("session") != w.session:
            return None
        if f.get("age_upper_ns") is None or f.get("active", "STOP") != "STOP":
            return None
        return f, w.pic, self.age(f)

    def age(self, f):
        """A picture held up on the way is old when it arrives: count from when it was taken."""
        return (self.clock() - f["ingress_ns"] + f["age_upper_ns"]) // 1_000_000

    async def picture(self):
        """A picture of now. One from before the question is only used when no newer one comes."""
        self.watch.view_at = self.clock()       # as when somebody opens the page: a resting rover sends none
        self.watch.used()
        end = time.monotonic() + WAIT_S
        while ((got := self.newest()) is None or got[2] >= FRESH_MS) and time.monotonic() < end:
            await asyncio.sleep(.02)
        return got

    async def reply(self, order):
        no = lambda why: dict(answer(order, None, 0), reason=why)
        if order.get("v") != 1 or order.get("intent") not in ("what_do_you_see", "come", "stop"):
            return no("unknown")
        if order["intent"] != "what_do_you_see":
            return no("refused:not_connected")
        if self.driving():
            return no("moving")
        if self.busy or not self.spotter.ready:
            return no("busy" if self.busy else "not_ready")
        self.busy = True
        try:
            got = await self.picture()
            if got is None or got[2] >= OLD_MS:
                return no("no_picture")
            if self.driving():                  # it may have started while we waited
                return no("moving")
            f, jpeg, _ = got
            found = await self.spotter.ask(jpeg)
            if self.driving():
                return no("moving")
            front = laser_of(f) / 1000 or None
            things = None if found is None else spot(lambda _: found, jpeg, front)
            return answer(order, things, self.age(f))
        finally:
            self.busy = False

    async def ask(self, req):
        if "Origin" in req.headers or req.host != f"127.0.0.1:{self.port}":
            raise web.HTTPForbidden()           # a page in a browser, or a name that points here
        try:
            async with asyncio.timeout(1):
                order = json.loads(await req.read())
            if not isinstance(order, dict) or not isinstance(order.get("id"), str) or not 0 < len(order["id"]) <= 64:
                raise ValueError
        except (ValueError, RecursionError, TimeoutError):
            raise web.HTTPBadRequest() from None
        return web.json_response(await self.reply(order), headers={"Cache-Control": "no-store"})

    async def serve(self):
        """Open the address and keep the detector running. Ends or fails without the console noticing."""
        runner = None
        try:
            while True:
                try:
                    if runner is None:
                        runner = await self.open()
                    if not self.spotter.ready and not self.driving() and time.monotonic() - self.spotter.tried >= 15:
                        await self.spotter.start()
                    await asyncio.sleep(.5)
                except Exception as exc:
                    with contextlib.suppress(OSError):          # the log may be on a full disk
                        print("look:", type(exc).__name__, flush=True)
                    await asyncio.sleep(15)
        finally:
            if runner:
                await runner.cleanup()

    async def open(self):
        app = web.Application(client_max_size=2048)
        app.router.add_post("/ask", self.ask)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", self.port).start()
        except OSError:
            await runner.cleanup()
            raise
        return runner


def words(reply):
    if not reply["ok"]:
        return f"我现在看不清（{reply.get('reason')}）"
    side = dict(left="左边", middle="正前方", right="右边")
    return "；".join(side.get(t["side"], "") + t["name"] + (f" 约 {t['metres']} 米" if t["metres"] else "")
                    for t in reply["things"]) or "没看到东西"


if __name__ == "__main__":
    import urllib.request
    import uuid
    order = dict(v=1, id=uuid.uuid4().hex, intent="what_do_you_see", age_ms=0, source="terminal")
    with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{PORT}/ask", json.dumps(order).encode()), timeout=5) as r:
        got = json.load(r)
    print(json.dumps(got) if "--json" in sys.argv else words(got))
