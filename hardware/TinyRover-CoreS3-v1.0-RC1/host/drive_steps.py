"""Take up to four short steps, then stop so that someone can look at the picture.

    drive_steps.py --watching --captures DIR F:200 FL:250

The rover times every step and enforces its own range limits. This adds wider
ones and stops at the first surprise. Nothing here sees what is beside the
rover: whoever chooses the steps must look at the picture first, and a person
must be next to the rover.
"""
import argparse
import json
import re
from pathlib import Path

from self_check import MAX_YAW_DEG, Abort
from turn_check import LEFT, MAX_TURN_DEG, TURNED_DEG, TurnCheck

FRONT_MM = 450          # room that must be left after a forward step
REAR_MM = 450           # and behind, after a backward step
FASTEST = .65           # mm per ms once it moves
MOST_STEPS = 4
ACTIONS = ("F", "B", *LEFT)


def plan(words):
    steps = []
    for word in words:
        m = re.fullmatch(r"([A-Z]{1,2}):([0-9]{2,3})", word)
        if not m or m[1] not in ACTIONS or not 50 <= int(m[2]) <= 300:
            raise ValueError("expected steps like F:200, 50 to 300 ms")
        steps.append((m[1], int(m[2])))
    if not 1 <= len(steps) <= MOST_STEPS:
        raise ValueError(f"one to {MOST_STEPS} steps")
    return steps


class DriveSteps(TurnCheck):
    start_mm = (0, 4000)

    def __init__(self, steps, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.plan = steps

    def train(self, here, result):
        if not self.limit:
            raise Abort("this needs firmware that times its own steps")
        for action, ms in self.plan:
            travel = FASTEST * max(0, ms - 60)
            if action[0] == "F" and here - travel < FRONT_MM:
                raise Abort(f"only {here:.0f} mm ahead")
            if action[0] == "B":
                e = self.latest()
                self.rear_clear(e)
                if self.front(e, "rear") - travel < REAR_MM:
                    raise Abort(f"only {self.front(e, 'rear')} mm behind")
            before = here
            here, step, e = self.drive(action, ms)
            self.record(dict(step, front_mm=here, rear_mm=self.front(e, "rear"), picture=e.get("seq")), e)
            yaw = step["yaw_deg"]
            if abs(yaw) > (MAX_TURN_DEG if action in LEFT else MAX_YAW_DEG) or yaw * LEFT.get(action, 0) < -TURNED_DEG:
                raise Abort("turned too far or the wrong way")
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
