"""What kind each picture of a recording is, so that a cleaner knows what it may ever delete. Deletes nothing.

    python photo_kinds.py CAPTURES [--exam FILE] [--write]

One recording mixes everything, so the kinds are stretches of picture numbers in kinds.json beside events.jsonl:
  exam     the whole recording is named in FILE, one folder name a line. A person chooses it. Never delete
  event    3 s before a knock, a lean, or an emergency stop, and 1 s after. `why` says which; `before` is
           the last picture that came before it: those pictures show what is about to happen. The end of a
           recording without DONE is a lost link too
  near     the same around the moment the front or rear laser came closest to something without a knock: nearer than
           NEAR_MM while it drove that way. `mm` is that distance. Keep like `event`; no `compare` for these
  compare  up to three ordinary stretches as long for each event, from the same recording. Keep them with the events
  drive    the motors were on within the last 2 s, or will be within 2 s
  stand    all others
The rules are the ones the owner agreed to on 2026-12-26; `near` came on 2026-12-28. Which pictures are blurred or dark is
said by training_list.py. Pictures of a standing car that were never saved (standing.py) are inside `stand`. A picture without a kind (a damaged log) must be kept.
The recording that is still being written, the one with the highest name, is left out.
"""
import argparse
import bisect
import json
import os
from collections import Counter
from pathlib import Path

from event_log import has_log, open_log

BEFORE_MS, AFTER_MS, ROLL_MS, COMPARE = 3000, 1000, 2000, 3
NEAR_MM = dict(front=350, rear=300)     # where Gate.h stops a drive by hand; by itself it comes nearer only when turning round
APART_MS = 2000                         # nearer readings than this belong to one approach
ENDS = ("impact", "tilt", "front_close", "rear_close", "hold_timeout", "link_timeout")


def duplicate_pair(previous, row):
    """Only a verified real previous picture in the same drive can explain a missing one."""
    if previous is None or previous.get("held") or "drive_duplicate" in previous or "duplicate_of" in previous:
        return False
    for e in (previous, row):
        r = e.get("roam")
        if (type(e.get("seq")) is not int or e.get("mode") != "ROAM" or e.get("gap") != 0
                or e.get("fresh") != "fresh" or e.get("vbus") != 0 or not e.get("sha256")
                or not isinstance(r, dict) or not r.get("run") or type(r.get("at")) is not int):
            return False
    return (type(row.get("duplicate_of")) is int and previous["seq"] == row["duplicate_of"] == row["seq"] - 1
            and row.get("held") == row.get("drive_duplicate") == 1
            and all(previous.get(k) == row.get(k) for k in ("epoch", "session", "arm", "id", "active"))
            and all(previous["roam"][k] == row["roam"][k] for k in ("run", "at")))


def rows(folder):
    with open_log(folder) as lines:
        for line in lines:
            if '"capture_us"' not in line and '"pad_status"' not in line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if isinstance(e, dict) and e.get("logged_ns"):
                yield e


def near_misses(readings, pushed, events):
    """[(ms, side, mm)] at the closest of each approach. Two readings must agree: one alone can be an echo.
    `readings` are (ms, side, mm) without repeats, `pushed` is [(ms, "F" or "B")], `events` the times of real ones."""
    out, last = [], {}
    for at, side, mm in readings:
        way, before = "F" if side == "front" else "B", last.get(side)
        last[side] = (at, mm)
        if mm >= NEAR_MM[side] or not before or before[1] >= NEAR_MM[side] or at - before[0] > 500:
            continue
        i = bisect.bisect_left(pushed, (at - 1000, ""))
        if not any(w == way for t, w in pushed[i:bisect.bisect_right(pushed, (at, "Z"))]):
            continue                            # a wall beside a standing car is no approach
        if any(at - BEFORE_MS <= t <= at + BEFORE_MS for t in events):
            continue                            # it did knock, or was stopped: that has a kind
        if out and out[-1][1] == side and at - out[-1][3] <= APART_MS:
            out[-1] = min(out[-1][:3], (at, side, mm), key=lambda n: n[2]) + (at,)
        else:
            out.append((at, side, mm, at))
    return [n[:3] for n in out]


def kinds(folder):
    """[dict(first, last, kind, ...)] in picture numbers, without gaps between known pictures."""
    pictures, events, driven, last = [], [], [], {}
    readings, pushed, seen_at = [], [], {}
    for e in rows(folder):
        at = e["logged_ns"] // 1_000_000        # one clock for pictures and status, within a recording
        if e.get("type") == "frame":
            pictures.append((e["seq"], at))
        for name in ("hit", "tilt"):
            if e.get(name) and not last.get(name):
                events.append((at, "knock" if name == "hit" else "lean"))
            if name in e:
                last[name] = e[name]
        why = e.get("why")
        if why in ENDS and last.get("why") != why:
            events.append((at, why))
        if "why" in e:
            last["why"] = why
        if e.get("active", "STOP") != "STOP":
            driven.append(at)
            pushed.append((at, e["active"][0]))
        for side in NEAR_MM:
            if (e.get(side) or [0])[0] > 0 and seen_at.get(side) != e[side][1]:
                seen_at[side] = e[side][1]
                readings.append((at, side, e[side][0]))
    if not pictures:
        return []
    kind, at_end = {}, at
    seen, k = sorted(driven), 0
    for seq, at in pictures:
        while k < len(seen) and seen[k] < at - ROLL_MS:
            k += 1
        kind[seq] = ("drive" if k < len(seen) and seen[k] <= at + ROLL_MS else "stand", "", None)
    marked = set()
    for at, why in events:
        near = [(s, t) for s, t in pictures if at - BEFORE_MS <= t <= at + AFTER_MS]
        earlier = [s for s, t in near if t < at]
        for s, _ in near:
            if s not in marked:
                kind[s] = ("event", why, earlier[-1] if earlier else None)
                marked.add(s)
    plain, length = [s for s, _ in pictures if kind[s][0] == "drive"], len(marked)
    if plain and length:                    # spread over all driving, not the first that comes
        size = max(1, length // max(1, len(events)))
        blocks = [plain[i:i + size] for i in range(0, len(plain), size)]
        want = min(len(blocks), COMPARE * len(events))
        for i in range(want):
            for s in blocks[i * len(blocks) // want]:
                kind[s] = ("compare", "", None)
    if not (folder / "DONE").exists():      # the car can say `link_timeout` only in the next recording
        for s, t in pictures:
            if t >= at_end - BEFORE_MS and s not in marked:
                kind[s] = ("event", "link_timeout", pictures[-1][0])
                marked.add(s)
    for at, side, mm in near_misses(readings, pushed, [t for t, _ in events]):
        near = [(s, t) for s, t in pictures if at - BEFORE_MS <= t <= at + AFTER_MS and s not in marked]
        earlier = [s for s, t in near if t < at]
        for s, _ in near:
            kind[s] = ("near", side, earlier[-1] if earlier else None, mm)
            marked.add(s)
    out = []
    for seq, _ in pictures:
        k = kind[seq]
        if out and out[-1][2] == k:
            out[-1][1] = seq
        else:
            out.append([seq, seq, k])
    return [dict(first=a, last=b, kind=k[0], **({"why": k[1], "before": k[2]} if k[0] in ("event", "near") else {}),
                 **({"mm": k[3]} if k[0] == "near" else {})) for a, b, k in out]


def write_kinds(folder, exam=False):
    """Save kinds.json and return its parts. `exam` is the whole recording."""
    parts = kinds(folder)
    if exam and parts:
        parts = [dict(first=parts[0]["first"], last=parts[-1]["last"], kind="exam")]
    temp = folder / f"kinds.{os.getpid()}"
    temp.write_text(json.dumps(dict(version=1, exam=exam, parts=parts)) + "\n")
    os.replace(temp, folder / "kinds.json")
    return parts


def exam_status(folder):
    """Only an absent marker or an unambiguous v1 non-exam may pass."""
    def unique(items):
        fields = dict(items)
        if len(fields) != len(items):
            raise ValueError("duplicate kinds key")
        return fields

    path = folder / "kinds.json"
    if path.is_symlink():
        raise ValueError("indirect exam status")
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    data = json.loads(raw, object_pairs_hook=unique)
    if (type(data.get("version")) is not int or data["version"] != 1
            or type(data.get("exam")) is not bool or not isinstance(data.get("parts"), list)
            or any(type(p["first"]) is not int or type(p["last"]) is not int or not 0 <= p["first"] <= p["last"]
                   or p["kind"] not in ("exam", "drive", "stand", "event", "near", "compare") or
                   (p["kind"] == "exam") != data["exam"] for p in data["parts"])):
        raise ValueError("ambiguous exam status")
    return data["exam"]


def is_exam(folder):
    """An uncertain marker must not allow deletion or training."""
    try:
        return exam_status(folder)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return True


def exam_names(path):
    return {line.strip() for line in path.read_text().splitlines() if line.strip()} if path else set()


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("captures", type=Path)
    p.add_argument("--exam", type=Path)
    p.add_argument("--write", action="store_true", help="save kinds.json in every recording; without it only the sums are shown")
    a = p.parse_args()
    folders = sorted(d for d in a.captures.iterdir() if has_log(d))[:-1]
    exam, count, size = exam_names(a.exam), Counter(), Counter()
    if exam - {d.name for d in folders}:
        raise SystemExit("--exam names a recording that is not here: nothing done")      # a typing mistake must not cost it
    for d in folders:
        held_back = d.name in exam or exam_status(d)
        parts = write_kinds(d, held_back) if a.write else kinds(d)
        if held_back and not a.write and parts:
            parts = [dict(first=parts[0]["first"], last=parts[-1]["last"], kind="exam")]
        for one in parts:
            for seq in range(one["first"], one["last"] + 1):
                try:
                    size[one["kind"]] += (d / f"{seq}.jpg").stat().st_size
                    count[one["kind"]] += 1
                except OSError:
                    pass
    for k in ("exam", "event", "near", "compare", "drive", "stand"):
        print(f"{k:8} {count[k]:7} pictures {size[k] / 1e6:8.1f} MB")


if __name__ == "__main__":
    main()
