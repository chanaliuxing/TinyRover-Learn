"""Pictures while the car drives by itself: free floor to the left, straight on, to the right.

Two halves. `python roam_eyes.py MODEL` is the worker: a separate process with torch, or with onnxruntime
and a depth.onnx in the model folder, that reads JPEGs, each with the laser reading of that moment, on stdin and answers one line each. `RoamEyes` is the console's side and needs
no torch. The answer only makes the car brake earlier and pick a side (Roam.h). A
picture without an answer leaves it driving on its ranges alone, and the console ends a run that stays
without answers.
"""
import asyncio
import json
import os
import struct
import sys
import time
from pathlib import Path


MOST, NEAR_M, FULL_M = 1.5, .3, .5      # chosen on recordings before 2026-12-27 11:50, checked on the run after it
AGREE = 1.8, 2.4                        # laser over camera: up to here one thing, from there two
FREE_M, FREE_MOST = .75, 2.5            # what looks further than this may follow what was learned, up to so many times
LASER_MS = 150                          # the reading must belong to the picture


def anchor(ahead, laser):
    """Stretch a picture that shows the wall ahead nearer than the laser measures it in the same moment.

    One picture is wrong by one factor nearly everywhere, so the laser's narrow beam corrects the sides
    too. Never nearer, never more than MOST. What looks nearer than NEAR_M stays where it is: the laser
    looks past a chair leg, and then the leg must still stop the car. `laser` in metres, 0 for no reading.
    """
    import numpy as np
    from depth_view import FAR
    beam = float(np.median(ahead[7:13]))
    if not laser > .2 or not .1 < beam < FAR:
        return ahead
    more = min(max(laser / beam, 1), MOST) - 1
    part = np.clip((ahead - NEAR_M) / (FULL_M - NEAR_M), 0, 1)
    return np.where(ahead >= FAR, FAR, np.minimum(ahead * (1 + more * part), FAR))


def narrow(ahead):
    """Directions a quarter nearer than something within 4 directions on both sides: a leg, not a wall."""
    import numpy as np
    n, wide = len(ahead), np.pad(ahead, 4)
    left, right = (np.max([wide[4 + s * k:4 + s * k + n] for k in range(1, 5)], 0) for s in (-1, 1))
    return (ahead < .75 * left) & (ahead < .75 * right)


def same_thing(ahead, laser):
    """0 to 1 for each direction: may it be moved away at all?

    The laser looks past chair and table legs: before most real knocks forward only the camera had seen
    anything. So where the laser says much further than the camera, or nothing, they look at two different
    things, and what the camera sees within a metre stays where it is. A narrow thing is judged by itself,
    not by the wall around it.
    """
    import numpy as np
    if not laser > .2:
        agree = np.zeros(len(ahead))
    else:
        ratio = np.full(len(ahead), laser / max(float(np.median(ahead[7:13])), .05))
        ratio = np.where(narrow(ahead), np.maximum(ratio, laser / np.maximum(ahead, .05)), ratio)
        agree = np.clip((AGREE[1] - ratio) / (AGREE[1] - AGREE[0]), 0, 1)
    return np.maximum(agree, np.clip((ahead - 1.) / .4, 0, 1))


def settle(ahead, laser, learned=None, said=None):
    """The plain estimate, or what was learned from it, as the car gets it. `laser` in metres, 0 for none.
    Whatever moved it, never more than MOST times the plain estimate.

    `said` is what was learned before any of these limits. The rules above hold everything back, also where
    the car need not stop yet: at 1.6 to 2 m that made 19 cm of error into 54. So what looks further than FREE_M
    may go as far as was learned, but only where the laser looks, reads at most AGREE[0] times further (more, and it may look past a leg or a bar): the camera
    alone would then call one thing in ten at 0.9 to 1 m far. Anything nearer, and a leg within
    a metre, stays exactly where the rules put it: there the car stops."""
    import numpy as np
    from depth_view import FAR
    most = np.where(ahead >= FAR, np.inf, MOST * ahead)
    if learned is not None:             # what was learned from the laser may not move a near leg away
        most = np.where(narrow(ahead) & (ahead < 1), anchor(ahead, laser), most)
    out = np.minimum(anchor(ahead if learned is None else learned, laser), most)
    out = np.where(out > ahead, ahead + (out - ahead) * same_thing(ahead, laser), out)
    if said is None or not laser > .2:
        return out
    more = np.minimum(np.minimum(np.where(said >= 1.95, FAR, said), FREE_MOST * ahead), laser)  # it never learned beyond 2 m
    beam = np.zeros(len(ahead), bool)
    beam[7:13] = True
    free = beam & (laser <= AGREE[0] * ahead) & (ahead >= FREE_M) & (ahead < FAR) & ~(narrow(ahead) & (ahead < 1))
    return np.where(free, np.maximum(out, np.minimum(more, FAR)), out)


def laser_of(frame):
    """Front laser in mm when it was read with this picture, else 0."""
    from drive_labels import after, capture_ms
    try:
        mm, at = frame["front"]
        return int(mm) if mm > 0 and abs(after(at, capture_ms(frame))) <= LASER_MS else 0
    except (KeyError, TypeError, ValueError):
        return 0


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


SLOW = 5                                # seconds until a worker that does not answer counts as dead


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
            stderr=asyncio.subprocess.DEVNULL,
            env=dict(os.environ, OPENBLAS_NUM_THREADS="1"))     # several threads wait for each other on a busy Mac: 260 ms, not 0.4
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
                self.model, str(self.folder), str(captures), "--with-parent", stdout=log, stderr=log,
                env=dict(os.environ, OPENBLAS_NUM_THREADS="2", OMP_NUM_THREADS="2"))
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

    async def ask(self, jpeg, laser=0):
        """[left, middle, right] in metres, [] for a picture that cannot be judged, or None.
        Any trouble ends the worker, never the caller.

        A slow answer is waited for: one question at a time, and the car refuses pictures older than .7 s.
        Ending the worker for one slow answer left the car without its camera for up to 57 s (2026-12-27)."""
        try:
            self.proc.stdin.write(struct.pack("<II", len(jpeg), laser) + jpeg)
            await self.proc.stdin.drain()
            line = await asyncio.wait_for(self.proc.stdout.readline(), SLOW)
            free = json.loads(line)
            return free if free is None or len(free) in (0, 3) else None
        except asyncio.CancelledError:
            self.stop()
            raise
        except (OSError, ValueError, TypeError, AttributeError, asyncio.TimeoutError):
            self.stop()                 # the next answer would belong to an older picture
            return None


def worker(model, learned=None):
    import io
    from PIL import Image
    from depth_view import distances, eyes_of
    eyes, net = eyes_of(model), None
    if learned and Path(learned).exists():
        from eye_learn import load
        net = load(learned)

    def look(picture, laser):
        if net:
            try:
                (depth,), (seen,) = eyes.look(picture)
                return net.look(depth, seen, laser)
            except (ValueError, RuntimeError):      # what was learned must never cost the plain estimate
                pass
        ahead, rough = distances(eyes(picture)[0])
        return ahead, None, rough, None
    look([Image.new("RGB", (320, 240))], 0)         # the first one is slow
    out, sys.stdout = sys.stdout, sys.stderr
    print("ready", file=out, flush=True)
    while len(head := sys.stdin.buffer.read(8)) == 8:
        size, laser = struct.unpack("<II", head)
        jpeg = sys.stdin.buffer.read(size)
        try:
            ahead, learned, rough, said = look([Image.open(io.BytesIO(jpeg)).convert("RGB")], laser / 1000)
            free = free_floor(settle(ahead, laser / 1000, learned, said), rough) or []
        except (OSError, ValueError):
            free = None
        print(json.dumps(free), file=out, flush=True)


if __name__ == "__main__":
    worker(*sys.argv[1:3])
