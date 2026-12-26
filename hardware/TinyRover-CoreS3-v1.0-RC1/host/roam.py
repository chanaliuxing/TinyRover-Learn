"""Really drive: long random presses, watching the ranges and the picture on the way.

    roam.py --watching --captures DIR --out DIR --model DIR [--steps 40]

rounds.py asked for 0.84 m to press 0.6 s, which moves the car 0.3 m, so it only went to and
fro. Here a press may last 1.6 s and starts wherever there is some room. It ends when what is
ahead comes within the distance the car needs to roll out, by the range or by the picture
(37 ms each, judged in 97 % of those taken while driving on 2026-12-26). The direction is drawn
at random, mostly toward open floor; backward only for want of room.

Same limits as rounds.py otherwise: a person stands next to the rover, nobody behind it, a
lost link, STOP, a knock or a tilt ends the round, and nothing here starts it again.
"""
import math
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from depth_view import FAR, MOST_BACKS, clear, distances, judged
from drive_steps import LONGEST_BACK_MS, MOVES, NoRoom
from rounds import ROLLED_MS, Rounds, main
from self_check import Abort

# From 36 real presses of 0.35 to 1.6 s on the floor, 2026-12-26: the speed stays below 0.7 m/s for
# each second held, and once let go it rolls on for 0.5 to 0.85 s times that speed.
GAIN = .7               # mm/ms for each second of holding
ROLL_MS = 850
LINK_MS = 200           # a lost link lets go this much later, at any moment
KEEP_MM = 100           # left over when all goes as badly as measured
LONGEST = 1600
SHORTEST = 500
WORTH_M = .7            # forward only with this much ahead,
AGAIN_M = .9            # or this much right after backing: otherwise it just goes to and fro
TRUST = .85             # of a distance seen in a picture: they ran from 0.71 to 1.17 of the range
QUIET_MS, QUIET_DPS = 400, 4
BLIND_MS = 700          # without a usable picture for this long, let go
BACK_MORE_MS = 150      # held on after the car is seen to move backward
NARROW_M = .7           # when it cannot back either
REAR_GO_MM = 500        # let go with this much behind once it moves: 913 ms went 0.64 m, 0.41 of it after letting go
BLIND_HELD = 350        # and hold no longer than this is worth while it is not yet seen to move
REAR_M = .7             # room behind to start with: a press backward moves it about 0.5 m


def speed(held):
    return GAIN * max(0, held - 60) / 1000


def stopping(held, age):
    """mm needed to stop after `held` ms, when what is known is `age` ms old."""
    late = held + LINK_MS
    return KEEP_MM + speed(late) * ROLL_MS + (speed(held) + speed(late)) / 2 * LINK_MS + speed(held) * age


def options(ahead, rough, front, rear, last, backs):
    """{button: metres free}. Ranges in metres, infinity when open."""
    out = {}
    if judged(ahead, rough):
        least = AGAIN_M if last in ("BL", "BR") and backs < MOST_BACKS else WORTH_M
        out = {a: d for a in ("F", "FL", "FR") if (d := min(TRUST * clear(ahead, a), front)) >= least}
    if not out and backs < MOST_BACKS and rear >= REAR_M and math.isfinite(front):
        out = dict(BL=1., BR=1.)
    if not out and judged(ahead, rough):
        out = {a: d for a in ("F", "FL", "FR") if (d := min(TRUST * clear(ahead, a), front)) >= NARROW_M}
    return out


def pick(ahead, rough, front, rear, last, backs, dice):
    """(button or STOP, ms, why)."""
    if front is None or rear is None:
        return "STOP", 0, "range fault"
    can = options(ahead, rough, front, rear, last, backs)
    if not can:
        return "STOP", 0, "no room" if judged(ahead, rough) else "cannot judge the picture"
    if "BL" in can:
        # The nose swings to the other side: back away from the side with more in the way.
        v = np.minimum(np.nan_to_num(ahead), FAR)
        left = .5 + .35 * np.sign(v[:8].mean() - v[12:].mean())
        return ("BR" if dice.random() < left else "BL"), LONGEST_BACK_MS, "back"
    turn = dict(BR="FL", BL="FR").get(last)
    weights = [d * d * (2 if a == turn else 1) for a, d in can.items()]
    a = dice.choices(list(can), weights)[0]
    return a, dice.randrange(900, LONGEST + 1, 50), "roam"


class Roam(Rounds):
    longest = LONGEST
    shorten, unsteady = False, NoRoom   # backward only when the front range can tell that it moves
    # 3260 readings of bare floor 0.57 m from a wall: 14 % of fives were in a line, which cut two of three
    # presses, 3.5 % of eights. Of real things standing behind, all. One stepping in is seen 0.2 s later.
    lined_up = 8
    back_mm = 600                       # it may back farther than rounds.py does

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.pool = ThreadPoolExecutor(1)
        self.job = self.view = self.moving = None

    def choose(self, view, front, rear, last, backs):
        return pick(*view[:2], front, rear, last, backs, self.dice)

    def needs(self, side, ms):
        return stopping(SHORTEST, 150) + 80 if side == "front" else REAR_M * 1000

    def press(self, action, ms):
        self.job = self.view = self.moving = None
        self.wait_s = 1.5 if ms > 900 else 1.
        return super().press(action, ms)

    def settle(self):
        """Go on as soon as it has stopped turning: a turn still going on would be taken for gyro drift."""
        if self.rolling:
            time.sleep(self.wait_s)
            end = time.monotonic() + 2.5 - self.wait_s
            while time.monotonic() < end:
                self.read()
                now = max(self.imu, default=0)
                last = [max(map(abs, p[3:6])) for t, p in self.imu.items() if now - t < QUIET_MS]
                if len(last) >= 5 and max(last) < QUIET_DPS:
                    break
                time.sleep(.05)
            self.rolling = False
        here = super().settle()
        e = self.rows[-1]
        self.rolled_ms = min(ROLLED_MS, max(1000, ((e["ms"] - e["end"]) & 0xffffffff) - 300))
        return here

    def let_go(self, side, held):
        if side == "rear":          # it starts late: what counts is the time since it moved
            if self.moving:
                return REAR_GO_MM
            held = BLIND_HELD
        e = self.rows[-1]
        return stopping(held, max(0, time.monotonic_ns() / 1e6 - self.offset - e[side][1]))

    def moves(self):
        self.moving = self.moving or time.monotonic()
        if (time.monotonic() - self.moving) * 1000 >= BACK_MORE_MS:
            raise Abort(MOVES)

    @staticmethod
    def taken(e):
        """ms when the picture was taken: its row says when it was sent, 113 to 187 ms later."""
        ms = e.get("capture_us", 0) / 1000
        return ms if 0 <= e["ms"] - ms < 5000 else -math.inf

    def newest(self):
        e = next((e for e in reversed(self.rows) if e.get("type") == "frame"), None)
        return e and (self.taken(e), Path(self.file.name).parent / f"{e['seq']}.jpg")

    def judge(self, at, file):
        from PIL import Image
        return at, *distances(self.eyes([Image.open(file).convert("RGB")])[0])

    def watch(self, action, held):
        if action[0] != "F":
            return
        if self.job and self.job.done():
            try:
                at, ahead, rough = self.job.result()
                if judged(ahead, rough):
                    self.view = at, ahead
            except (OSError, ValueError):       # not completely written yet
                pass
            self.job = None
        if not self.job:
            new = self.newest()
            if new and not (self.view and new[0] == self.view[0]):
                self.job = self.pool.submit(self.judge, *new)
        now = time.monotonic_ns() / 1e6 - self.offset
        if self.view:
            age = now - self.view[0]
            if age < BLIND_MS and TRUST * 1000 * clear(self.view[1], action) < stopping(held, age):
                raise Abort("something in the picture: let go")
        if held > BLIND_MS and (not self.view or now - self.view[0] > BLIND_MS):
            raise Abort("no picture on the way: let go")


if __name__ == "__main__":
    main(Roam)
