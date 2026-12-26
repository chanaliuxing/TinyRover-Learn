"""Learn how far each short steering press turns the rover today.

The gyro measures the turn. The front range against a flat wall gives the
distance, and with it the turning radius. Steps go out and back along the same
arcs, so the rover stays within a few centimetres of where it was put. Someone
must watch it. Pictures stay slow: nothing here needs them.
"""
import argparse
import json
import math
import statistics
import time
from pathlib import Path

from body import Body
from self_check import KEEP_MM, MARGIN_MM, REAR_KEEP_MM, Abort, SelfCheck

LEFT = {"FL": 1, "BL": -1, "FR": -1, "BR": 1}       # heading, left positive
NOSE_MM = 100           # range sensor ahead of the middle of the car
HEADING_DEG = 25        # never farther than this from where it started
BACK_SLACK_MM = 60      # how far behind the starting point it may end
TURNED_DEG = 2
MAX_TURN_DEG = 45
MAX_MOVE_MM = 300
EACH = 4                # training steps per action
EXAM_DEG = (5, 10)
EXAM_LIMIT_DEG = 2.5    # the exam passes when the median model error is within this


def radii(steps):
    """Turning radius per action in mm, from (action, ms, front before/after, heading before/after).

    The wall is never exactly square to the start, which makes one side look
    faster than the other. The motor is the same for both, so take the wall
    angle that makes the distances agree best. Ranges off a slanted wall are
    rough: good to perhaps 15 percent.
    """
    best = None
    for degrees in range(-12, 13):
        body, rows = Body(), []
        for a, ms, r0, r1, h0, h1 in steps:
            at = [(r + NOSE_MM) * math.cos(math.radians(h + degrees)) for r, h in ((r0, h0), (r1, h1))]
            way = 1 if a[0] == "F" else -1
            mm = way * (at[0] - at[1]) / math.cos(math.radians((h0 + h1) / 2 + degrees))
            rows.append((a, ms, mm, math.radians((h1 - h0) * LEFT[a])))
            body.add(a[0], ms, mm)
        if len(body.fit) < 2:
            continue
        error = sum((body.predict(a[0], ms) - mm) ** 2 for a, ms, mm, _ in rows)
        if best is None or error < best[0]:
            best = error, degrees, body, rows
    if best is None:
        return {}, None, {}
    _, degrees, body, rows = best
    out = {}
    for a in LEFT:
        mine = [(body.predict(a[0], ms), turn) for b, ms, _, turn in rows if a == b]
        square = sum(t * t for _, t in mine)
        if square:
            out[a] = round(sum(d * t for d, t in mine) / square)
    return out, degrees, body.summary()


class TurnCheck(SelfCheck):
    eco, window, fresh_ns, start_mm = True, 6, 500_000_000, (850, 1500)

    def turn(self, action, ms, here):
        after, result, e = self.drive(action, ms)
        before, self.heading = self.heading, self.heading + result["yaw_deg"]
        self.record(dict(result, heading_deg=round(self.heading, 1), front_mm=after), e)
        moved = self.along(here, before) - self.along(after, self.heading)
        turned = result["yaw_deg"] * LEFT.get(action, 0)
        if turned < -TURNED_DEG:
            raise Abort("turned the wrong way")
        if abs(result["yaw_deg"]) > MAX_TURN_DEG or abs(moved) > MAX_MOVE_MM:
            raise Abort("moved or turned too far")
        # Farther than a fast rover could go is as wrong as the wrong way.
        most = .65 * max(0, result["driven_ms"] - 60) + 60
        if action in LEFT and not -40 <= moved * (1 if action[0] == "F" else -1) <= most:
            raise Abort("the front range disagrees: did something move in front?")
        if action in LEFT:
            self.log.append((action, result["driven_ms"], here, after, before, self.heading))
        return after, turned

    @staticmethod
    def along(mm, heading):
        return (mm + NOSE_MM) * math.cos(math.radians(heading))

    def train(self, here, result):
        if not self.limit:
            raise Abort("this needs firmware that times its own steps")
        self.heading, self.log = 0., []
        body, origin = Body(actions=LEFT), here + NOSE_MM
        self.pictures, began, battery = 0, time.monotonic(), self.rows[-1].get("battery")

        self.rear_clear(self.latest())
        result["steering_alone_deg"] = {}
        for a in "LR":                          # does steering without driving move it?
            here, _ = self.turn(a, 200, here)
            result["steering_alone_deg"][a] = self.steps[-1]["yaw_deg"]

        def go(action, ms):
            nonlocal here
            guess = body.predict(action, ms)
            turn = .1 * max(0, ms - 80) if guess is None else guess
            travel = .65 * max(0, ms - 80)      # a fast rover
            heading = self.heading + LEFT[action] * turn
            if abs(heading) > max(HEADING_DEG, abs(self.heading)):
                return None
            e = self.latest()
            if action[0] == "F":
                if here - travel < KEEP_MM + MARGIN_MM:
                    return None
            else:
                rear = self.front(e, "rear")
                if rear is None:
                    raise Abort("something behind, or rear range lost")
                if self.along(here, self.heading) + travel * .75 > origin + BACK_SLACK_MM or rear - travel < REAR_KEEP_MM:
                    return None
            here, turned = self.turn(action, ms, here)
            driven = self.steps[-1]["driven_ms"]
            said = body.predict(action, driven)
            self.steps[-1]["predicted_deg"] = None if said is None else round(said, 1)
            body.add(action, driven, turned)
            return turned

        base = None
        count = dict.fromkeys(LEFT, 0)
        for ms in (150, 200, 250, self.limit):
            turned = go("FL", ms)
            if turned is None:
                raise Abort("not enough room ahead")
            count["FL"] += 1
            if turned > TURNED_DEG:
                base = ms
                break
        if base is None:
            raise Abort("no turn: check the steering, or charge the drive battery")
        lengths = [min(self.limit, base + x) for x in (100, 0, 150, 50)]
        while min(count.values()) < EACH:
            # Fewest first. Among those, the one that brings it back towards the start.
            order = sorted((a for a in LEFT if count[a] < EACH + 2),
                           key=lambda a: (count[a], self.heading * LEFT[a]))
            for a in order:
                if go(a, lengths[count[a] % len(lengths)]) is not None:
                    count[a] += 1
                    break
            else:
                raise Abort("no room to turn in any direction")
        result["trained"] = self.summary(body)
        exam = []
        for degrees in EXAM_DEG:
            left = list(LEFT)
            while left:
                for a in sorted(left, key=lambda a: self.heading * LEFT[a]):
                    # A weak battery may not reach the larger turn in one press.
                    target = round(degrees * min(1, .9 * (body.predict(a, self.limit) or 0) / EXAM_DEG[-1]), 1)
                    ms = body.press_for(a, target, self.limit)
                    if ms is not None and go(a, max(50, ms)) is not None:
                        s = self.steps[-1]
                        exam.append(dict(action=a, target_deg=target, turned_deg=round(s["yaw_deg"] * LEFT[a], 1),
                                         predicted_deg=s["predicted_deg"]))
                        left.remove(a)
                        break
                else:
                    exam += [dict(action=a, skipped=True) for a in left]
                    break
        done = [x for x in exam if x.get("predicted_deg") is not None]
        radius, wall, speed = radii(self.log)
        result.update(exam=exam, body=self.summary(body), history=body.steps, radius_mm=radius,
                      wall_deg=wall, speed=speed, battery=[battery, self.rows[-1].get("battery")],
                      pictures_per_s=round(self.pictures / (time.monotonic() - began), 1))
        if len(done) < 6:
            raise Abort("too few exam steps")
        result["model_error_deg"] = round(statistics.median(abs(x["predicted_deg"] - x["turned_deg"]) for x in done), 1)
        result["target_error_deg"] = round(statistics.median(abs(x["target_deg"] - x["turned_deg"]) for x in done), 1)
        result["ok"] = result["model_error_deg"] <= EXAM_LIMIT_DEG and set(body.fit) == set(LEFT)

    @staticmethod
    def summary(body):
        return {a: dict(startup_ms=s, deg_per_s=round(v * 1000), steps=len(body.steps[a]))
                for a, (s, v) in body.fit.items()}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--captures", type=Path, required=True)
    p.add_argument("--port", type=int, default=18788)
    p.add_argument("--watching", action="store_true", required=True,
                   help="confirm that someone is next to the rover and can cut its power")
    p.add_argument("--log", type=Path, help="append the result to this file, to compare days")
    a = p.parse_args()
    outcome = TurnCheck(a.port, a.captures).run(train=True)
    print(json.dumps({k: v for k, v in outcome.items() if k not in ("steps", "history")}))
    if a.log:
        with a.log.open("a") as f:
            f.write(json.dumps(dict(outcome, at=time.strftime("%Y-%m-%d %H:%M:%S"))) + "\n")
