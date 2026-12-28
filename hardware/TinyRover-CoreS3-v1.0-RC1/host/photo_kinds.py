"""What kind each picture of a recording is, so that a cleaner knows what it may ever delete. Deletes nothing.

    python photo_kinds.py CAPTURES [--exam FILE] [--write]

One recording mixes everything, so the kinds are stretches of picture numbers in kinds.json beside events.jsonl:
  exam     the whole recording is named in FILE, one folder name a line. A person chooses it. Never delete
  event    3 s before a knock, a lean, or an emergency stop, and 1 s after. `why` says which; `before` is
           the last picture that came before it: those pictures show what is about to happen
  compare  up to three ordinary stretches as long for each event, from the same recording. Keep them with the events
  drive    the motors were on within the last 2 s, or will be within 2 s
  stand    all others
The rules are the ones the owner agreed to on 2026-12-26. Not decided here: which pictures are blurred, and
near misses, which look like ordinary driving. A picture without a kind (a damaged log) must be kept.
The recording that is still being written, the one with the highest name, is left out.
"""
import argparse
import json
import os
from collections import Counter
from pathlib import Path

BEFORE_MS, AFTER_MS, ROLL_MS, COMPARE = 3000, 1000, 2000, 3
ENDS = ("impact", "tilt", "front_close", "rear_close", "hold_timeout", "link_timeout")


def rows(path):
    with open(path, encoding="utf-8", errors="replace") as lines:
        for line in lines:
            if '"capture_us"' not in line and '"pad_status"' not in line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if isinstance(e, dict) and e.get("logged_ns"):
                yield e


def kinds(folder):
    """[dict(first, last, kind, ...)] in picture numbers, without gaps between known pictures."""
    pictures, events, driven, last = [], [], [], {}
    for e in rows(folder / "events.jsonl"):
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
    if not pictures:
        return []
    kind = {}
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
    out = []
    for seq, _ in pictures:
        k = kind[seq]
        if out and out[-1][2] == k:
            out[-1][1] = seq
        else:
            out.append([seq, seq, k])
    return [dict(first=a, last=b, kind=k, **({"why": why, "before": before} if k == "event" else {}))
            for a, b, (k, why, before) in out]


def exam_names(path):
    return {line.strip() for line in path.read_text().splitlines() if line.strip()} if path else set()


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("captures", type=Path)
    p.add_argument("--exam", type=Path)
    p.add_argument("--write", action="store_true", help="save kinds.json in every recording; without it only the sums are shown")
    a = p.parse_args()
    folders = sorted(d for d in a.captures.iterdir() if (d / "events.jsonl").is_file())[:-1]
    exam, count, size = exam_names(a.exam), Counter(), Counter()
    if exam - {d.name for d in folders}:
        raise SystemExit("--exam names a recording that is not here: nothing done")      # a typing mistake must not cost it
    for d in folders:
        parts = kinds(d)
        if d.name in exam:
            parts = [dict(first=parts[0]["first"], last=parts[-1]["last"], kind="exam")] if parts else []
        for one in parts:
            for seq in range(one["first"], one["last"] + 1):
                try:
                    size[one["kind"]] += (d / f"{seq}.jpg").stat().st_size
                    count[one["kind"]] += 1
                except OSError:
                    pass
        if a.write:
            temp = d / "kinds.new"
            temp.write_text(json.dumps(dict(version=1, exam=d.name in exam, parts=parts)) + "\n")
            os.replace(temp, d / "kinds.json")
    for k in ("exam", "event", "compare", "drive", "stand"):
        print(f"{k:8} {count[k]:7} pictures {size[k] / 1e6:8.1f} MB")


if __name__ == "__main__":
    main()
