"""Let the rover drive by itself for a few minutes: look, hold one button, look again.

    rounds.py --watching --captures DIR --out DIR --model DIR [--lessons FILE] [--steps 40]

`depth_view.py` chooses, `drive_steps.py` presses, with all its rules. Every step is kept
with its picture, what was seen, what was done and what came of it: that is what the
teacher looks at and `learn.py` learns from. The pictures stay on this computer.

It knows nothing about people. Someone must stand next to the rover the whole time. STOP
on the screen or the web page, a touch, a bump or a lost link ends the round: it never
starts again by itself.
"""
import argparse
import json
import math
import shutil
import time
from pathlib import Path

import numpy as np

from collect_views import small
from depth_view import BUTTONS, choose, distances
from drive_steps import HELD_TURN_DEG, HELD_YAW_DEG, DriveSteps
from self_check import Abort
from turn_check import LEFT, TURNED_DEG

PICTURES = 3            # looked at together: one alone sometimes shows a thing that is not there
OLD_MS = 900            # pictures must be this fresh
WAITS = 5               # looks without an answer before it calls a person
STILL = 3               # presses in a row that moved nothing
STILL_VIEW = 4          # mean grey difference below which nothing moved


class Rounds(DriveSteps):
    def __init__(self, out, eyes, *args, steps=40, minutes=10, lessons=None, **kwargs):
        super().__init__([("F", 900)], *args, **kwargs)
        self.out, self.eyes, self.most, self.minutes, self.lessons = Path(out), eyes, steps, minutes, lessons
        self.ended = "released"

    def look(self):
        """(distances, roughness, newest picture file), all taken while standing still."""
        now = self.latest()["ms"]
        rows = [e for e in self.rows if e.get("type") == "frame" and e["active"] == "STOP" and now - e["ms"] < OLD_MS]
        files = [Path(self.file.name).parent / f"{e['seq']}.jpg" for e in rows[-PICTURES:]]
        files = [f for f in files if f.exists()]
        if len(files) < PICTURES:
            return None
        from PIL import Image
        seen = [distances(d) for d in self.eyes([Image.open(f).convert("RGB") for f in files])]
        good = [a for a, r in seen if np.isfinite(a).all()]
        rough = float(np.median([r for _, r in seen]))
        return (np.median(good, 0) if len(good) * 2 > len(seen) else seen[-1][0] * np.nan), rough, files[-1]

    def decide(self, last):
        """Look until there is something to do, or call a person."""
        why = "no picture"
        for _ in range(WAITS):
            view = self.look()
            if view:
                front, rear = (None if mm is None else mm / 1000 for mm in map(self.current, ("front", "rear")))
                action, ms, why = choose(*view[:2], front, rear, last, self.lessons)
                if action != "STOP":
                    return view, front, rear, action, ms, why
            time.sleep(.5)
        raise Abort("needs a person: " + why)

    def same_view(self, a, b):
        return np.abs(small(a) - small(b)).mean() < STILL_VIEW

    def train(self, here, result):
        self.out.mkdir(parents=True)
        end, last, still, before = time.monotonic() + self.minutes * 60, None, 0, None
        with (self.out / "steps.jsonl").open("a") as log:
            for n in range(self.most):
                if time.monotonic() > end:
                    break
                view, front, rear, action, ms, why = self.decide(last)
                ahead, rough, picture = view
                if before:
                    still = still + 1 if self.same_view(before, picture) else 0
                    if still >= STILL:
                        raise Abort("needs a person: it pushes without moving")
                shutil.copyfile(picture, self.out / f"{n:03d}.jpg")
                row = dict(step=n, picture=f"{n:03d}.jpg", action=action, ms=ms, why=why, last=last, rough=round(rough, 3),
                           ahead=[None if math.isnan(x) else round(float(x), 2) for x in ahead],
                           front=self.short(front), rear=self.short(rear), learned=bool(self.lessons))
                before, last, self.cut, self.plan = picture, action, None, [(action, ms)]
                try:
                    here, step, e = self.drive(action, ms)
                    row.update(step, front_after=self.short(here / 1000), cut=self.cut, ended=e["why"])
                    self.steps.append(step)
                except Abort as x:
                    row["failed"] = str(x)
                    raise
                finally:
                    log.write(json.dumps(row) + "\n")
                    log.flush()
                    self.note(json.dumps({k: row.get(k) for k in ("step", "action", "ms", "why", "yaw_deg", "cut", "failed")}))
                if e["why"] not in ("released", "ready"):
                    raise Abort("the rover stopped by itself: " + e["why"])
                if not step["driven_ms"]:
                    raise Abort("the rover did not accept the press")
                yaw = step["yaw_deg"]
                if abs(yaw) > (HELD_TURN_DEG if action in LEFT else HELD_YAW_DEG) or yaw * LEFT.get(action, 0) < -TURNED_DEG:
                    raise Abort("turned too far or the wrong way")
                for t in [t for t in self.imu if t < e["ms"] - 20_000]:
                    del self.imu[t]
        result["ok"] = True

    @staticmethod
    def short(metres):
        return None if metres is None or math.isinf(metres) else round(metres, 3)


def main():
    from depth_view import Eyes
    from learn import load
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--captures", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True, help="a new folder is made in here")
    p.add_argument("--model", type=Path, required=True)
    p.add_argument("--lessons", type=Path)
    p.add_argument("--steps", type=int, default=40)
    p.add_argument("--minutes", type=float, default=10)
    p.add_argument("--port", type=int, default=18788)
    p.add_argument("--watching", action="store_true", required=True,
                   help="confirm that someone stands next to the rover and can cut its power")
    a = p.parse_args()
    if not (1 <= a.steps <= 200 and 0 < a.minutes <= 30):
        p.error("at most 200 steps and 30 minutes")
    lessons = load(a.lessons) if a.lessons else None
    eyes = Eyes(a.model)
    out = a.out / time.strftime("%Y%m%d-%H%M%S")
    outcome = Rounds(out, eyes, a.port, a.captures, steps=a.steps, minutes=a.minutes, lessons=lessons).run(train=True)
    said = dict({k: v for k, v in outcome.items() if k != "steps"}, steps=len(outcome["steps"]), folder=str(out))
    if out.exists():
        (out / "result.json").write_text(json.dumps(said))
    print(json.dumps(said))


if __name__ == "__main__":
    main()
