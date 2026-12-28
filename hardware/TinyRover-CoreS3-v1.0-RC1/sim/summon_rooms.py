"""host/summon.py in made-up rooms with a person in them. No pictures, no vehicle, no firmware.

    summon_rooms.py [ROOMS [FIRST [HIT [noswing|blind]]]]     HIT: chance that one picture finds a person in view

The car, its late starts, roll-out, wide circle and ranges are those of roam_rooms.py, held to 0.4 m/s
as asked of the firmware in docs/Summon.md. A small stand-in plays the firmware: it cuts the motors
when the ranges say so or when no wish came for 0.7 s. HIT .5 is what recordings showed for the
detector built into macOS; its false alarms, 2 % of the pictures here, are a guess. Synthetic:
it shows that the rules fit together, not how the real car behaves near real people.
"""
import collections
import math
import sys

import numpy as np

from wide_turns import big                      # also puts host/ on the path
from autopilot import HALF_LONG
from depth_view import FAR, clear
from summon import STOP_M, Summon
from world import box

TICK, PICTURE, LATE, WISH_LATE = 20, 200, 280, 60       # ms: pictures 5 a second, known 0.28 s later
KINDS = "still", "walks", "hidden", "leaves", "crowd", "comes"
FASTEST = .4
VIEW = math.radians(32)


class Person:
    def __init__(self, at):
        self.at, self.to, self.speed = np.array(at, float), None, 0.

    def walk(self):
        if self.to is None:
            return
        gap = self.to - self.at
        far = math.hypot(*gap)
        if far < .03:
            self.to = None
            return
        self.at = self.at + gap / far * min(far, self.speed * TICK / 1000)

    def legs(self):
        return np.array(box(self.at[0], self.at[1] - .1, .05, .05, 0) + box(self.at[0], self.at[1] + .1, .05, .05, 0))


def free_spot(room, r, near=None, least=0, most=99):
    walls = room.s
    for _ in range(4000):
        p = np.array([r.uniform(.35, room.w - .35), r.uniform(.35, room.h - .35)])
        if near is not None and not least <= math.hypot(*(p - near)) <= most:
            continue
        if room.clearance(np.array([*p, 0.])) > .15 and room.clearance(np.array([*p, 1.57])) > .15:
            return p
    return None


def in_view(room, pose, person):
    """(degrees left positive, metres from the camera) or None: outside the picture or behind something."""
    eye = pose[:2] + HALF_LONG * np.array([math.cos(pose[2]), math.sin(pose[2])])
    gap = person.at - eye
    way = (math.atan2(gap[1], gap[0]) - pose[2] + math.pi) % (2 * math.pi) - math.pi
    far = math.hypot(*gap)
    if abs(way) > VIEW or far < .15:
        return None
    t = room.hits(eye[0], eye[1], np.array([gap[0]]), np.array([gap[1]]))       # 1 is the person
    return None if t.min() < .97 else (math.degrees(way), max(.05, far * math.cos(way) - .05))


def drive(seed, kind, hit, swings=True, blind=False):
    room = big(seed)
    r = room.rng
    pose = room.pose
    for _ in range(300):                        # the person called it: in front of it, 1.5 to 4 m away
        at = free_spot(room, r, pose[:2], 1.5, 4)
        if at is not None:
            pose = np.array([*pose[:2], math.atan2(*(at - pose[:2])[::-1]) + r.uniform(-.45, .45)])
            if in_view(room, pose, Person(at)) and room.range_mm(pose, False, 2500, 10**6) > 1200:
                break
        pose = np.array([*free_spot(room, r), 0.])
    else:
        return None
    me = Person(at)
    people = [me]
    if kind == "crowd":
        other = free_spot(room, r, at, .8, 3)
        people += [Person(other)] if other is not None else []
    s, base = Summon(), room.s
    s.session = "s"
    assert s.command(dict(v=1, session="s", intent="come", id="a", age_ms=100), 0) == "accepted"
    weak, radius = r.uniform(.75, 2.3), r.uniform(1.2, 4)       # 0.5 to 1.5 m/s in each second
    v = went = 0.
    cover_until = 0
    hardest = 0.
    way = run = 0
    known, shown, wishes = [], [], []
    touched = walked_into = 0
    closest, t = math.inf, 0
    event = r.uniform(1500, 5000)
    while t < 65000:
        if t >= event:
            event = math.inf
            if kind == "walks" or kind == "crowd":
                p = people[-1]
                p.to, p.speed = free_spot(room, r, p.at, .8, 3), r.uniform(.4, 1.2)
            elif kind == "leaves":
                me.at, me.to = np.array([-50., -50.]), None
            elif kind == "comes":               # walks up to the car itself
                me.to, me.speed = pose[:2] + .35 * (me.at - pose[:2]) / math.hypot(*(me.at - pose[:2])), .8
            elif kind == "hidden":              # something is put between them for 4 s
                gap = me.at - pose[:2]
                if math.hypot(*gap) > 1.3:
                    c = pose[:2] + gap * .75
                    base = np.r_[base, np.array(box(*c, .02, .3, math.atan2(gap[1], gap[0])))]
                    cover_until = t + 4000
        if kind == "hidden" and event == math.inf and len(base) > len(room.s0) and t >= cover_until:
            base = room.s0
        for p in people:
            p.walk()
        room.s = base
        if not hasattr(room, "s0"):
            room.s0 = base
        views = [in_view(room, pose, p) for p in people] if t % PICTURE == 0 else []
        room.s = np.r_[(base, *(p.legs() for p in people))]
        # what the rover and the console know
        if t % 80 == 0:
            f, b = (room.range_mm(pose, back, far, 10**6) for back, far in ((False, 2500), (True, 1300)))
            known.append((t, *(math.inf if x > 9000 else .04 if x < 0 else x / 1000 for x in (f, b))))
        if t % PICTURE == 0:
            things = [dict(name="person", degrees=x[0] + r.normal(0, 2), metres=max(.05, x[1] * r.normal(.95, .15)))
                      for x in views if x and r.random() < hit]
            if r.random() < .02:
                things.append(dict(name="person", degrees=r.uniform(-30, 30), metres=r.uniform(.3, 3)))
            ahead = np.clip(room.profile(pose) * r.normal(.93, .13, 20), .28, 3)
            shown.append((t, sorted(things, key=lambda x: x["metres"]), ahead))
        while shown and t - shown[0][0] >= LATE:
            at_ms, things, ahead = shown.pop(0)
            s.picture(at_ms, things)
            free = [clear(ahead, a) for a in ("FL", "F", "FR")]
        _, front, rear = next((k for k in reversed(known) if t - k[0] >= 100), known[0])
        if blind:                               # to see that touches are counted at all
            front, free = math.inf, None
        if t % 100 == 0:
            w = s.step(t, front, rear, free if t > LATE else None)
            if w["way"] == "back" and not swings:
                w["way"] = "stand"
            wishes.append((t + WISH_LATE + (r.uniform(0, 1500) if r.random() < .02 else 0), w))     # now and then the link hangs
        if room.clearance(pose) <= .004:        # before the car moved: the person came to it
            walked_into += 1
        # the firmware's part
        due = [x for x in wishes if x[0] <= t]
        wish = due[-1][1] if due and t - due[-1][0] < 700 else dict(way="stand", steer=0)
        order = dict(ahead=1, back=-1).get(wish["way"], 0)
        if order > 0 and front < STOP_M + abs(v) * .98 or order < 0 and rear < .25 + abs(v) * .98 or order * v < 0:
            order = 0
        if order and (order == way or v == 0):
            way, run = order, run + TICK
            if run > (150 if way > 0 else 500):
                v = v + way * .65 * weak * TICK / 1000 if abs(v) < FASTEST else v
        else:
            run = 0
            v = v - math.copysign(min(abs(v), .47 * TICK / 1000), v) if v else 0.
        if v:
            steer = wish["steer"] if order else 0
            a = ("F" if v > 0 else "B") + {1: "L", 0: "", -1: "R"}[steer if v > 0 else -steer]      # nose to `steer`
            new = room.move(pose, a, abs(v) * TICK / 1000, radius)
            went += abs(v) * TICK / 1000
        else:
            new = pose
        if room.clearance(new) <= .004 < room.clearance(pose):
            legs, room.s = room.s, base
            thing = room.clearance(new) <= .004
            room.s = legs
            if v:
                touched += not thing
                hardest = max(hardest, abs(v))
                if thing:
                    return dict(end="hit a thing", person=touched, met=walked_into, thing=1, back=int(v < 0), hard=0., closest=closest, s=t / 1000, went=went)
                v = 0.
            new = pose
        pose = new
        nose = pose[:2] + HALF_LONG * np.array([math.cos(pose[2]), math.sin(pose[2])])
        gap = min(math.hypot(*(p.at - nose)) - .05 for p in people)
        if v:
            closest = min(closest, gap)
        if not s.active() and v == 0:
            break
        t += TICK
    end = s.state
    if end == "arrived" and math.hypot(*(me.at - nose)) > 1.6:
        end = "arrived, but not at the caller"
    return dict(end=end, why=s.why, person=int(touched > 0), met=int(walked_into > 0), thing=0, back=0, hard=hardest, closest=closest, s=t / 1000, went=went)


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 60
    first = int(sys.argv[2]) if len(sys.argv) > 2 else 5000
    hit, swings = float(sys.argv[3]) if len(sys.argv) > 3 else .5, "noswing" not in sys.argv
    blind = "blind" in sys.argv
    for kind in KINDS:
        runs = [x for i in range(n) if (x := drive(first + i, kind, hit, swings, blind))]
        ends = collections.Counter(x["end"] + (":" + x["why"] if x.get("why") else "") for x in runs)
        near = [x["closest"] for x in runs if x["closest"] < 9]
        print(f"hit {hit} {kind:7} {len(runs)} rooms | drove into a person {sum(x['person'] for x in runs)} (fastest {max(x['hard'] for x in runs):.2f} m/s), person walked into it {sum(x['met'] for x in runs)}, thing {sum(x['thing'] for x in runs)}"
              f" (backward {sum(x['back'] for x in runs)}) | closest to a person while moving p0/p10/p50",
              np.quantile(near, [0, .1, .5]).round(2) if near else "-", "| median s", round(float(np.median([x['s'] for x in runs]))), "|", dict(ends), flush=True)
