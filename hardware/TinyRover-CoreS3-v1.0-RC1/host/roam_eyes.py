"""Pictures while the car drives by itself: free floor to the left, straight on, to the right.

Two halves. `python roam_eyes.py MODEL` is the worker: a separate process with torch that
reads JPEGs on stdin and answers one line each. `RoamEyes` is the console's side and needs
no torch. The answer only makes the car brake earlier and pick a side (Roam.h); a slow,
missing or dead worker leaves it driving on its ranges alone, as before.
"""
import asyncio
import json
import struct
import sys
import time
from pathlib import Path


def free_floor(ahead, rough):
    """[left, middle, right] in metres, or None when the picture cannot be judged."""
    import math
    import numpy as np
    from depth_view import FAR, HALF, SIDE, clear, judged
    if not judged(ahead, rough):
        return None

    def turn(way):                      # only for a car that does turn; `clear` also counts on one that does not
        x, y = ahead, -SIDE * ahead
        free = FAR
        for r in (2.5 * way, 1.2 * way):
            hit = (ahead < FAR) & (np.abs(np.hypot(x, y - r) - abs(r)) < HALF)
            if hit.any():
                free = min(free, float(x[hit].min()))
        return free
    return [round(v, 2) for v in (turn(1), clear(ahead, "F"), turn(-1)) if math.isfinite(v)]


def pack(free):
    """The three as tenths of a metre in one number, as Gate::roamLook reads them."""
    left, middle, right = (max(0, min(99, int(v * 10))) for v in free)
    return left * 10000 + middle * 100 + right


class RoamEyes:
    def __init__(self, python, model, folder=None):
        self.python, self.model = str(python), str(model)
        self.folder = folder            # what eye_learn.py learned; without it the plain estimate is used
        self.command = [self.python, "-B", __file__, self.model] + ([str(folder / "current.json")] if folder else [])
        self.proc = None
        self.ready = False
        self.tried = -60.

    async def start(self):
        self.stop()
        self.tried = time.monotonic()
        self.proc = await asyncio.create_subprocess_exec(
            *self.command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
        self.ready = await asyncio.wait_for(self.proc.stdout.readline(), 60) == b"ready\n"

    def stop(self):
        self.ready = False
        if self.proc and self.proc.returncode is None:
            self.proc.kill()
        self.proc = None

    async def learn(self, captures, busy):
        """One round of eye_learn.py at the lowest priority. False when it was cut short: driving comes first."""
        current = self.folder / "current.json"
        stamp = lambda: current.stat().st_mtime_ns if current.exists() else 0
        before = stamp()
        self.folder.mkdir(parents=True, exist_ok=True)
        with open(self.folder / "learn.log", "ab") as log:
            p = await asyncio.create_subprocess_exec(
                "/usr/bin/nice", "-n", "19", self.python, "-B", str(Path(__file__).with_name("eye_learn.py")),
                self.model, str(self.folder), str(captures), "--with-parent", stdout=log, stderr=log)
        try:
            for _ in range(3600):               # half an hour at most
                if p.returncode is not None or busy():
                    break
                await asyncio.sleep(.5)
            done = p.returncode is not None or not busy()      # one that hangs is not started again
        finally:
            if p.returncode is None:
                p.kill()
            await p.wait()
        if stamp() != before:
            self.stop()                         # the next worker starts with what was learned
        return done

    async def ask(self, jpeg):
        """[left, middle, right] in metres, or None. Any trouble ends the worker, never the caller."""
        try:
            self.proc.stdin.write(struct.pack("<I", len(jpeg)) + jpeg)
            await self.proc.stdin.drain()
            line = await asyncio.wait_for(self.proc.stdout.readline(), 1)
            free = json.loads(line)
            return free if free is None or len(free) == 3 else None
        except (OSError, ValueError, TypeError, AttributeError, asyncio.TimeoutError):
            self.stop()                 # an answer that comes late would belong to an older picture
            return None


def worker(model, learned=None):
    import io
    from PIL import Image
    from depth_view import Eyes, distances
    eyes, look = Eyes(model), distances
    if learned and Path(learned).exists():
        from eye_learn import load
        net = load(learned)
        look = net.look if net else look
    eyes([Image.new("RGB", (320, 240))])            # the first one is slow
    out, sys.stdout = sys.stdout, sys.stderr
    print("ready", file=out, flush=True)
    while len(head := sys.stdin.buffer.read(4)) == 4:
        jpeg = sys.stdin.buffer.read(struct.unpack("<I", head)[0])
        try:
            free = free_floor(*look(eyes([Image.open(io.BytesIO(jpeg)).convert("RGB")])[0]))
        except (OSError, ValueError):
            free = None
        print(json.dumps(free), file=out, flush=True)


if __name__ == "__main__":
    worker(*sys.argv[1:3])
