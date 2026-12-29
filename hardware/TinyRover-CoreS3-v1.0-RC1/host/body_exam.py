"""Offline comparison of straight presses from completed self_check --train summaries.

See docs/Body-Exam.md. No controller, picture reader or model publication.
"""
import argparse
import json
import math
import statistics
import sys
import zlib
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # Deck runs with python -I

from body import Body, MAX_PRESS_MS
from event_log import open_log

GROUPS = ("old", "recent", "exam")
MINIMUM = 5
LIMIT_MM = 10      # self_check.EXAM_LIMIT_MM


def inspect_roam(folder):
    """Count observed presses only. A ROAM leg can include several presses and coasting."""
    counts = Counter()
    previous = None
    try:
        with open_log(folder) as log:
            for line in log:
                row = json.loads(line)
                if row.get("type") not in ("state", "frame") or row.get("mode") != "ROAM":
                    continue
                action = row.get("active")
                if action not in ("F", "B", "FL", "FR", "BL", "BR"):
                    continue
                key = row["epoch"], row["session"], row["id"]
                if key != previous:
                    counts[action if len(action) == 1 else "turn"] += 1
                    previous = key
    except (OSError, EOFError, zlib.error, ValueError, AttributeError, KeyError, TypeError):
        return {"status": "unreadable", "samples": 0}
    return {"status": "no_fixed_reference" if counts else "no_roam_presses",
            "observed": dict(counts), "samples": 0}


def bounded(value, low, high):
    return type(value) in (int, float) and low <= value <= high and math.isfinite(value)


def session(row):
    """A completed floor check. Include completed exams that missed their error target."""
    if (not isinstance(row, dict) or row.get("why") or type(row.get("ok")) is not bool
            or row.get("synthetic") or row.get("bench") or row.get("split") == "bench"
            or not isinstance(row.get("exam"), list) or not isinstance(row.get("history"), dict)
            or not isinstance(row.get("steps"), list) or not row["steps"]):
        raise ValueError("not a completed training check")
    at = datetime.strptime(row["at"], "%Y-%m-%d %H:%M:%S")
    history = {"F": [], "B": []}
    steps = []
    before = None
    for step in row["steps"]:
        side, ms, mm = step["action"], step["driven_ms"], step["moved_mm"]
        front = step["front_mm"]
        if (side not in history or type(ms) is not int or not 0 < ms <= MAX_PRESS_MS
                or type(mm) is not int or not -10 <= mm <= 300 or not bounded(front, 350, 2000)
                or not bounded(step["yaw_deg"], -15, 15) or not bounded(step["gyro_lost_ms"], 0, 500)):
            raise ValueError("unreliable press")
        start = front + (mm if side == "F" else -mm)
        if (before is None and not 699.5 <= start <= 1500.5) or (before is not None and abs(start - before) > .5):
            raise ValueError("inconsistent board readings")
        before = front
        history[side].append([ms, mm])
        steps.append((side, ms, mm))
    scored = [(e["action"], e["moved_mm"]) for e in row["exam"] if not e.get("skipped")]
    if len(scored) < 4 or scored != [(a, d) for a, _, d in steps[-len(scored):]]:
        raise ValueError("incomplete exam")
    if history != row["history"] or not all(history.values()):
        raise ValueError("incomplete or inconsistent history")
    return at, tuple(steps)


def compare(side, old, current, recent, exam):
    """Both fits are frozen. All three estimates see exactly the same actual press lengths."""
    train = old.steps[side]
    updated = current.steps[side]
    new = [(t, d) for a, t, d in recent if a == side]
    test = [(t, d) for a, t, d in exam if a == side]
    result = dict(old=len(train), recent=len(new), exam=len(test), status="short")
    if min(len(train), len(updated), len(new), len(test)) < MINIMUM:
        return result
    # An unvaried press cannot identify both a startup delay and a speed.
    def enough(rows):
        times = [t for t, _ in rows]
        return max(times) - min(times) >= 50 and sum(d > 10 for _, d in rows) >= 3

    if side not in old.fit or side not in current.fit or not all(map(enough, (train, updated, new, test))):
        return dict(result, status="unreliable")
    limits = [(min(t for t, _ in rows), max(t for t, _ in rows)) for rows in (train, updated)]
    if any(not low <= t <= high for t, _ in test for low, high in limits):
        return dict(result, status="outside_trained_range")

    def errors(predict):
        values = [abs(predict(t) - d) for t, d in test]
        return dict(median_mm=statistics.median(values), worst_mm=max(values))

    def display(errors_mm):
        return {name: round(value, 2) for name, value in errors_mm.items()}

    rule = errors(lambda t: t * .5)      # self_check.train's fixed allowance before the first fit
    prior = errors(lambda t: old.predict(side, t))
    candidate = errors(lambda t: current.predict(side, t))
    better = (candidate["median_mm"] <= LIMIT_MM
              and candidate["median_mm"] < min(rule["median_mm"], prior["median_mm"])
              and candidate["worst_mm"] <= min(rule["worst_mm"], prior["worst_mm"]))
    return dict(result, status="improved" if better else "not_proven", rule=display(rule),
                prior=display(prior), candidate=display(candidate), fit=current.summary()[side])


def evaluate(groups, *, floor_board=False):
    """groups maps each role to [(place, log_path), ...]. Never echo paths or raw data."""
    if not floor_board:
        return {"status": "unconfirmed_floor_board"}
    seen, places, batches = set(), set(), {}
    last = None
    for role in GROUPS:
        runs = []
        for place, path in groups.get(role, ()):
            name = place.strip().casefold()
            if not name or (role == "exam" and name in places):
                return {"status": "invalid_place"}
            if role != "exam":
                places.add(name)
            try:
                with Path(path).open(encoding="utf-8") as source:
                    for line in source:
                        at, steps = session(json.loads(line))
                        if steps in seen:
                            return {"status": "duplicate"}
                        seen.add(steps)
                        runs.append((at, steps))
            except (OSError, KeyError, AttributeError, TypeError, ValueError, OverflowError):
                return {"status": "invalid_check", "group": role}
        if not runs:
            return {"status": "short", "group": role}
        batches[role] = []
        for at, steps in sorted(runs):
            if last is not None and at <= last:
                return {"status": "bad_chronology"}
            last = at
            batches[role].extend(steps)
    old = Body(batches["old"])
    current = Body(batches["old"] + batches["recent"])
    results = {a: compare(a, old, current, batches["recent"], batches["exam"]) for a in "FB"}
    return {"status": "improved" if all(v["status"] == "improved" for v in results.values()) else "not_proven",
            "directions": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for role in GROUPS:
        parser.add_argument("--" + role, action="append", nargs=2, metavar=("PLACE", "LOG"), default=[])
    parser.add_argument("--floor-board", action="store_true",
                        help="all summaries are real floor trials against a fixed board with this rover")
    parser.add_argument("--roam", type=Path, action="append", default=[], help="one capture directory, counts only")
    args = parser.parse_args()
    result = evaluate(vars(args), floor_board=args.floor_board)
    if args.roam:
        result["roam"] = [inspect_roam(folder) for folder in args.roam]
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
