"""Which detector finds people whose legs only are in the picture? Reads recordings, prints numbers.

    spot_exam.py CAPTURES [--dfine FOLDER] [--yolo FILE] [--seconds 45] [--seed 1]

Nobody looked at the pictures, so there is no right answer. Instead: a person counts as REAL when two
detectors box the same place in one picture, or when one detector finds the same place again in at least
two of the four pictures around it. MISSED: real, but not found by this one. LONE: found by this one
and not real by that measure, so perhaps a false alarm. Two detectors can be wrong together, and what
none of them finds is not counted: it ranks detectors, and does not show how good the best one is.
"""
import argparse
import io
import random
import time
from collections import Counter
from pathlib import Path

import numpy as np

from event_log import has_log
from eye_learn import SINCE, pictures
from spotter import SURE, apple, dfine

GROUPS = "all", "legs", "near", "dark"


def yolo(file):
    from PIL import Image
    from ultralytics import YOLO
    net = YOLO(file)

    def look(jpeg):
        r = net.predict(Image.open(io.BytesIO(jpeg)).convert("RGB"), imgsz=320, conf=.3, device="cpu", verbose=False)[0]
        return [(r.names[int(c)], float(s), *map(float, b)) for b, s, c in zip(r.boxes.xyxy, r.boxes.conf, r.boxes.cls)]
    return look


def overlap(a, b):
    w, h = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    both = max(0, w) * max(0, h)
    return both / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - both + 1e-9)


def same(a, boxes, least=.4):
    return any(overlap(a, b) >= least for b in boxes)


def judge(found, around):
    """`found`: {detector: boxes}, `around`: {detector: [boxes of a neighbour, ...]} -> real boxes, each once."""
    real = []
    for name, boxes in found.items():
        for b in boxes:
            others = any(same(b, found[o]) for o in found if o != name)
            again = sum(same(b, n, .2) for n in around[name]) >= 2         # the car or the person may have moved
            if (others or again) and not same(b, real):
                real.append(b)
    return real


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("captures", type=Path)
    p.add_argument("--dfine")
    p.add_argument("--yolo")
    p.add_argument("--seconds", type=float, default=45)
    p.add_argument("--seed", type=int, default=1)
    a = p.parse_args()
    from PIL import Image
    look = dict(vision=apple())
    if a.dfine:
        look["dfine"] = dfine(a.dfine)
    if a.yolo:
        look["yolo"] = yolo(a.yolo)
    dice, files = random.Random(a.seed), []
    for d in a.captures.iterdir():
        if d.name >= SINCE and has_log(d):
            some = pictures(d)
            files += dice.sample(some, min(20, len(some)))          # no recording counts for more than that
    dice.shuffle(files)
    people = lambda name, jpeg: [f[2:] for f in look[name](jpeg) if f[0] == "person" and f[1] >= SURE]
    ms, rows, end = {n: [] for n in look}, [], time.monotonic() + a.seconds
    for file, laser, _, _ in files:
        if time.monotonic() > end:
            break
        jpeg, found, around = file.read_bytes(), {}, {}
        for n in look:
            t = time.perf_counter()
            found[n] = people(n, jpeg)
            ms[n].append((time.perf_counter() - t) * 1000)
        near = [file.with_name(f"{int(file.stem) + k}.jpg") for k in (-2, -1, 1, 2)]
        for n in look:
            around[n] = [people(n, f.read_bytes()) for f in near if f.exists()] if found[n] else []
        light = float(np.asarray(Image.open(io.BytesIO(jpeg)).convert("L")).mean())
        rows.append((found, judge(found, around), laser, light))
    dim = np.quantile([r[3] for r in rows], 1 / 3)
    count = {n: Counter() for n in look}
    total = Counter()
    for found, real, laser, light in rows:
        groups = lambda b: [g for g, yes in zip(GROUPS, (True, b[1] < 6, b[3] >= 236 or 0 < laser < 700, light <= dim)) if yes]
        for b in real:
            for g in groups(b):
                total[g] += 1
                for n in look:
                    count[n]["missed", g] += not same(b, found[n])
        for n in look:
            for b in found[n]:
                if not same(b, real):
                    for g in groups(b):
                        count[n]["lone", g] += 1
    print(f"{len(rows)} pictures; people that count as real:", {g: total[g] for g in GROUPS})
    for n in look:
        print(f"{n:7} missed", {g: count[n]["missed", g] for g in GROUPS}, "| lone", {g: count[n]["lone", g] for g in GROUPS},
              "| ms median %.0f, 95 %% %.0f" % tuple(np.quantile(ms[n][3:], [.5, .95])))


if __name__ == "__main__":
    main()
