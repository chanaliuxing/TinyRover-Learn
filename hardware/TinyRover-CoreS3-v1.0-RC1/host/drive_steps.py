"""Take up to four short steps, then stop so that someone can look at the picture.

    drive_steps.py --watching --captures DIR F:200 FL:900

The car only turns while a turning button stays pressed for more than about half
a second (2026-12-26: FL held 1.6 s turned it 48 degrees). So the last step may
be a turning one of up to a second. That one is an ordinary held button: this
tool renews it and lets go, the rover lets go by itself 200 ms after the last
renewal, and the ranges are watched from here, not by the rover.

The rover times every step and enforces its own range limits. This adds wider
ones and stops at the first surprise. With nothing in range ahead it may still go
backward, on the rear range alone, but never forward. Nothing here sees what is beside the
rover: whoever chooses the steps must look at the picture first, and a person
must be next to the rover. Before firmware V18 the picture and the steering were
both reversed; from V18 on, left is left in both.
"""
import argparse
import json
import math
import re
import statistics
import time
import uuid
from pathlib import Path

from self_check import MAX_YAW_DEG, Abort
from turn_check import LEFT, MAX_TURN_DEG, TURNED_DEG, TurnCheck

FRONT_MM = 450          # room that must be left after a forward step
REAR_MM = 450           # and behind, after a backward step
FASTEST = .65           # mm per ms once it moves
MOST_STEPS = 4
LONGEST_MS = 1000       # for a held turn
LATE_MS = 200           # the rover's own limit after the last renewal
HELD_FASTEST = .9       # mm per ms: 0.62 was measured over a whole 1.6 s hold, start included
OLD_MS = 350            # a range older than this, on the Mac's clock, stops a held turn
FAR_MM = 800            # stray echoes nearer than this are not 'nothing ahead'
ACTIONS = ("F", "B", *LEFT)


def plan(words):
    steps = []
    for word in words:
        m = re.fullmatch(r"([A-Z]{1,2}):([0-9]{2,4})", word)
        if not m or m[1] not in ACTIONS or not 50 <= int(m[2]) <= (LONGEST_MS if m[1] in LEFT else 300):
            raise ValueError("expected steps like F:200, 50 to 300 ms, or a turn like FL:900")
        steps.append((m[1], int(m[2])))
    if not 1 <= len(steps) <= MOST_STEPS:
        raise ValueError(f"one to {MOST_STEPS} steps")
    if any(ms > 300 for _, ms in steps[:-1]):
        raise ValueError("only the last step may be a held turn: look at the picture after it")
    return steps


class DriveSteps(TurnCheck):
    start_mm = (0, math.inf)

    def __init__(self, steps, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.plan = steps
        self.offset = None

    def settle(self):
        """Steady front range with the rover stopped, or infinity when nothing is in range."""
        time.sleep(.5)
        self.rows.clear()
        end = time.monotonic() + 4
        while time.monotonic() < end:
            time.sleep(.03)
            self.read()
            rows = self.rows[-self.window:]
            if len(rows) < self.window or any(e["active"] != "STOP" for e in rows):
                continue
            self.latest()
            v = [self.front(e) for e in rows]
            seen = [x for x in v if x is not None]
            if len(seen) == len(v) and max(v) - min(v) <= 20:
                here = statistics.median(v)
            elif len(seen) <= len(v) / 2 and all(x > FAR_MM for x in seen):
                here = math.inf         # weak or no echo. A step forward needs a real reading.
            else:
                continue
            span = rows[-1]["ms"] - rows[0]["ms"]
            self.bias = self.yaw(rows[0]["ms"], rows[-1]["ms"]) / span if span > 0 else 0
            return here
        raise Abort("front range not steady: is something moving?")

    def behind(self):
        """Nearest of the recent rear readings: they jump by up to 30 cm."""
        self.latest()
        v = [self.front(e, "rear") for e in self.rows[-self.window:]]
        if len(v) < self.window or None in v:
            raise Abort("rear range lost")
        return min(v)

    def read(self):
        super().read()
        # Smallest difference seen between the two clocks. Rows that waited in a stalled
        # link then show their real age, which comparing times inside one row cannot.
        for e in self.rows[-60:]:
            gap = e["logged_ns"] / 1e6 - e["ms"]
            if self.offset is None or gap < self.offset:
                self.offset = gap

    def current(self, side):
        """The range right now, or None when it is missing or arrived late."""
        e = self.latest()
        mm = self.front(e, side)
        return mm if time.monotonic_ns() / 1e6 - self.offset - e[side][1] < OLD_MS else None

    def press(self, action, ms):
        if ms <= self.limit:
            return super().press(action, ms)
        end = time.monotonic() + 2
        while True:             # The console confirms the last stop before a new press.
            r, _ = self.get("/pad?sight=1")
            if r.getheader("X-Drive") == "ready":
                break
            if time.monotonic() > end:
                raise Abort("not ready: " + (r.getheader("X-Refused") or "unknown"))
            time.sleep(.05)
        side, least = ("front", FRONT_MM) if action[0] == "F" else ("rear", REAR_MM)
        mm, e = self.current(side), self.rows[-1]
        if mm is None or mm < least + HELD_FASTEST * (ms - 60 + LATE_MS):
            raise Abort(f"{side} range changed just before the turn")
        g = dict(token=str(uuid.uuid4()), session=r.getheader("X-Session"), arm=r.getheader("X-Arm"),
                 a=action, sight=1)
        number, since = e["id"], e["ms"]
        try:
            if self.post("begin", **g).status != 200:
                raise Abort("press refused")
            due = time.monotonic()
            end = due + ms / 1000
            while time.monotonic() < end:
                if self.post("hold", **g).status != 200:
                    raise Abort("hold refused")
                mm = self.current(side)
                if mm is None or mm < least:
                    raise Abort(f"{side} range close or lost during the turn")
                due += .025
                time.sleep(max(0, min(due, end) - time.monotonic()))
        finally:
            self.release(g)
        return number, since

    def train(self, here, result):
        if not self.limit:
            raise Abort("this needs firmware that times its own steps")
        for action, ms in self.plan:
            held = ms > self.limit
            travel = HELD_FASTEST * (ms - 60 + LATE_MS) if held else FASTEST * max(0, ms - 60)
            self.ended = "released" if held else "complete"
            if action[0] == "F":
                if math.isinf(here):
                    raise Abort("no front range: it may only go backward")
                if here - travel < FRONT_MM:
                    raise Abort(f"only {here:.0f} mm ahead")
            if action[0] == "B" and self.behind() - travel < REAR_MM:
                raise Abort(f"only {self.behind()} mm behind")
            before = here
            here, step, e = self.drive(action, ms)
            self.record(dict(step, front_mm=None if math.isinf(here) else here, rear_mm=self.front(e, "rear"), picture=e.get("seq")), e)
            yaw = step["yaw_deg"]
            if abs(yaw) > (MAX_TURN_DEG if action in LEFT else MAX_YAW_DEG) or yaw * LEFT.get(action, 0) < -TURNED_DEG:
                raise Abort("turned too far or the wrong way")
            if held and abs(step["driven_ms"] - ms) > 150:
                raise Abort("the turn ran short or long")
            if held:
                break           # it faces something else now: ranges cannot be compared
            if action[0] == "F" and math.isinf(here):
                raise Abort("front range lost: look again")
            if (action == "F" and here - before > 60 or before - here > 60 + (travel if action[0] == "F" else 0)):
                raise Abort("the front range disagrees: look again")
        result["ok"] = True


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("steps", nargs="+")
    p.add_argument("--captures", type=Path, required=True)
    p.add_argument("--port", type=int, default=18788)
    p.add_argument("--watching", action="store_true", required=True,
                   help="confirm that someone is next to the rover and can cut its power")
    a = p.parse_args()
    try:
        steps = plan(a.steps)
    except ValueError as x:
        p.error(str(x))
    outcome = DriveSteps(steps, a.port, a.captures).run(train=True)
    print(json.dumps({k: v for k, v in outcome.items() if k != "steps"}))
