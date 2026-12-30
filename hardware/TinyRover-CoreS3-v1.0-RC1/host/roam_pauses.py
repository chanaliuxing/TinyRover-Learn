"""Offline V36/V41 relay intervals from one sealed recording. Never estimates time at rest.

Link.h: ms is the status clock, start/end/id belong to Gate, speed is an estimate.
Only consecutive observed drive -> STOP -> drive transitions are scored. A range
snapshot can corroborate a wait, never establish why the relay opened.
"""
import json
import os
import tempfile
from statistics import median
from collections import Counter
from pathlib import Path

from roam_labels import WHY
from drive_labels import MASK, after
from event_log import NAME, PACKED, open_log

FWD = ("F", "FL", "FR")
BACK = ("B", "BL", "BR")
EXITS = ("complete", "stuck", "impact", "no_room", "range_lost", "imu_stale", "tilt", "link_timeout")
MAX_STEP = 200  # conservative observation limit as in outcomes.py, not a vehicle threshold


def uint(n):
    return type(n) is int and 0 <= n <= MASK


def observation(e, *, sensor_only=False):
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
    if sensor_only:
        return "timely"
    r = e["roam"]
    if r.get("phase") == 1 and type(r.get("speed")) is int and r["speed"] > 0:
        return "coast_possible"
    return "unknown"


TURN = ("near", "seenAhead", "stood", "bumped")


class LegEvidence:
    """Merge repeated six-leg windows. An open leg can become closed, never the reverse."""
    def __init__(self):
        self.legs = {}
        self.conflicts = set()
        self.requests = {}
        self.missing = set()
        self.empty_rest = {}

    def observe(self, e):
        r = e["roam"]
        scope = (e["epoch"], e["session"], r["run"], r["at"])
        legs, ms = r.get("legs"), e.get("ms")
        # Before the first newLeg(), Link reports an empty table in Rest.
        # Compare car clocks after merging so a delayed startup packet is safe.
        if (legs == [] and r.get("phase") == 0 and e.get("active") == "STOP"
                and uint(ms) and after(ms, r["at"]) >= 0):
            self.empty_rest[scope] = max(self.empty_rest.get(scope, 0), after(ms, r["at"]))
            return
        if not isinstance(legs, list) or not 0 < len(legs) <= 6 or not uint(ms):
            self.missing.add(scope)
            return
        for leg in legs:
            if not isinstance(leg, list) or not leg or not uint(leg[0]) or not leg[0]:
                self.missing.add(scope)
                continue
            key = scope, leg[0]
            if (len(leg) != 7 or not all(map(uint, leg)) or leg[1] not in (1, 2)
                    or not 0 <= after(leg[3], r["at"]) <= 120000
                    or after(ms, leg[3]) < 0
                    or (leg[4] and not 0 <= after(leg[4], leg[3]) <= after(ms, leg[3]))
                    or (not leg[4] and leg[6])):
                self.conflicts.add(key)
                continue
            old = self.legs.get(key)
            if old and (old[1:4] != leg[1:4] or (old[4] and leg[4] and old[4:] != leg[4:])):
                self.conflicts.add(key)
            if not old or leg[4]:
                self.legs[key] = leg
            # Gate's live request must belong to this open Back leg. No STOP edge needed.
            if (leg is legs[-1] and leg[1] == 2 and not leg[4] and r.get("phase") == 2
                    and e.get("mode") == "ROAM" and e.get("active") in BACK
                    and uint(e.get("id")) and uint(e.get("start"))
                    and 0 <= after(e["start"], leg[3]) <= after(ms, leg[3]) <= 120000):
                self.requests[key] = max(self.requests.get(key, 0), after(ms, leg[3]))

    def counts(self):
        ends, back, gate = [0]*5, [0]*5, [0]*5
        incomplete = 0
        for (scope, number), leg in self.legs.items():
            key = scope, number
            if key in self.conflicts:
                continue
            if self.empty_rest.get(scope, -1) > after(leg[3], scope[-1]):
                self.missing.add(scope)
            # The six-leg window can start on either phase. Check after merging.
            if number > 1 and (scope, number-1) not in self.legs:
                self.missing.add(scope)
            if leg[1] == 2:
                continue
            if not leg[4]:
                incomplete += 1
                continue
            # steered/moved split ordinary forward stretches. Neither is a reversal.
            why = WHY[leg[6]] if leg[6] < len(WHY) else "unknown"
            if why in ("steered", "moved", "halted"):
                continue
            slot = TURN.index(why) if why in TURN else 4
            ends[slot] += 1
            following = scope, number+1
            b = self.legs.get(following)
            if not b or b[1] != 2 or following in self.conflicts:
                continue
            if after(b[3], leg[4]) < 0:
                incomplete += 1
                continue
            back[slot] += 1
            if following in self.requests:
                if b[4] and self.requests[following] > after(b[4], b[3]):
                    incomplete += 1
                else:
                    gate[slot] += 1
        return dict(ends=ends, back=back, gate=gate,
                    uncertain=[len(self.missing), len(self.conflicts), incomplete])


def turn_reason(e, off):
    """Last closed forward leg immediately preceding the live back leg (Link.h)."""
    r = e["roam"]
    legs = r.get("legs")
    if r.get("phase") != 2 or not isinstance(legs, list) or len(legs) < 2:
        return "unknown"
    f, b = legs[-2:]
    if not all(isinstance(a, list) and len(a) == 7 and all(map(uint, a)) for a in (f, b)):
        return "unknown"
    if (f[0] and f[0] + 1 == b[0] and f[1] == 1 and b[1] == 2 and b[4] == b[6] == 0
            and f[4] and 0 <= after(off, f[3]) <= 120000
            and 0 <= after(f[4], off) <= after(b[3], off) <= after(e["start"], off)
            and f[6] < len(WHY) and WHY[f[6]] in TURN):
        return WHY[f[6]]
    return "unknown"


def intervals(rows, report):
    prev = off = None
    evidence = set()
    for e in rows:
        if (not all(uint(e.get(k)) for k in ("ms", "id", "start", "end"))
                or e.get("active") not in FWD + BACK + ("STOP",)
                or e.get("gap") or e.get("fresh", "fresh") != "fresh"
                or (e["type"] == "frame" and (e.get("fresh") != "fresh" or e.get("gap") != 0))
                or (e.get("active") != "STOP" and not 0 <= after(e["ms"], e["start"]) <= 120000)):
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
                    if e.get("last") != prev["active"] or not 0 <= after(e["end"], e["start"]) <= 120000:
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
                    item = dict(last_push_ms=after(off, prev["start"]), off_ms=gap, observed=hint)
                    if action in BACK:
                        item["why"] = turn_reason(e, off)
                    report[key].append(item)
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
    runs, exits, rows = {}, {}, []
    sensors = Counter()
    evidence = LegEvidence()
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
        if current is not None and (e.get("mode") != "ROAM" or run != current):
            intervals(rows, report)
            rows.clear()
            current = None
        if not uint(run) or not run or not uint(at):
            if e.get("mode") == "ROAM":
                raise ValueError("missing run clock")
            continue
        if e.get("mode") == "ROAM":
            if run in exits or (run in runs and (run != current or runs[run][0] != at)):
                raise ValueError("ambiguous run")
            if run not in runs:
                if pending and pending[0] == run:
                    report["between_runs_ms"].append(pending[1])
                elif pending:
                    report["missing"] += 1
                pending = ended = None
            current = run
            runs[run] = (at, e.get("ms"))
            evidence.observe(e)
            sensors[observation(e, sensor_only=True) if uint(e.get("ms")) else "unknown"] += 1
            if len(rows) >= 20000:  # longer than 120 s at 150 statuses/s
                raise ValueError("oversized run")
            rows.append({k: e[k] for k in
                ("type","ms","id","active","last","start","end","front","rear","front_status","rear_status",
                 "fresh","gap","roam") if k in e})
        elif e.get("mode") in ("LOCK", "WEB_BENCH", "LOCAL") and run in runs and runs[run][0] == at:
            current = None
            evidence.observe(e)
            if not r.get("why"):
                continue
            why = r["why"] if r["why"] in EXITS else "unknown"
            last = runs[run][1]
            if not uint(last) or not uint(e.get("ms")) or after(e["ms"], last) < 0:
                report["missing"] += 1
                why = "unknown"
            exits[run] = why if exits.get(run, why) == why else "unknown"
    if not runs:
        report["missing"] += 1
    intervals(rows, report)
    report["sensor"] = [sum(sensors.values()), sensors["range_expired"], sensors["range_invalid"], sensors["unknown"]]
    for run in runs:
        report["exits"][exits.get(run, "unknown")] += 1
    report.update(evidence.counts())
    return report


def sealed(folder):
    folder = Path(folder)
    if (folder.is_symlink() or not any((folder / m).is_file() and not (folder / m).is_symlink()
                                      for m in ("DONE", "EXPERIENCE_CLOSED"))
            or any((folder / f).is_symlink() for f in (NAME, PACKED))):
        raise ValueError("not sealed")
    if not any((folder / f).is_file() for f in (NAME, PACKED)):
        raise ValueError("no event file")
    with open_log(folder) as stream:
        return analyse(json.loads(line) for line in stream)


def summary(report):
    """Fixed numeric schema. No event, identifier, wall clock, location or arbitrary strings."""
    def stats(values):
        return [len(values), int(median(values)), max(values)] if values else [0, 0, 0]

    ff, fb = report["forward_forward"], report["forward_back"]
    reasons = Counter(p["why"] for p in fb)
    exits = report["exits"]
    return dict(ff=stats([p["off_ms"] for p in ff]), fb=stats([p["off_ms"] for p in fb]),
                push=stats([p["last_push_ms"] for p in ff + fb]), wait=stats(report["between_runs_ms"]),
                why=[reasons[k] for k in (*TURN, "unknown")], sensor=report["sensor"],
                expired=[sum(p["observed"] == "range_expired" for p in some) for some in (ff, fb)],
                exits=[sum(exits.values()), exits["link_timeout"], exits["range_lost"], exits["unknown"]],
                gaps=[report["missing"]], **{k: report[k] for k in ("ends", "back", "gate", "uncertain")})


def publish(folder, out):
    """From the interruptible tidy child only. A malformed recording cannot block normal cleanup."""
    try:
        if out.is_symlink():
            return
        result = sealed(folder)
        if not result["exits"]:
            return
        out.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=out, mode="w", prefix="pauses.", delete=False) as tmp:
            tmp.write(json.dumps(summary(result), separators=(",", ":")))
        os.replace(tmp.name, out / "pauses.json")
    except Exception:
        print("roam pauses unavailable", flush=True)
