"""Deck's offline, observation-only index. No vehicle API and no model publication.

Only explicitly confirmed floor intervals in a closed recording are eligible.
The manual control transport is named WEB_BENCH even on the floor. A gesture
is evidence of human intent, never an automatic correct answer or distance.
"""
import argparse
import hashlib
import json
import os
import re
import sys
from collections import Counter, deque
from pathlib import Path
from itertools import chain

sys.path.insert(0, str(Path(__file__).resolve().parent))

import drive_labels
import drive_lesson
import training_list
import way_count as C
from event_log import open_log
from photo_kinds import exam_status
from capture_context import read_capture_context

SCENES = ("room", "chair", "narrow", "mat", "sill", "distance", "recover")
FIELDS = ("direction", "forward", "reverse", "demo", "takeover", "unknown")
VERSION = hashlib.sha256(C.VERSION.encode() + Path(__file__).read_bytes()
                         + Path(training_list.__file__).read_bytes() + Path(drive_lesson.__file__).read_bytes()).hexdigest()
NAME = re.compile(r"[0-9]{19}-[0-9A-Fa-f]{16}-[0-9]+")


def identity(e):
    if e.get("floor") is True and e.get("place") in tuple("ABCDEFGHIJKLMNOPQRSTUVWXYZ") and e.get("scene") in SCENES:
        return dict(place=e["place"], scene=e["scene"])


def parts(folder, device):
    """Do not retain long idle hours in RAM. A change of place ends the interval."""
    ctx, events, seen = None, [], set()
    recent, prelude = deque(maxlen=512), []
    with open_log(folder) as source:
        for line in source:
            e = json.loads(line)
            kind = e["type"]
            if any(e.get(k) for k in ("synthetic", "simulated", "calibration", "bench")):
                raise ValueError("not floor")
            if e.get("session", device["session"]) != device["session"]:
                raise ValueError("session")
            if kind in ("frame", "state"):
                if e["epoch"] != device["epoch"] or e["session"] != device["session"]:
                    raise ValueError("identity")
                if e.get("vbus") or e.get("mode") in ("BODY_CAL", "BODY_CALIBRATION"):
                    # A plug-in after parking cannot undo a finished run. Cut out an interrupted
                    # run as a whole, including any earlier legs of that same gesture.
                    if events:
                        if e.get("mode") == "ROAM" or e.get("active") != "STOP":
                            run = e.get("roam", {}).get("run")
                            first = next((i for i, r in enumerate(events)
                                          if r.get("roam", {}).get("run") == run and run), 0)
                            events = events[:first]
                        if events:
                            yield ctx, events, prelude
                    ctx, events = None, []
                    recent.clear()
                    continue
                if kind == "frame":
                    if e["seq"] in seen:
                        raise ValueError("duplicate frame")
                    seen.add(e["seq"])
            if kind == "floor_context":
                if events:
                    yield ctx, events, prelude
                ctx, events, prelude = identity(e), [], list(recent)
            elif ctx:
                events.append(e)
            recent.append(e)
    if events:
        yield ctx, events, prelude


def teaching(folder, events, ctx, prelude, quality):
    """Bound a lesson to its explicit begin/end and confirmed firmware action."""
    start = None
    for i, e in enumerate(events):
        if e["type"] == "teaching_start":
            start = i
        if e["type"] != "teaching_end" or start is None:
            continue
        first = events[start]
        within = events[start+1:i]
        prior = prelude + events[:start]
        start = None
        keys = ("teach", "teaching_id", "place", "scene", "prior_run", "prior_seq", "stop_serial", "stop_command")
        same = lambda row: all(row.get(k) == first.get(k) for k in keys)
        if (not same(e) or first.get("teach") not in ("demo", "takeover") or not first.get("teaching_id")
                or identity(first) != ctx or e.get("why") != "finished"):
            continue
        ack = next((j for j, r in enumerate(prior) if r["type"] == "ack" and r.get("result") == "stop"
                    and r["serial"] == first["stop_command"]), None)
        if ack is None or not any(r["type"] == "pad_status" and r.get("serial") == first["stop_serial"] > first["stop_command"]
                                  and r.get("active") == "STOP" for r in prior[ack+1:]):
            continue
        prior_action = None
        if first["teach"] == "takeover":
            prior_frame = next((r for r in prior[:ack] if r["type"] == "frame" and r["seq"] == first["prior_seq"]
                                and r.get("mode") == "ROAM" and r.get("roam", {}).get("at") == first["prior_run"]), None)
            if prior_frame is None:
                continue
            prior_action = prior_frame.get("active")
        confirmed, dropped = drive_labels.holds(within)
        for reason, count in dropped.items():
            for _ in range(count):
                yield dict(kind="unknown", reason=reason)
        for h in confirmed:
            j, hold = next((j, r) for j, r in enumerate(within) if r["type"] == "drive_hold" and r["gesture"] == h["gesture"])
            before = within[:j]
            side = "rear" if h["action"].startswith("B") else "front"
            report = dict(verdict="teaching")
            x = C.aligned(folder, before, h["start"], side, manual=True, quality=quality, evidence=report)
            accepted = any(r["type"] == "ack" and r["result"] == "accepted" and r.get("id") == h["id"]
                           and r.get("seq") == h["gesture"] and r.get("serial") == hold["serial"]
                           for r in within[j+1:])
            if (not accepted or not same(hold) or identity(hold) != ctx or not x or h["action"] != hold["action"]
                    or drive_labels.after(h["end"], h["start"]) <= 0):
                yield dict(kind="unknown", reason="unconfirmed_demo", quality=report)
                continue
            yield dict(kind=first["teach"], prior_action=prior_action, quality=report, **x, **h, **{k: first[k] for k in keys}, outcome="unrated")


def observations(folder, events, quality):
    runs = {}
    for e in events:
        roam = e.get("roam")
        if e["type"] in ("state", "frame") and roam and roam.get("run") and isinstance(roam.get("legs"), list):
            runs.setdefault((e["epoch"], roam["at"]), []).append(e)
    for key in list(runs):
        rows = runs[key]
        last = next((i for i in reversed(range(len(rows))) if rows[i].get("mode") == "ROAM"), None)
        if last is None:
            del runs[key]
        else:
            runs[key] = [e for i, e in enumerate(rows) if i <= last or C.after(e["ms"], rows[last]["ms"]) <= C.LATE_MS]
    moves = C.outcomes.sort(folder, runs=runs, usable=quality.usable)
    for r in C.legs(folder, True, runs=runs, measured=moves, quality=quality):
        yield dict(kind="direction", **r)
    for m in moves:
        if m["steer"]:
            continue
        fw = m["forward"]
        rows = runs[m["epoch"], m["run"]]
        keys = {e.get("active") for e in rows if 0 <= C.after(e["ms"], m["start"]) < C.after(m["end"], m["start"])}
        if keys - {"STOP"} != {"F" if fw else "B"}:
            continue
        report = C.action_quality(quality, rows, m)
        inputs = C.aligned(folder, rows, m["start"], "front" if fw else "rear", require_mm=True, quality=quality, evidence=report)
        if not C.allowed(report):
            yield dict(kind="unknown", reason=report["verdict"], quality=report, run=m["run"], leg=m["leg"])
            continue
        if (not inputs or m["pushed_ms"] <= 0 or (m["outcome"], m["car_said"]) not in
                (("drove", "moved"), ("knock", "bumped"))):
            yield dict(kind="unknown", reason="motion", quality=report, run=m["run"], leg=m["leg"])
            continue
        yield dict(kind="forward" if fw else "reverse", quality=report, **inputs, run=m["run"], leg=m["leg"], end=m["end"],
                   outcome=m["outcome"], pushed_ms=m["pushed_ms"])


def identity_of(folder):
    meta = json.loads((folder / "run.json").read_text())
    device = meta["device"]
    if (meta.get("schema") != 1 or meta["split"] not in ("bench", "train") or exam_status(folder)
            or any(owner.get(k) for owner in (meta, device) for k in ("bench", "synthetic", "simulated", "calibration", "vbus"))
            or not folder.name.endswith(f"-{device['epoch']}-{device['session']}")
            or not device["device"].startswith("Rover-")):
        return None
    path = folder / "context.json"
    if path.exists() and read_capture_context(path)["purpose"] == "calibration":
        return None
    return device


def closed_roams(folder, *, exam=False):
    """Formal inputs. A completed gesture within a confirmed floor interval, independent of transport split.
    Single runs write floor=False just before roam_end. Nonstop writes several pairs in one interval.
    """
    folder = Path(folder)
    if (folder.is_symlink() or not NAME.fullmatch(folder.name)
            or not any((folder / k).is_file() for k in ("DONE", "EXPERIENCE_CLOSED"))):
        return
    stamp = signature(folder)
    device = identity_of(folder)
    if not device or type(device["session"]) is not int or device["session"] <= 0:
        return
    ended = {}
    with open_log(folder) as lines:
        for line in lines:
            if '"roam_end"' in line:
                e = json.loads(line)
                if e["type"] == "roam_end":
                    if e["gesture"] in ended:
                        raise ValueError("duplicate end")
                    ended[e["gesture"]] = e
    complete, used = [], set()
    for ctx, events, _ in parts(folder, device):
        if exam is not None and (ctx["place"] >= "N") != exam:
            continue
        active = None
        for e in events:
            kind = e["type"]
            if kind == "roam_start":
                gesture = e["gesture"]
                if type(gesture) is not int or not gesture or gesture in used:
                    raise ValueError("duplicate run")
                used.add(gesture)
                stop = ended.get(gesture)
                active = None
                if stop and stop["why"] == "ended" and e["logged_ns"] < stop["logged_ns"]:
                    active = []
                    complete.append((dict(ctx, **{k: device[k] for k in ("device", "epoch", "session")}), active))
            elif active is not None:
                if kind in ("teaching_start", "drive_hold") or (e.get("mode") == "WEB_BENCH" and e.get("active") != "STOP"):
                    active.clear()
                    active = None
                elif kind == "roam_end" or e["logged_ns"] > stop["logged_ns"]:
                    active = None
                elif (kind in ("frame", "state") and e.get("mode") != "WEB_BENCH"
                      and e.get("roam", {}).get("run") == gesture):
                    if e.get("vbus") != 0 or e["mode"] not in ("ROAM", "LOCK"):
                        active.clear()
                        active = None
                    else:
                        active.append(e)
    if signature(folder) != stamp:
        raise ValueError("recording changed")
    for ctx, rows in complete:
        if any(e["mode"] == "ROAM" for e in rows):
            yield ctx, rows


def read(folder, starts=None):
    device = identity_of(folder)
    if not device:
        return []
    result = []
    if starts is not None:
        wall, clock = C.start_of(folder)
    for ctx, events, prelude in parts(folder, device):
        if ctx["place"] >= "N":
            continue            # Independent direction holdouts must never enter a practice exam.
        if starts is not None:
            # Record even a run whose every picture is rejected or already known.
            for e in events:
                roam = e.get("roam") or {}
                if (e["type"] in ("frame", "state") and e.get("mode") == "ROAM"
                        and roam.get("run") and type(roam.get("at")) is int):
                    starts.setdefault(roam["at"], int(wall + e.get("logged_ns", clock * 1e9) / 1e9 - clock))
        quality = training_list.Pictures(folder, events)
        rows = list(chain(observations(folder, events, quality), teaching(folder, events, ctx, prelude, quality)))
        drive_lesson.annotate(folder, events, rows)
        for row in rows:
            row.update(ctx, session=device["session"], epoch=device["epoch"], device=device["device"], capture=folder.name)
            result.append(row)
    return result


def signature(folder):
    return training_list.signature(folder, VERSION)


def cached(folder, out, trips=None):
    stamp = signature(folder)
    path = out / (folder.name + ".json")
    try:
        old = json.loads(path.read_text())
        rows, starts = old["samples"], old["starts"]
        if old["signature"] != stamp or old["checksum"] != training_list.checksum([rows, starts]):
            raise ValueError("stale")
    except C.BROKEN:
        times = {}
        rows = read(folder, times)
        starts = list(times.items())
        if signature(folder) != stamp:
            raise ValueError("recording changed")
        C.save(path, dict(signature=stamp, samples=rows, starts=starts, checksum=training_list.checksum([rows, starts])))
    if trips is not None:
        for run, at in starts:
            trips[folder.name, run] = [at, 0, 0, 0, 0, 0]
    return rows


def credit(r, trips):
    if r["kind"] in drive_lesson.AUTO and "range_change_mm" in r:
        trip = trips.get((r["capture"], r["run"]))
        if trip is not None:
            side = 2 if r["kind"] == "forward" else 3
            trip[side] += 1
            if r.get("recovered"):
                trip[side + 2] += 1


def index(roots, out, *, skipped=None, duplicates=None, trips=None, counts_only=False):
    unmeasured = {}
    if duplicates is None:
        duplicates = Counter()
    cache = Path(out) / "closed"
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    rows, broken, g, end, seen, last = [], 0, -1, None, set(), {}
    for folder in C.recordings(roots):
        if (folder.is_symlink() or not NAME.fullmatch(folder.name) or not (folder / "run.json").is_file()
                or not any((folder / mark).is_file() for mark in ("DONE", "EXPERIENCE_CLOSED"))):
            if skipped is not None and (folder / "events.jsonl.gz").is_file():
                skipped["unverified"] += 1
            continue
        try:
            batch = cached(folder, cache, trips)
        except C.BROKEN:
            broken += 1
            continue
        ways = [r for r in batch if r["kind"] == "direction"]
        if ways:
            if end is None or ways[0]["wall"] - end >= C.APART_S:
                g += 1
            end = max(r["wall"] + r["ms"] / 1000 for r in ways)
        for r in batch:
            if "photo" in r:
                key = (r["device"], r["epoch"], r["session"], r["kind"], r.get("run"), r.get("leg"), r.get("teaching_id"), r.get("gesture"))
                image = (r["kind"], r["photo"], r.get("way", r.get("action")), r.get("good"), r.get("outcome"))
                if key in seen or image in seen:
                    duplicates[r["kind"]] += 1
                    # Keep the actual measured visit in chronological order. Never
                    # borrow distance from another action or override a repeated ID.
                    if key in seen or image not in unmeasured or "range_change_mm" not in r:
                        continue
                    old = unmeasured.pop(image)
                    if not counts_only:
                        rows[old] = None
                    r = dict(r, recovered=True)
                seen.update((key, image))
                if r["kind"] in drive_lesson.AUTO and r["outcome"] == "drove" and "range_change_mm" not in r:
                    unmeasured[image] = len(rows)
            if r["kind"] in ("forward", "reverse") and r["outcome"] == "knock":
                k = r["device"], r["epoch"]
                previous, last[k] = last.get(k), r["end"]
                if previous is not None and 0 <= C.after(r["end"], previous) <= C.AGAIN_MS:
                    duplicates[r["kind"]] += 1
                    continue
            if counts_only:
                # A later visit can replace only an unmeasured drive, worth zero.
                # Keep only bad answers for the global time-ordered repeat check.
                credit(r, trips)
                if r["kind"] == "direction" and C.usable([r]):
                    if r["good"]:
                        trips[r["capture"], r["run"]][1] += 1
                    else:
                        rows.append({k: r[k] for k in ("wall", "ms", "good", "fits", "capture", "run")})
            else:
                rows.append(dict(r, g=g, folder=str(folder)))
        del batch, ways
    if counts_only:
        C.once(rows)
        for r in C.usable(rows):
            trips[r["capture"], r["run"]][1] += 1
        return [], [], broken
    rows = [r for r in rows if r is not None]
    ways = [r for r in rows if r["kind"] == "direction"]
    # Different actions and outcomes on one picture are valuable comparisons.
    # Keep any stretches sharing a picture together in the practice exam.
    first, parent = {}, {}
    def group(g):
        while g in parent:
            g = parent[g]
        return g
    for row in ways:
        if "photo" in row:
            a = group(first.setdefault(row["photo"], row["g"]))
            b = group(row["g"])
            if a != b:
                parent[max(a, b)] = min(a, b)
    for row in rows:
        row["g"] = group(row["g"])
    C.once(ways)
    if trips is not None:
        # Count only after global deduplication, never by subtracting two inventories.
        for r in C.usable(ways):
            trips[r["capture"], r["run"]][1] += 1
        for r in rows:
            credit(r, trips)
    return rows, ways, broken


def collect(captures, out, *, brief=None, trips_only=False):
    out = Path(out)
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    duplicates = Counter()
    trips = {}
    rows, ways, broken = index([captures], out, duplicates=duplicates, trips=trips, counts_only=trips_only)
    history = list(deque(trips.values(), maxlen=20)) if trips_only else list(trips.values())
    # Only bounded anonymous counts leave the private index. No fitting at idle.
    C.save(out / "trips.json", dict(recent=history[-20:], broken=broken))
    if trips_only:
        return
    n = C.count(ways, broken, True)
    counts = Counter(r["kind"] for r in rows)
    counts["unknown"] += counts["direction"] - n["answers"]
    counts["direction"] = n["answers"]
    summary = {k: counts[k] for k in FIELDS}
    for r in rows:
        r.pop("folder", None)
        if r["kind"] == "direction":
            r["eligible"] = r["good"] is not None and r["fits"] and not r.get("again")
    n["short"]["independent_turns"] = max(0, 15 - n["dice_bad"]["FL"] - n["dice_bad"]["FR"])
    lesson = drive_lesson.report(rows)
    C.save(out / "index.json", dict(version=VERSION, counts=summary, trips=history, duplicates=duplicates, directions=n, samples=rows, lesson=lesson))
    if brief is not None:
        brief.update(lesson)
        brief["teaching"].pop("corrections", None)
    return summary


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("captures", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--lesson", action="store_true")
    args = parser.parse_args()
    brief = {}
    print("EXPERIENCE", json.dumps(collect(args.captures, args.out, brief=brief)))
    if args.lesson:
        print("LESSON", json.dumps(brief))
