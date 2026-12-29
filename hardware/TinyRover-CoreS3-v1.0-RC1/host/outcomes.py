"""What happened to every drive the car did by itself: drove, knocked, blocked, a floor edge, tipped, or nobody knows.

    python outcomes.py CAPTURE... [--seen FOLDER] [--out FILE]      (a Python with numpy and Pillow)

Wrong answers teach wrong driving, so the default is `unknown`. There is no wheel sensor. The order of
questions is the owner's: was it pushed, did it move, is something in view?
  shook    motors that work shake the body: pushed without any shaking means no power, not an obstacle
  moved    two pictures differ, or the front laser came steadily nearer. Motors that shake the body do not
           change the picture. Recordings of 2026-12-26/27: 1538 moving pairs and 31 still ones, 97 % right
  view     the camera's and the laser's distance ahead before it, from eye_learn.py's `seen` folder
Every row keeps what was measured, so that rules can change without asking the car again. `source` is "rule"
here; a teacher or a person writes rows of their own and never replaces these. Reads only, sends nothing.
A hand that knocks on a driving car looks like a `knock`.
`edge?` has not been checked against a real floor edge yet: do not train on it.
"""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path

import numpy as np

from drive_labels import after, capture_ms
from event_log import has_log
from roam_labels import merge, read

CHANGED = .18                   # pictures further apart than this: the car moved
APART_MS, PUSHED_MS = 400, 600  # pictures this far apart; it can need this long to start rolling
LAST_MS = 1500                  # how it ended
ROLL_MS = 700                   # it can roll this long after the last push
CAME_MM, JUMP_MM = 120, 150
NEAR_M, CLOSE_M = .7, .35
SHOOK_G = .06                   # driving gave .18 g and more from sample to sample, motors off .02 g and less
UPRIGHT = .8                    # cosine of the lean: past this for seconds it lies over. A knock only touches it


def small(path):
    from PIL import Image
    try:
        a = np.asarray(Image.open(path).convert("L").resize((64, 48), Image.BILINEAR), np.float32)
    except (OSError, ValueError):
        return None
    return (a - a.mean()) / (a.std() + 4)


def change(a, b):
    """How different two pictures are. One step to any side is forgiven: a shaking body is not driving."""
    inner = (slice(2, -2),) * 2
    return min(float(np.abs(a[inner] - np.roll(b, (i, j), (0, 1))[inner]).mean()) for i in (-1, 0, 1) for j in (-1, 0, 1))


def decide(m):
    """(outcome, cause) from what was measured. None means it could not be measured."""
    near = [v is not None and v <= NEAR_M for v in (m["camera"], m["laser"])]
    open_ = m["camera"] is not None and m["camera"] > NEAR_M and not near[1] and m["laser"] is not None
    cause = ("both" if all(near) else "camera only: thin or low?" if near[0] else "laser only" if near[1]
             else "nobody saw it" if open_ else "unknown")
    if m["tipped"]:
        return ("tipped", cause) if m["shock"] or m["fell"] else ("unknown", "lies over after a normal end: lifted?")
    if m["shock"]:
        return ("knock", cause) if m["driving"] else ("unknown", "a shock without driving: a hand?")
    if m["pushed_ms"] >= PUSHED_MS and m["shook"] is False:
        return "no power", "pushed, but nothing shook"
    if m["pushed_ms"] >= PUSHED_MS and m["moved"] is False:
        close = min((v for v in (m["camera"], m["laser"]) if v is not None), default=None)
        if close is not None and close <= CLOSE_M:
            return "blocked", cause
        return ("edge?", "pushed, did not move, nothing in view") if open_ else ("unknown", "did not move")
    if m["moved"]:
        return "drove", ""
    return "unknown", "not pushed" if not m["pushed_ms"] else "could not be measured"


def measure(leg, rows, pictures, ahead, imu, then=None, fell=False):
    """`rows` of the run, `pictures` [(ms, path)], `ahead` {ms: camera metres straight on}, `imu` [(ms, x, y, z in g)],
    `then` when the next leg started: until then it may still roll. `fell`: the car ended its run here because it leaned."""
    start, end = leg["start"], leg["end"]
    during = [e for e in rows if after(e["ms"], start) >= 0 and after(e["ms"], end) <= 0]
    late = [e for e in rows if 0 <= after(e["ms"], end) <= 1500]
    on = [(a["ms"], min(after(b["ms"], a["ms"]), 200)) for a, b in zip(during, during[1:]) if a.get("active", "STOP") != "STOP"]
    pushed_ms = sum(d for _, d in on)               # motors really on, pauses left out
    before = [e for e in rows if 0 <= after(end, e["ms"]) <= ROLL_MS]
    shocks = [e for e in during + late if e.get("hit") and after(e.get("hit_ms", e["ms"]), start) >= 0
              and -100 <= after(end, e.get("hit_ms", e["ms"])) <= after(end, start)]
    rolls = 500 if then is None else max(0, min(500, after(then, end)))
    body = [v for v in imu if any(0 <= after(v[0], t) <= d for t, d in on)]
    shakes = [np.linalg.norm(np.subtract(b[1:], a[1:])) for a, b in zip(body, body[1:]) if after(b[0], a[0]) <= 40]
    shook = float(np.percentile(shakes, 60)) if len(shakes) > 10 else None

    def went(since):
        """(moved, picture change) from then until it had rolled out."""
        moved = differ = None
        some = [p for p in pictures if after(p[0], since) >= 0 and after(p[0], end) <= rolls]
        if len(some) > 1 and after(some[-1][0], some[0][0]) >= APART_MS:
            a, b = small(some[0][1]), small(some[-1][1])
            if a is not None and b is not None:
                differ = change(a, b)
                moved = differ >= CHANGED
        fronts = [e["front"][0] for e in during if after(e["ms"], since) >= 0 and e.get("front") and e["front"][0] > 0]
        if len(fronts) >= 5 and max(abs(np.diff(fronts))) < JUMP_MM and abs(fronts[-1] - fronts[0]) > CAME_MM:
            moved = True
        return moved, differ
    moved, differ = went(start) if on else (None, None)
    last = (end - LAST_MS) & 0xffffffff
    if moved and after(last, start) > 0 and sum(d for t, d in on if after(t, last) >= 0) >= PUSHED_MS:
        moved, differ = went(last)                  # it drove first: what counts is how it ended
    if moved and leg["why"] == "stood":
        moved = None                                # the car's own laser says otherwise
    lies = np.array([v[1:] for v in imu if 800 <= after(v[0], end) <= 2500])
    lean = float(np.median(lies[:, 1] / np.maximum(np.linalg.norm(lies, axis=1), .01))) if len(lies) > 20 else None
    reading = [e for e in rows if 0 <= after(end, e["ms"]) <= 900 and e.get("front")]
    laser = None                        # nobody knows; far when the sensor says that nothing is in its reach
    if reading:
        values = [e["front"][0] / 1000 for e in reading if e["front"][0] > 0]
        nothing = [e for e in reading if e["front"][0] <= 0 and e.get("front_status") in (2, 7)]
        laser = float(np.median(values)) if len(values) >= len(reading) / 2 else 9. if len(nothing) >= len(reading) / 2 else None
    views = [v for t, v in ahead.items() if 0 <= after(end, t) <= (900 if moved is not False else 2500)]
    return dict(pushed_ms=pushed_ms, driving=any(e.get("active", "STOP") != "STOP" for e in before), moved=moved,
                picture_change=None if differ is None else round(differ, 3), shock=bool(shocks) or leg["why"] == "bumped",
                fell=fell, tipped=lean is not None and lean < UPRIGHT, shook=None if shook is None else shook >= SHOOK_G,
                shake=None if shook is None else round(shook, 3),
                camera=round(float(np.median(views)), 2) if views else None, laser=laser)


def sort(folder, seen=None, *, runs=None, usable=None):
    """One row for every leg that ended, forward and backward."""
    folder, ahead = Path(folder), {}
    if seen and (Path(seen) / (folder.name + ".npz")).exists():
        from depth_view import clear
        with np.load(Path(seen) / (folder.name + ".npz")) as d:
            ahead = {int(t): clear(v, "F") for t, v in zip(d["at"], d["ahead"]) if np.isfinite(v).all()}
    out = []
    if runs is None:
        runs = read(folder)
    for (epoch, run), rows in runs.items():
        legs = merge(rows)
        pictures = []
        for e in rows:
            if e.get("type") != "frame" or not e.get("capture_us"):
                continue
            path = folder / f"{e['seq']}.jpg"
            keep = usable(e["seq"]) if usable is not None else path.is_file() and not path.is_symlink()
            if keep:
                pictures.append((capture_ms(e), path))
        imu = sorted({v[0]: v[:4] for e in rows for v in e.get("imu") or []}.values())
        usb = any(e.get("vbus") for e in rows)
        for n, leg in sorted(legs.items()):
            if not leg["end"] or leg["phase"] not in (1, 2):
                continue
            m = measure(leg, rows, pictures, ahead, imu, legs[n + 1]["start"] if n + 1 in legs else None,
                        n == max(legs) and any(e["roam"].get("why") == "tilt" for e in rows))
            if leg["phase"] == 2:
                m["camera"] = m["laser"] = None         # both look forward
            outcome, cause = decide(m)
            out.append(dict(capture=folder.name, epoch=epoch, run=run, leg=n, forward=leg["phase"] == 1, steer=leg["steer"],
                            start=leg["start"], end=leg["end"], car_said=leg["why"], usb=usb, outcome=outcome, cause=cause,
                            source="rule", **m))
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("capture", nargs="+", type=Path)
    p.add_argument("--seen", type=Path, help="eye_learn.py's folder `seen`: how far the camera saw")
    p.add_argument("--out", type=Path, help="a new file on this machine, one row a line; not for Git")
    a = p.parse_args()
    rows = [r for folder in a.capture if has_log(folder) for r in sort(folder, a.seen)]
    if a.out:
        with open(a.out, "x", encoding="utf-8") as f:
            f.writelines(json.dumps(r, sort_keys=True) + "\n" for r in rows)
    for way in (True, False):
        some = [r for r in rows if r["forward"] == way]
        print("forward" if way else "backward", len(some), dict(Counter(r["outcome"] for r in some).most_common()))
    print("knocks ahead, seen by:", dict(Counter(r["cause"] for r in rows if r["forward"] and r["outcome"] == "knock")))
    print("unknown because:", dict(Counter(r["cause"] for r in rows if r["outcome"] == "unknown").most_common()))
    print("the car said `stood`:", dict(Counter(r["outcome"] for r in rows if r["car_said"] == "stood")))


if __name__ == "__main__":
    sys.exit(main())
