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
import training_list
import way_count as C
from event_log import open_log

SCENES = ("room", "chair", "narrow", "mat", "sill", "distance", "recover")
FIELDS = ("direction", "forward", "reverse", "demo", "takeover", "unknown")
VERSION = hashlib.sha256(C.VERSION.encode() + Path(__file__).read_bytes()
                         + Path(training_list.__file__).read_bytes()).hexdigest()
NAME = re.compile(r"[0-9]{19}-[0-9A-Fa-f]{16}-[0-9]+")


def identity(e):
    if e.get("floor") is True and e.get("place") in tuple("ABCDEFGH") and e.get("scene") in SCENES:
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


def teaching(folder, events, ctx, prelude):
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
        if first["teach"] == "takeover" and not any(
                r["type"] == "frame" and r["seq"] == first["prior_seq"] and r.get("mode") == "ROAM"
                and r.get("roam", {}).get("at") == first["prior_run"] for r in prior[:ack]):
            continue
        confirmed, dropped = drive_labels.holds(within)
        for reason, count in dropped.items():
            for _ in range(count):
                yield dict(kind="unknown", reason=reason)
        for h in confirmed:
            j, hold = next((j, r) for j, r in enumerate(within) if r["type"] == "drive_hold" and r["gesture"] == h["gesture"])
            before = within[:j]
            side = "rear" if h["action"].startswith("B") else "front"
            x = C.aligned(folder, before, h["start"], side, manual=True)
            accepted = any(r["type"] == "ack" and r["result"] == "accepted" and r.get("id") == h["id"]
                           and r.get("seq") == h["gesture"] and r.get("serial") == hold["serial"]
                           for r in within[j+1:])
            if (not accepted or not same(hold) or identity(hold) != ctx or not x or h["action"] != hold["action"]
                    or drive_labels.after(h["end"], h["start"]) <= 0):
                yield dict(kind="unknown", reason="unconfirmed_demo")
                continue
            yield dict(kind=first["teach"], **x, **h, **{k: first[k] for k in keys}, outcome="unrated")


def observations(folder, events):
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
    with C.given(runs, True):
        moves = C.outcomes.sort(folder)
    for r in C.legs(folder, True, runs=runs, measured=moves):
        yield dict(kind="direction", **r)
    for m in moves:
        if m["steer"]:
            continue
        fw = m["forward"]
        rows = runs[m["epoch"], m["run"]]
        keys = {e.get("active") for e in rows if 0 <= C.after(e["ms"], m["start"]) < C.after(m["end"], m["start"])}
        if keys - {"STOP"} != {"F" if fw else "B"}:
            continue
        inputs = C.aligned(folder, rows, m["start"], "front" if fw else "rear", require_mm=True)
        if (not inputs or m["pushed_ms"] <= 0 or (m["outcome"], m["car_said"]) not in
                (("drove", "moved"), ("knock", "bumped"))):
            yield dict(kind="unknown", reason="motion")
            continue
        yield dict(kind="forward" if fw else "reverse", **inputs, run=m["run"], leg=m["leg"], end=m["end"],
                   outcome=m["outcome"], pushed_ms=m["pushed_ms"])


def is_exam(folder):
    """Only an absent marker or an unambiguous v1 non-exam may pass."""
    def unique(items):
        fields = dict(items)
        if len(fields) != len(items):
            raise ValueError("duplicate kinds key")
        return fields

    try:
        raw = (folder / "kinds.json").read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    data = json.loads(raw, object_pairs_hook=unique)
    if (type(data.get("version")) is not int or data["version"] != 1
            or type(data.get("exam")) is not bool or not isinstance(data.get("parts"), list)
            or any(p["kind"] not in ("exam", "drive", "stand", "event", "near", "compare") or
                   (p["kind"] == "exam") != data["exam"] for p in data["parts"])):
        raise ValueError("ambiguous exam status")
    return data["exam"]


def read(folder):
    meta = json.loads((folder / "run.json").read_text())
    device = meta["device"]
    if (meta.get("schema") != 1 or meta["split"] not in ("bench", "train") or is_exam(folder)
            or any(owner.get(k) for owner in (meta, device) for k in ("bench", "synthetic", "simulated", "calibration"))
            or not folder.name.endswith(f"-{device['epoch']}-{device['session']}")
            or not device["device"].startswith("Rover-")):
        return []
    path = folder / "context.json"
    if path.exists() and json.loads(path.read_text()).get("purpose") == "calibration":
        return []
    result = []
    for ctx, events, prelude in parts(folder, device):
        for row in chain(observations(folder, events), teaching(folder, events, ctx, prelude)):
            row.update(ctx, session=device["session"], epoch=device["epoch"], device=device["device"], capture=folder.name)
            result.append(row)
    return result


def signature(folder):
    digest = hashlib.sha256(VERSION.encode())
    for p in sorted(folder.iterdir()):
        if p.is_symlink():
            raise ValueError("indirect input")
        st = p.stat()
        digest.update(f"{p.name}:{st.st_size}:{st.st_ctime_ns}\n".encode())
    return digest.hexdigest()


def cached(folder, out):
    stamp = signature(folder)
    path = out / (folder.name + ".json")
    try:
        old = json.loads(path.read_text())
        if old["signature"] == stamp:
            return old["samples"]
    except C.BROKEN:
        pass
    rows = read(folder)
    if signature(folder) != stamp:
        raise ValueError("recording changed")
    C.save(path, dict(signature=stamp, samples=rows))
    return rows


def index(roots, out):
    cache = Path(out) / "closed"
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    rows, broken, g, end, seen, last = [], 0, -1, None, set(), {}
    for folder in C.recordings(roots):
        if (folder.is_symlink() or not NAME.fullmatch(folder.name)
                or not any((folder / mark).is_file() for mark in ("DONE", "EXPERIENCE_CLOSED", "events.jsonl.gz"))):
            continue
        try:
            batch = cached(folder, cache)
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
                image = (r["kind"], r["photo"])
                if key in seen or image in seen:
                    continue
                seen.update((key, image))
            if r["kind"] in ("forward", "reverse") and r["outcome"] == "knock":
                k = r["device"], r["epoch"]
                previous, last[k] = last.get(k), r["end"]
                if previous is not None and 0 <= C.after(r["end"], previous) <= C.AGAIN_MS:
                    continue
            rows.append(dict(r, g=g, folder=str(folder)))
    ways = [r for r in rows if r["kind"] == "direction"]
    C.once(ways)
    return rows, ways, broken


def collect(captures, out):
    out = Path(out)
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    rows, ways, broken = index([captures], out)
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
    C.save(out / "index.json", dict(version=VERSION, counts=summary, directions=n, samples=rows))
    return summary


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("captures", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    print("EXPERIENCE", json.dumps(collect(args.captures, args.out)))
