"""Take up to four short steps, then stop so that someone can look at the picture.

    drive_steps.py --watching --captures DIR F:200 FL:900

The car only turns while a turning button stays pressed for more than about half
a second (2026-12-26: FL held 1.6 s turned it 48 degrees). So the last step may
be a press of up to a second. That one is an ordinary held button: this tool
renews it and lets go, the rover lets go by itself 200 ms after the last
renewal, and the rover does not check ranges meanwhile. This tool lets go when
something is near, allowing for the roll-out. No echo at all counts as open: the
owner asked for that, watching, bumps accepted. It is for nobody else, and not
for a model.

Backward it starts much later: 1 s moved it 40 mm (2026-12-26). So with nothing
behind, a press backward may last 1.6 s, but it lets go as soon as the front
range or the gyro shows that the car has started to move.

Nothing here sees what is beside the rover: whoever chooses the steps must look
at the picture first, and a person must be next to the rover. Before firmware
V18 the picture and the steering were both reversed; from V18 on, left is left.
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
LONGEST_BACK_MS = 1600  # backward, only with the front range to tell when it starts
STARTED_MM = 60         # the front range changed by this, either way: it moves, let go
STARTED_DEG = 3         # or it turned this far: the nose may swing toward something nearer
MOVES = "it moves: let go"
LATE_MS = 200           # the rover's own limit after the last renewal
# Held FL, measured 2026-12-26: it speeds up by about 0.65 m/s each second and, once let
# go, rolls on. 599 ms: 124 mm after release. 906 ms: 0.59 m/s and 450 mm after release,
# 676 mm in all. That is slowing at about 0.4 m/s2. Everything below allows 20 % more.
GAIN = .65 * 1.2        # m/s per s of holding
SLOWING = .4            # m/s2
CLEAR_MM = 100          # what must be left when it has rolled out
NEAR_MM = 300           # let go here at the latest, however slow
OLD_MS = 350            # a range older than this, on the Mac's clock, stops a held turn
FAR_MM = 800            # stray echoes nearer than this are not 'nothing ahead'
# Sensor codes seen when nothing is in range (signal or phase failure). Any other code
# without a distance may be a fault or something touching the sensor: never open space.
OPEN = dict(front=(2, 7), rear=(4, 6, 9))
# The floor itself gives rear echoes that jump between 190 and 370 mm, in 65 to 88 % of the readings
# at some places. Recorded 2026-12-26: five in a row lie within 15 mm of a line in 0 to 5 % of those,
# and in 77 to 100 % with something really there.
LINE_MM = 20
TOUCH_MM = 150          # two readings in a row nearer than this count, whatever the others say
BACK_MM = 250           # ground it must just have come over before floor echoes are left out
ROLL_S = 2.5            # 906 ms of holding rolled on for about 1.5 s
HELD_TURN_DEG = 75      # more than this in one held turn is a surprise
HELD_YAW_DEG = 20       # and this when it should have gone straight
ACTIONS = ("F", "B", *LEFT)


class NoRoom(Abort):
    """Refused before the press began: nothing but the steering has moved."""


def solid(v, n=5):
    """True when the newest rear readings look like a thing and not like the floor."""
    if len(v) > 1 and all(0 < x < TOUCH_MM for x in v[-2:]):
        return True
    v = v[-n:]
    if len(v) < n or min(v) <= 0:
        return False
    half, middle = (n - 1) / 2, sum(v) / n
    slope = sum((i - half) * x for i, x in enumerate(v)) / sum((i - half) ** 2 for i in range(n))
    return max(abs(x - middle - slope * (i - half)) for i, x in enumerate(v)) <= LINE_MM


def rolls(ms):
    """Distance in mm it still covers when let go after ms of holding."""
    return (GAIN * ms / 1000) ** 2 / (2 * SLOWING) * 1000


def room(ms):
    """Clear range in mm needed to start a hold of ms, late release and rolling included."""
    ms += LATE_MS
    return CLEAR_MM + GAIN * (ms / 1000) ** 2 / 2 * 1000 + rolls(ms)


def least(ms, floor):
    """Range in mm at which to let go after ms of holding: old reading, then rolling."""
    return max(floor, CLEAR_MM + GAIN * ms / 1000 * OLD_MS + rolls(ms))


def plan(words):
    steps = []
    for word in words:
        m = re.fullmatch(r"([A-Z]{1,2}):([0-9]{2,4})", word)
        if not m or m[1] not in ACTIONS or not 50 <= int(m[2]) <= (LONGEST_BACK_MS if m[1][0] == "B" else LONGEST_MS):
            raise ValueError("expected steps like F:200 or FL:900")
        steps.append((m[1], int(m[2])))
    if not 1 <= len(steps) <= MOST_STEPS:
        raise ValueError(f"one to {MOST_STEPS} steps")
    if any(ms > 300 for _, ms in steps[:-1]):
        raise ValueError("only the last step may be longer than 300 ms: look at the picture after it")
    return steps


class DriveSteps(TurnCheck):
    start_mm = (0, math.inf)
    longest = LONGEST_MS    # held forward, or backward without the front range
    roll_s = ROLL_S
    shorten = False         # press 1 s instead of refusing when nothing tells when it starts
    unsteady = Abort        # how it refuses
    back_mm = BACK_MM
    lined_up = 5            # rear readings in a line are a thing

    def __init__(self, steps, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.plan = steps
        self.offset = self.owner = self.cut = None
        self.rolling = False
        self.came = 0           # mm of ground just driven forward over, straight behind the car

    def get(self, path, conn=None):
        """STOP, impact, tilt, a lost link and the screen all change the arm number.
        So whatever happens after the first look, nothing here moves the car again."""
        r, body = super().get(path, conn)
        if path.startswith("/pad"):
            now = r.getheader("X-Session"), r.getheader("X-Arm")
            if self.owner is None and all(now):
                self.owner = now
            elif self.owner and now != self.owner:
                raise Abort("stopped: someone or something intervened")
        return r, body

    def settle(self):
        """Steady front range with the rover stopped, or infinity when nothing is in range."""
        time.sleep(self.roll_s if self.rolling else .5)
        self.rolling = False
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
            elif self.plan[-1][1] > self.limit:
                here = min(seen)        # a held press reads the range itself, again and again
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
        """The range right now: infinity in open space, None when it is old or a fault."""
        e = self.latest()
        mm = e[side][0] if e[side][0] > 0 else math.inf if e.get(side + "_status") in OPEN[side] else None
        if side == "rear" and mm:
            # In the open the rear sensor gives stray echoes: 26 % of readings, 157 to 363 mm
            # with the car at rest (2026-12-26). A box gave 100 %, within 50 mm. So something
            # is there when three of the last five agree, or the last three all have an echo:
            # those of a real wall spread out as the car nears it.
            v = [x for _, x in sorted({x["rear"][1]: x["rear"][0] for x in self.rows[-40:]}.items())]
            if self.came >= self.back_mm and not solid(v, self.lined_up):
                return math.inf if self.is_new(e["rear"][1]) else None
            v = v[-5:]
            last, v = v[-3:], [x for x in v if x > 0][-3:]
            mm = min(v) if len(v) == 3 and (min(last) > 0 or max(v) - min(v) <= 120) else math.inf
        return mm if self.is_new(e[side][1]) else None

    # What roam.py does differently.
    def needs(self, side, ms):
        return room(ms)

    def let_go(self, side, held):
        """Range in mm at which to let go."""
        return least(held, NEAR_MM)

    def watch(self, action, held):
        """Raise Abort to let go for something the ranges do not show."""

    def moves(self):
        """Called again and again once a press backward is seen to move the car."""
        raise Abort(MOVES)

    def is_new(self, at):
        return time.monotonic_ns() / 1e6 - self.offset - at < OLD_MS

    def press(self, action, ms):
        if ms <= self.limit:
            return super().press(action, ms)
        # Steering first (turns only), without driving, as the owner did: the same button pressed cold
        # for 0.9 s turned the car 4 degrees, and 48 degrees in 1.6 s right after this.
        before = None
        if action in LEFT:
            before, _ = super().press(action[1], self.limit)
            time.sleep(self.limit / 1000)
        end = time.monotonic() + 2
        while True:             # The console confirms the last stop before a new press.
            r, _ = self.get("/pad?sight=1")
            if r.getheader("X-Drive") == "ready":
                break
            if time.monotonic() > end:
                raise Abort("not ready: " + (r.getheader("X-Refused") or "unknown"))
            time.sleep(.02)
        side = "front" if action[0] == "F" else "rear"
        mm, e = self.current(side), self.rows[-1]
        if action in LEFT and (e["id"] == before or e.get("why") not in ("complete", "ready")):
            raise Abort("the steering press did not complete")
        need = self.needs(side, ms)
        if mm is None or mm < need:
            raise NoRoom(f"{side} range {mm}: {ms} ms needs {need:.0f} mm")
        front = None
        if ms > (self.longest if side == "front" else LONGEST_MS):
            v = [self.front(x) for x in self.rows[-5:]]
            if side == "front" or len(v) < 5 or None in v or max(v) - min(v) > 40 or self.current("front") is None:
                why = "no steady front range to tell when it starts: at most 1 s"
                if side == "front" or not self.shorten:
                    raise self.unsteady(why)
                ms, self.cut = LONGEST_MS, why
            else:
                front = statistics.median(v)
        g = dict(token=str(uuid.uuid4()), session=r.getheader("X-Session"), arm=r.getheader("X-Arm"),
                 a=action, sight=1)
        number, since = e["id"], e["ms"]
        try:
            if self.post("begin", **g).status != 200:
                raise Abort("press refused")
            self.rolling = True
            begun = due = time.monotonic()
            end = due + ms / 1000
            while time.monotonic() < end:
                if self.post("hold", **g).status != 200:
                    raise Abort("hold refused")
                mm = self.current(side)
                if mm is None or mm < self.let_go(side, (time.monotonic() - begun) * 1000):
                    raise Abort(f"{side} range close or old: let go")
                self.watch(action, (time.monotonic() - begun) * 1000)
                if front is not None:
                    now, t = self.current("front"), self.rows[-1]["ms"]
                    if now is None or math.isinf(now):
                        raise Abort("front range lost: let go")
                    if abs(now - front) > STARTED_MM or abs(self.yaw(since, t) - self.bias * (t - since)) > STARTED_DEG:
                        self.moves()
                due += .025
                time.sleep(max(0, min(due, end) - time.monotonic()))
        except Abort as x:
            if not self.rolling:
                raise
            self.cut = str(x)       # it moved: measure that first, then report this
        finally:
            self.release(g)
        return number, since

    def train(self, here, result):
        if not self.limit:
            raise Abort("this needs firmware that times its own steps")
        for action, ms in self.plan:
            held = ms > self.limit
            travel = FASTEST * max(0, ms - 60)
            self.ended = "released" if held else "complete"
            if action[0] == "F" and not held:
                if math.isinf(here):
                    raise Abort("no front range: the rover refuses short steps forward")
                if here - travel < FRONT_MM:
                    raise Abort(f"only {here:.0f} mm ahead")
            if action[0] == "B" and not held and self.behind() - travel < REAR_MM:
                raise Abort(f"only {self.behind()} mm behind")
            before = here
            here, step, e = self.drive(action, ms)
            self.record(dict(step, front_mm=None if math.isinf(here) else here, rear_mm=self.front(e, "rear"), picture=e.get("seq")), e)
            if self.cut and self.cut != MOVES:
                raise Abort(self.cut)
            yaw = step["yaw_deg"]
            turn, straight = (HELD_TURN_DEG, HELD_YAW_DEG) if held else (MAX_TURN_DEG, MAX_YAW_DEG)
            if abs(yaw) > (turn if action in LEFT else straight) or yaw * LEFT.get(action, 0) < -TURNED_DEG:
                raise Abort("turned too far or the wrong way")
            if held:
                if abs(step["driven_ms"] - ms) > 150 and not self.cut:
                    raise Abort("it ran short or long")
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
