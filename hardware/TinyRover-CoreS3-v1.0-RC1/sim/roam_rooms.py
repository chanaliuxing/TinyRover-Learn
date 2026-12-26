"""roam.py's choices and let-go rules in made-up rooms, against the old ones. No pictures, no vehicle.

    roam_rooms.py [ROOMS [FIRST]]

Speed, roll-out, late starts and link stalls are drawn from what was measured on 2026-12-26, and
now and then somewhat worse. What the camera sees has the errors measured on that day. Synthetic:
it shows that the rules leave enough room, not how the real car behaves among real furniture.
"""
import math
import random
import sys

import numpy as np

from wide_turns import cell, see, big          # also puts host/ on the path
from depth_view import MOST_BACKS, choose, clear
from drive_steps import least, room as old_room
from roam import BACK_MORE_MS, BLIND_HELD, BLIND_MS, REAR_GO_MM, TRUST, pick, stopping

TICK = 20
SHOW, LAST = True, [0, 0, 0]


def hold(room, pose, action, ms, bold, weak):
    """(pose, metres, touched, ms it took). One press with everything that goes wrong in it."""
    r = room.rng
    if r.random() < .05:
        return pose, 0, False, 1000
    back = action[0] == "B"
    gain, roll = r.uniform(.45, .7) * weak, r.uniform(500, 850)
    dead = r.uniform(300, 900) if back else r.uniform(60, 200)
    radius = r.uniform(1.2, 5)
    stall = r.uniform(0, 3000) if r.random() < .15 else math.inf      # the link hangs from here on
    worst = r.random() < .15                                          # or just when it should let go
    v = went = t = 0
    known, picture, released, moving = [], [], None, None
    while True:
        if t % 80 == 0 and t < stall:
            known.append((t, *(room.range_mm(pose, b, far, 10**6) for b, far in ((False, 2500), (True, 1300)))))
        if t % 100 == 0 and t < stall and not back:
            seen = np.clip(room.profile(pose) * r.normal(.93, .13, 20), .28, 3)
            picture.append((t, seen))
        if released is None:
            old = [k for k in known if t - k[0] >= 100]
            at, front, rear = old[-1] if old else known[0]
            age, held = t - at, t
            near = rear if back else front
            near = 10**6 if near < 0 else near
            go = t >= ms or age > 350
            if bold:
                if back:
                    moving = moving or (t if went > .06 else None)
                    held = BLIND_HELD
                    go |= bool(moving) and near < REAR_GO_MM
                    go |= bool(moving) and t - moving >= BACK_MORE_MS + 100
                else:
                    views = [p for p in picture if t - p[0] >= 280]
                    if views and t - views[-1][0] < BLIND_MS:
                        go |= TRUST * 1000 * clear(views[-1][1], action) < stopping(held, t - views[-1][0])
                    go |= held > BLIND_MS and (not views or t - views[-1][0] > BLIND_MS)
                go |= not (back and moving) and near < stopping(held, age)
            else:
                go |= near < least(held, 300) or back and went > .06
            if go or t > stall:
                LAST[:] = [round(stall) if stall < 9e9 else None, t, round(near)]
                released = t + (200 if t > stall or worst else 40)     # the rover's own limit when the link hangs
        if released is None or t < released:
            v = gain * max(0, t - dead) / 1000
            top = v
        else:
            v = max(0, v - top / (2 * roll) * TICK)     # so that it rolls on for roll times its speed
            if v <= 0:
                return pose, went, False, t
        d = v * TICK / 1000
        if d:
            pose = room.move(pose, action, d, radius)
            went += d
            if room.clearance(pose) <= .004:
                return room.move(pose, {"F": "B", "B": "F"}[action[0]], .05), went, v, t
        t += TICK


def drive(seed, steps, bold):
    room, dice = big(seed), random.Random(seed)
    pose, last, backs, been, weak = room.pose, None, 0, set(), room.rng.uniform(.75, 1.05)
    out = dict(steps=0, metres=0., seconds=0., bumps=0, hard=0, stuck=0, ground=0, nearest=[])
    for _ in range(steps):
        ahead, front, rear = see(room, pose)
        if bold:
            action, ms, _ = pick(ahead, .03, front, rear, last, backs, dice)
        else:
            action, ms, _ = choose(ahead, .03, front, rear, last, None, backs)
        if action == "STOP":
            out["stuck"] = 1
            break
        pose, went, bump, took = hold(room, pose, action, ms, bold, weak)
        out["steps"] += 1
        out["metres"] += went
        out["seconds"] += took / 1000 + (3. if bold else 5.5)
        out["bumps"] += bump is not False
        if bump is not False and SHOW:
            print("bold" if bold else "old", "bump", seed, action, ms, "after ms", took, "went", round(went, 2), "speed", round(bump, 2), "front", front, "rear", rear, "ahead", ahead.round(1).tolist(), "stall", LAST[0], "let go", LAST[1:])
        out["hard"] += bump > .25
        out["nearest"].append(room.clearance(pose))
        if action[0] == "B":
            backs += 1
        elif went > .1:
            backs = 0
        last = action
        been.add(cell(pose))
    out["ground"] = len(been)
    return out


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 40
    first = int(sys.argv[2]) if len(sys.argv) > 2 else 3000
    for name in ("old", "bold"):
        runs = [drive(first + i, 40, name == "bold") for i in range(n)]
        s = {k: round(sum(r[k] for r in runs), 1) for k in runs[0] if k != "nearest"}
        near = np.concatenate([r["nearest"] for r in runs])
        print(name, s, "m per min", round(s["metres"] / s["seconds"] * 60, 1), "m per step", round(s["metres"] / max(1, s["steps"]), 2),
              "closest after a step p5/p50", np.quantile(near, [.05, .5]).round(2), flush=True)
