"""The whole loop on paper: drive, be taught, learn, drive again. No pictures, no vehicle.

    wide_turns.py [ROOMS]

The car turns in the wide, changing circle measured on 2026-12-26, distances have the
errors of the depth model, and some presses do nothing. Everything here is synthetic: it
checks the machinery, it does not show how well the real car drives.
"""
import json
import math
import sys
import tempfile
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "host"), str(HERE)]
from depth_view import BUTTONS, choose, possible                    # noqa: E402
from drive_steps import GAIN, LONGEST_MS, SLOWING                               # noqa: E402
from learn import learn, load                                       # noqa: E402
from world import Room                                              # noqa: E402


def big(seed):
    """Rooms of world.py are 2 to 3.6 m wide. This car needs more: everything twice as large."""
    room = Room(seed)
    room.s *= 2
    room.w, room.h = 2 * room.w, 2 * room.h
    r = room.rng
    while True:
        room.pose = np.array([r.uniform(.3, room.w - .3), r.uniform(.3, room.h - .3), r.uniform(-math.pi, math.pi)])
        if room.clearance(room.pose) > .3:
            return room


def see(room, pose):
    r = room.rng
    ahead = np.clip(room.profile(pose) * r.normal(1, .15, 20) * (1.4 if r.random() < .07 else 1), .28, 3)
    front, rear = (room.range_mm(pose, back, far, 10**6) for back, far in ((False, 2500), (True, 1300)))
    return ahead, *(math.inf if mm > 9000 or mm < 0 else mm / 1000 for mm in (front, rear))


def press(room, pose, action, ms):
    """(new pose, touched something)."""
    r = room.rng
    if r.random() < .12:
        return pose, False
    if ms > LONGEST_MS:         # such a press ends as soon as the car moves, about 0.3 m in all
        ms = 600
    v = GAIN / 1.2 * max(0, ms - 60) / 1000
    metres = v * ms / 2000 + v * v / 2 / SLOWING
    radius = r.uniform(1.2, 5)
    for _ in range(int(metres / .02)):
        pose = room.move(pose, action, .02, radius)
        if room.clearance(pose) <= .004:
            return room.move(pose, {"F": "B", "B": "F"}[action[0]], .04), True
    return pose, False


def cell(pose):
    return int(pose[0] // .4), int(pose[1] // .4)


def teacher(room, pose, can, last, been, ahead=7):
    """Tries every press on the true map, goes on by the rules, and prefers new ground."""
    worth = {}
    for a in can:
        q, before, new = pose, last, set()
        for k in range(ahead):
            b, ms = a, can[a]
            if k:
                b, ms, _ = choose(np.clip(room.profile(q), .28, 3), .05, math.inf, math.inf, before)
                if b == "STOP":
                    break
            for _ in range(int(.5 / .05)):
                n = room.move(q, b, .05, 2.2)
                if room.clearance(n) < .1:
                    break
                q = n
                new.add(cell(q))
            before = b
        worth[a] = len(new - been) + (.5 if a == choose_like(last) else 0)
    return max(worth, key=worth.get)


def choose_like(last):
    """The press that goes on with the turn already begun."""
    return dict(BR="FL", BL="FR").get(last, last)


def drive(seed, steps, lessons=None, folder=None, explore=0):
    room, last, rows, taught, backs = big(seed), None, [], {}, 0
    pose, bumps, stuck, been = room.pose, 0, False, set()
    for n in range(steps):
        ahead, front, rear = see(room, pose)
        action, ms, why = choose(ahead, .05, front, rear, last, lessons, backs)
        if action == "STOP":
            stuck = True
            break
        if explore and room.rng.random() < explore:
            can = possible(ahead, .05, front, rear, backs)
            action = str(room.rng.choice(sorted(can)))
            ms = can[action]
        rows.append(dict(step=n, action=action, ms=ms, last=last, backs=backs, rough=.05, ahead=ahead.round(2).tolist(),
                         front=None if math.isinf(front) else front, rear=None if math.isinf(rear) else rear))
        if folder:
            right = teacher(room, pose, possible(ahead, .05, front, rear, backs), last, been)
            taught[n] = "ok" if right == action else right
        pose, bump = press(room, pose, action, ms)
        bumps, last, backs = bumps + bump, action, backs + 1 if action[0] == "B" else 0
        been.add(cell(pose))
    if folder:
        folder.mkdir()
        (folder / "steps.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        (folder / "lessons.json").write_text(json.dumps(taught))
    return dict(steps=len(rows), bumps=bumps, stuck=stuck, ground=len(been))


def total(runs):
    return {k: int(sum(r[k] for r in runs)) for k in runs[0]}


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    with tempfile.TemporaryDirectory() as d:
        print("taught", total([drive(500 + i, 40, folder=Path(d) / f"{i:03d}") for i in range(12)]))
        print("learn", learn(d, Path(d) / "lessons-model.json"))
        for name in ("rules", "learned"):
            f = Path(d) / "lessons-model.json"
            if name == "rules" or f.exists():
                print(name, total([drive(900 + i, 60, load(f) if name == "learned" else None) for i in range(n)]), flush=True)
