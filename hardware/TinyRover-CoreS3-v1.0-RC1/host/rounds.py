"""Let the rover drive by itself for a few minutes: look, hold one button, look again.

    rounds.py --watching --captures DIR --out DIR --model DIR [--lessons FILE] [--steps 40]

`depth_view.py` chooses, `drive_steps.py` presses, with all its rules. Every step is kept
with its picture, what was seen, what was done and what came of it: that is what the
teacher looks at and `learn.py` learns from. The pictures stay on this computer.

It knows nothing about people. Someone must stand next to the rover the whole time. STOP
in the middle of the screen or on the web page, a bump, being lifted or a lost link ends
the round: it never starts again by itself. `--look` does everything but press.
"""
import argparse
import http.client
import json
import math
import random
import shutil
import time
from pathlib import Path

import numpy as np

from collect_views import small
from depth_view import BUTTONS, MOST_BACKS, choose, distances, possible
from drive_steps import HELD_TURN_DEG, HELD_YAW_DEG, MOVES, DriveSteps, NoRoom
from self_check import Abort
from turn_check import LEFT, TURNED_DEG

PICTURES = 3            # looked at together: one alone sometimes shows a thing that is not there
OLD_MS = 900            # pictures must be this fresh
SLOW_MS = 1500          # and the press must follow the newest one within this
ROLLED_MS = 2300        # pictures sooner after letting go may show it still rolling
RED_LEFT = .08          # upright pictures gave .088 to .33, mirrored ones -.45 to .066
HANDLED_DPS = 12        # turning this fast between presses means someone moved it
WAITS = 5               # looks without an answer before it calls a person
REFUSED = 3             # presses in a row refused at the last moment
CAME_DEG = 15           # turned more than this, the ground behind is not the ground it came over
STILL = 3               # presses in a row that moved nothing
SURE_BACKS = 2          # backward in a row. More only when each one so far was seen to move, and
SHORT_M = .6            # the front range grew by less than this
AHEAD_M = .15           # a press forward that gained less than this does not start a new row
BARELY_M = .1           # less than this in the front range is hardly a move
BARELY_MS = 300         # a press backward cut this short hardly moves the car
STILL_VIEW = 4          # mean grey difference below which nothing moved


class Rounds(DriveSteps):
    shorten = True
    rolled_ms = ROLLED_MS
    ask_s = 4               # rolling out and waking the camera take about 2.5
    # Keep pictures flowing. Without them ranges come every 200 to 350 ms, and three of three
    # presses were let go within half a second for that reason alone (2026-12-26). With them, every 80.
    pictures_flow = yaw_may_miss = True

    def __init__(self, out, eyes, *args, steps=40, minutes=10, lessons=None, explore=0, **kwargs):
        super().__init__([("F", 900)], *args, **kwargs)
        self.out, self.eyes, self.most, self.minutes, self.lessons = Path(out), eyes, steps, minutes, lessons
        self.ended = "released"
        self.explore, self.dice = explore, random.Random()
        self.calm = self.rest = None
        self.steps = []
        self.only_look = False

    def recent(self):
        """The newest pictures taken while standing still, [(row, file)]."""
        now = self.latest()["ms"]
        rows = [e for e in self.rows if e.get("type") == "frame" and e["active"] == "STOP" and now - e["ms"] < OLD_MS
                and (e["ms"] - e["end"]) & 0xffffffff >= self.rolled_ms]
        # The console writes a picture a moment after its row: take the newest that are there.
        rows = [(e, Path(self.file.name).parent / f"{e['seq']}.jpg") for e in rows]
        return [(e, f) for e, f in rows if f.exists() and f.stat().st_size][-PICTURES:]

    def ask(self):
        """To save power the rover sends no pictures unless asked. A slow answer is no fault."""
        self.camera = getattr(self, "camera", None) or http.client.HTTPConnection("127.0.0.1", self.port, timeout=1)
        try:
            self.get("/frame", self.camera)
        except (OSError, http.client.HTTPException):
            self.camera.close()

    def look(self):
        """(distances, roughness, newest picture file), or None without enough pictures."""
        end = time.monotonic() + self.ask_s
        while len(rows := self.recent()) < PICTURES:
            if time.monotonic() > end:
                return None
            self.ask()
            time.sleep(.1)
        files = [f for _, f in rows]
        from PIL import Image
        images = [Image.open(f).convert("RGB") for f in files]
        if not upright(images[-1]):
            raise Abort("the picture is mirrored or the nose is not in it")
        seen = [distances(d) for d in self.eyes(images)]
        self.pictured = rows[-1][0]["ms"]
        good = [a for a, r in seen if np.isfinite(a).all()]
        rough = float(np.median([r for _, r in seen]))
        return (np.median(good, 0) if len(good) * 2 > len(seen) else seen[-1][0] * np.nan), rough, files[-1]

    def unhurt(self):
        e = self.latest()
        now = [e.get(k) for k in ("hit_ms", "tilt_ms")]
        self.calm = self.calm or now
        if now != self.calm:
            raise Abort("impact or tilt since the round began")

    def calmly(self):
        """Nobody lifted, knocked or turned it since it came to rest."""
        self.unhurt()
        rest = [p for t, p in self.imu.items() if self.rest and t > self.rest]
        if rest and np.abs(np.array(rest)[:, 3:6]).max() > HANDLED_DPS:     # at rest it reads below 3
            raise Abort("someone moved it")

    def press(self, action, ms):
        self.calmly()
        return super().press(action, ms)

    def post(self, op, **query):
        if op == "begin":           # again: up to 2 s went by with the steering press
            self.unhurt()
        return super().post(op, **query)

    def settle(self):
        here = super().settle()
        self.rest = self.rows[-1]["ms"]
        return here

    def choose(self, view, front, rear, last, backs):
        return choose(*view[:2], front, rear, last, self.lessons, backs)

    def decide(self, last, backs):
        """Look until there is something to do, or call a person."""
        why = "no picture"
        for _ in range(WAITS):
            view = self.look()
            if view:
                front, rear = (None if mm is None else mm / 1000 for mm in map(self.current, ("front", "rear")))
                action, ms, why = self.choose(view, front, rear, last, backs)
                if action != "STOP" and self.dice.random() < self.explore:
                    # Any press that has room: rules alone always do the same, and teach nothing new.
                    can = possible(*view[:2], front, rear, backs)
                    action = self.dice.choice(sorted(can))
                    ms, why = can[action], "random"
                if self.latest()["ms"] - self.pictured > SLOW_MS:
                    why = "too slow"
                elif action != "STOP":
                    return view, front, rear, action, ms, why
            time.sleep(.5)
        raise Abort("needs a person: " + why)

    def same_view(self, a, b):
        return np.abs(small(a) - small(b)).mean() < STILL_VIEW

    def train(self, here, result):
        end, last, still, before, backs = time.monotonic() + self.minutes * 60, None, 0, None, 0
        excused = False         # one short press backward is not counted, never two in a row
        refused = 0
        unmeasured = 0          # presses in a row whose turn is not known
        fair = True             # every press backward in this row was seen to move, and short
        self.calmly()
        with (self.out / "steps.jsonl").open("a") as log:
            for n in range(self.most):
                if time.monotonic() > end:
                    break
                view, front, rear, action, ms, why = self.decide(last, backs)
                ahead, rough, picture = view
                if before:
                    still = still + 1 if self.same_view(before, picture) else 0
                    if still >= STILL:
                        raise Abort("needs a person: it pushes without moving")
                shutil.copyfile(picture, self.out / f"{n:03d}.jpg")
                row = dict(step=n, picture=f"{n:03d}.jpg", action=action, ms=ms, why=why, last=last, backs=backs, rough=round(rough, 3),
                           ahead=[None if math.isnan(x) else round(float(x), 2) for x in ahead],
                           front=self.short(front), rear=self.short(rear), learned=bool(self.lessons))
                if self.only_look:
                    log.write(json.dumps(row) + "\n")
                    self.note(json.dumps(row))
                    time.sleep(1)
                    continue
                was = last, backs
                before, last, self.cut, self.plan = picture, action, None, [(action, ms)]
                backward = action[0] == "B"
                backs += backward
                try:
                    here, step, e = self.drive(action, ms)
                    row.update(step, front_after=self.short(here / 1000), cut=self.cut, ended=e["why"])
                    self.steps.append(step)
                    refused = 0
                except NoRoom as x:             # a range changed since it chose: look again
                    row["failed"], refused = str(x), refused + 1
                    if refused >= REFUSED:
                        raise
                    before, (last, backs) = None, was
                    self.settle()               # the steering press shook the car: not a person
                    continue
                except BaseException as x:      # whatever it is, the row says so
                    row["failed"] = str(x) or type(x).__name__
                    raise
                finally:
                    log.write(json.dumps(row) + "\n")
                    log.flush()
                    self.note(json.dumps({k: row.get(k) for k in ("step", "action", "ms", "why", "yaw_deg", "cut", "failed")}))
                a, b = row["front"], row["front_after"]
                yaw = step["yaw_deg"]
                if yaw is None and None not in (a, b) and abs(a - b) < BARELY_M:
                    yaw_known = 0           # it hardly moved, so it cannot have turned: 1.2 m circles at the least
                else:
                    yaw_known = yaw
                if None in (a, b, yaw_known) or abs(yaw_known) > CAME_DEG:
                    self.came = 0
                else:
                    self.came = max(0, self.came + (a - b) * 1000)
                if backward:
                    fair = fair and self.cut == MOVES and None not in (a, b) and b - a < SHORT_M
                elif b is not None and (a is None or a - b >= AHEAD_M):     # it really went forward
                    backs, fair = 0, True
                excused = bool(backward and self.cut and self.cut != MOVES and backs <= SURE_BACKS and not excused
                               and step["driven_ms"] < BARELY_MS)
                backs -= excused
                if backs >= SURE_BACKS and not fair:
                    backs = MOST_BACKS
                if e["why"] not in ("released", "ready"):
                    raise Abort("the rover stopped by itself: " + e["why"])
                if not step["driven_ms"]:
                    raise Abort("the rover did not accept the press")
                if step["driven_ms"] > ms + 150 or step["driven_ms"] < ms - 150 and not self.cut:
                    raise Abort("the press ran short or long")
                unmeasured = unmeasured + 1 if yaw is None else 0
                if unmeasured > 1:
                    raise Abort("two turns in a row not measured")
                if yaw is not None and (abs(yaw) > (HELD_TURN_DEG if action in LEFT else HELD_YAW_DEG) or yaw * LEFT.get(action, 0) < -TURNED_DEG):
                    raise Abort("turned too far or the wrong way")
                for t in [t for t in self.imu if t < e["ms"] - 20_000]:
                    del self.imu[t]
        result["ok"] = True

    @staticmethod
    def short(metres):
        return None if metres is None or math.isinf(metres) else round(metres, 3)


def upright(image):
    """The red of the car's nose is on the left. V18 reports `upright` wrongly, so look."""
    a = np.asarray(image, float)[215:238]
    red = (a[..., 0] - a[..., 1:].mean(2)) / (a.mean() + 1)
    return red[:, 30:150].mean() - red[:, 170:290].mean() > RED_LEFT


def main(kind=Rounds):
    from PIL import Image
    from depth_view import Eyes
    from learn import load
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--captures", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True, help="a new folder is made in here")
    p.add_argument("--model", type=Path, required=True)
    p.add_argument("--lessons", type=Path)
    p.add_argument("--steps", type=int, default=40)
    p.add_argument("--minutes", type=float, default=10)
    p.add_argument("--explore", type=float, default=0, help="this share of presses is drawn from those with room")
    p.add_argument("--behind", type=int, default=0, metavar="MM",
                   help="someone looked: this much floor straight behind is free. Jumping rear readings, "
                        "which the floor gives near a wall, are then ignored there; steady ones still stop it")
    p.add_argument("--port", type=int, default=18788)
    p.add_argument("--watching", action="store_true", required=True,
                   help="confirm that someone stands next to the rover and can cut its power")
    p.add_argument("--look", action="store_true", help="choose but never press")
    a = p.parse_args()
    if not (1 <= a.steps <= 200 and 0 < a.minutes <= 30):
        p.error("at most 200 steps and 30 minutes")
    if not 0 <= a.explore <= 1:
        p.error("--explore is between 0 and 1")
    if not 0 <= a.behind <= 1000:
        p.error("--behind is at most 1000 mm")
    lessons = load(a.lessons) if a.lessons else None
    eyes = Eyes(a.model)
    for _ in range(2):          # the first pictures take longest
        eyes([Image.new("RGB", (320, 240), (90, 80, 70))] * PICTURES)
    out = a.out / time.strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True)
    tool = kind(out, eyes, a.port, a.captures, steps=a.steps, minutes=a.minutes, lessons=lessons, explore=a.explore)
    tool.only_look = a.look
    tool.came = a.behind
    print("looking only" if a.look else "STARTING NOW: STOP is in the middle of the screen", flush=True)
    said = dict(ok=False, why="crashed")
    try:
        said = tool.run(train=True)
    except BaseException as x:
        said["why"] = "crashed: " + (str(x) or type(x).__name__)
        raise
    finally:
        said = dict(said, steps=len(tool.steps), folder=str(out), look=a.look)
        (out / "result.json").write_text(json.dumps(said))
        print(json.dumps(said))


if __name__ == "__main__":
    main()
