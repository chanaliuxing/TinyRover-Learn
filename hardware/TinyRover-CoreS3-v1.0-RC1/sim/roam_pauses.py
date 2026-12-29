"""Offline V36 relay intervals from one sealed recording. Never estimates time at rest.

Link.h: ms is the status clock, start/end/id belong to Gate, speed is an estimate.
Only consecutive observed drive -> STOP -> drive transitions are scored. A range
snapshot can corroborate a wait, never establish why the relay opened.
"""
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
from drive_labels import MASK, after
from event_log import NAME, PACKED, open_log

FWD = ("F", "FL", "FR")
BACK = ("B", "BL", "BR")
EXITS = ("complete", "stuck", "impact", "no_room", "range_lost", "imu_stale", "tilt", "link_timeout")
MAX_STEP = 200  # conservative observation limit as in outcomes.py, not a vehicle threshold


def uint(n):
    return type(n) is int and 0 <= n <= MASK


def observation(e):
    """Gate.h decodes no-return status codes as open. Do not equate -1 mm with stale."""
    front, rear = e.get("front"), e.get("rear")
    fs, rs = e.get("front_status"), e.get("rear_status")
    if not all(isinstance(p, list) and len(p) == 2 and type(p[0]) is int and uint(p[1])
               for p in (front, rear)) or type(fs) is not int or type(rs) is not int:
        return "unknown"
    ages = [after(e["ms"], p[1]) for p in (front, rear)]
    if min(ages) < 0:
        return "unknown"
    if max(ages) >= 220:
        return "range_expired"
    if rs < 0 or (front[0] <= 0 and fs not in (0, 2, 7)):
        return "range_invalid"
    r = e["roam"]
    if r.get("phase") == 1 and type(r.get("speed")) is int and r["speed"] > 0:
        return "coast_possible"
    return "unknown"


def intervals(rows, report):
    prev = off = None
    evidence = set()
    for e in rows:
        if (not all(uint(e.get(k)) for k in ("ms", "id", "start", "end"))
                or e.get("active") not in FWD + BACK + ("STOP",)
                or e.get("gap") or e.get("fresh", "fresh") != "fresh"
                or (e["type"] == "frame" and (e.get("fresh") != "fresh" or e.get("gap") != 0))
                or not 0 <= after(e["ms"], e["start"]) <= 120000):
            report["missing"] += 1
            prev = off = None
            continue
        if prev is not None:
            dt = after(e["ms"], prev["ms"])
            action = e["active"]
            if not 0 <= dt <= MAX_STEP:
                report["missing"] += 1
                off = None
            elif action == "STOP":
                # While released, Gate keeps the preceding action ID and start.
                if (e["id"] != prev["id"] or e["start"] != prev["start"]
                        or (prev["active"] == "STOP" and e["end"] != prev["end"])
                        or (prev["active"] != "STOP" and not 0 <= after(e["ms"], e["end"]) <= dt)):
                    report["missing"] += 1
                    off = None
                elif prev["active"] in FWD:
                    if e.get("last") != prev["active"]:
                        report["missing"] += 1
                    else:
                        off = e["end"]
                        evidence.clear()
                if off is not None:
                    evidence.add(observation(e))
            elif off is not None:
                gap = after(e["start"], off)
                if (e["id"] == ((prev["id"] + 1) & MASK) and e["end"] == off
                        and 0 <= after(e["ms"], e["start"]) <= dt and 0 < gap <= 120000):
                    hint = next((k for k in ("range_expired", "range_invalid") if k in evidence),
                                "coast_possible" if evidence == {"coast_possible"} and action in FWD else "unknown")
                    key = "forward_forward" if action in FWD else "forward_back"
                    report[key].append(dict(last_push_ms=after(off, prev["start"]), off_ms=gap, observed=hint))
                else:
                    report["missing"] += 1
                off = None
            elif prev["active"] in FWD and (e["end"] != prev["end"] or
                    (e["id"] - prev["id"]) & MASK > 1):
                report["missing"] += 1  # an unseen STOP cannot be timed from packet spacing
        prev = e
    if off is not None:
        report["missing"] += 1


def analyse(events):
    report = dict(forward_forward=[], forward_back=[], between_runs_ms=[], exits=Counter(), missing=0)
    runs, exits = {}, {}
    continuous, ended, pending, identity = False, None, None, None
    current = None
    for e in events:
        kind = e["type"]
        if kind == "nonstop_start":
            continuous, ended, pending = True, None, None
        elif kind == "nonstop_end":
            continuous, ended, pending = False, None, None
        elif kind == "roam_end" and continuous:
            ended = (e.get("gesture"), e.get("logged_ns"))
            pending = None
        elif kind == "roam_start":
            pending = None
            if continuous and ended:
                before, end = ended
                start, nxt = e.get("logged_ns"), e.get("gesture")
                if (runs and before == next(reversed(runs)) and uint(nxt) and nxt not in runs
                        and type(start) is type(end) is int and start > end):
                    pending = (nxt, (start - end) // 1000000)
                else:
                    report["missing"] += 1
            ended = None
        if kind not in ("state", "frame"):
            continue  # cmd.action=STOP is also the default payload for ROAM renewals
        here = e.get("epoch"), e.get("session")
        if not here[0] or not uint(here[1]) or (identity and here != identity):
            raise ValueError("ambiguous recording")
        identity = here
        r = e.get("roam") or {}
        run, at = r.get("run"), r.get("at")
        if not uint(run) or not run or not uint(at):
            if e.get("mode") == "ROAM":
                raise ValueError("missing run clock")
            continue
        if e.get("mode") == "ROAM":
            if run in exits or (run in runs and (run != current or runs[run][0]["roam"]["at"] != at)):
                raise ValueError("ambiguous run")
            if run not in runs:
                if pending and pending[0] == run:
                    report["between_runs_ms"].append(pending[1])
                elif pending:
                    report["missing"] += 1
                pending = ended = None
            current = run
            runs.setdefault(run, []).append({k: e[k] for k in
                ("type","ms","id","active","last","start","end","front","rear","front_status","rear_status",
                 "fresh","gap","roam") if k in e})
        elif e.get("mode") in ("LOCK", "WEB_BENCH", "LOCAL") and run in runs and runs[run][0]["roam"]["at"] == at:
            current = None
            if not r.get("why"):
                continue
            why = r["why"] if r["why"] in EXITS else "unknown"
            last = runs[run][-1].get("ms")
            if not uint(last) or not uint(e.get("ms")) or after(e["ms"], last) < 0:
                report["missing"] += 1
                why = "unknown"
            exits[run] = why if exits.get(run, why) == why else "unknown"
    if not runs:
        report["missing"] += 1
    for run, rows in runs.items():
        intervals(rows, report)
        report["exits"][exits.get(run, "unknown")] += 1
    return report


def sealed(folder):
    folder = Path(folder)
    if (folder.is_symlink() or not any((folder / m).is_file() and not (folder / m).is_symlink()
                                      for m in ("DONE", "EXPERIENCE_CLOSED"))
            or any((folder / f).is_symlink() for f in (NAME, PACKED))):
        raise ValueError("not sealed")
    with open_log(folder) as stream:
        return analyse(json.loads(line) for line in stream)


if __name__ == "__main__":
    try:
        print(json.dumps(sealed(sys.argv[1]), sort_keys=True))
    except (OSError, EOFError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        sys.exit("unknown: incomplete or ambiguous recording")
