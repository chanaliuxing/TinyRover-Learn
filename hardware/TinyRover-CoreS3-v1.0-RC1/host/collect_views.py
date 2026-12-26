"""Keep two sharp pictures, with the ranges, from every place the rover is put down.

Carry the rover from place to place. A sound on the Mac says a place is saved.
Reads the console only and never drives. Pictures are private: they stay in the
output folder on this Mac and never go into Git.
"""
import argparse
import http.client
import json
import shutil
import statistics
import subprocess
import time
from pathlib import Path

import numpy as np
from PIL import Image

STILL_S = 2.5
SAME_VIEW = 9           # mean grey difference below which it is still the same place
GYRO_DPS = 4


def small(path):
    with Image.open(path) as im:
        x = np.asarray(im.convert("L").resize((40, 30)), float)[:22]     # without its own hood
    return x - x.mean()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--captures", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--port", type=int, default=18788)
    p.add_argument("--minutes", type=float, default=30)
    p.add_argument("--quiet", action="store_true")
    a = p.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    index = a.out / "views.jsonl"
    place = len({json.loads(x)["place"] for x in index.open()}) if index.exists() else 0
    end, watched, current, handle, rows, last = time.monotonic() + a.minutes * 60, 0, None, None, [], None
    while time.monotonic() < end:
        if time.monotonic() - watched > .5:         # full rate only while someone watches
            watched = time.monotonic()
            try:
                c = http.client.HTTPConnection("127.0.0.1", a.port, timeout=1)
                c.request("GET", "/frame?view=auto")
                c.getresponse().read()
                c.close()
            except (OSError, http.client.HTTPException):
                pass
        newest = max(a.captures.glob("*/events.jsonl"), key=lambda f: f.stat().st_mtime)
        if newest != current:
            current, handle, rows = newest, newest.open("rb"), []
            handle.seek(0, 2)
        for line in iter(handle.readline, b""):
            if not line.endswith(b"\n"):
                handle.seek(-len(line), 1)
                break
            e = json.loads(line)
            if e.get("type") == "frame":
                rows.append(e)
        while rows and rows[-1]["ms"] - rows[0]["ms"] > STILL_S * 1000:
            rows.pop(0)
        time.sleep(.15)
        if len(rows) < 12 or rows[-1]["ms"] - rows[0]["ms"] < STILL_S * 800:
            continue
        spin = max((max(map(abs, s[4:7])) for e in rows for s in e.get("imu") or []), default=99)
        if spin > GYRO_DPS or any(e["active"] != "STOP" for e in rows):
            continue
        pick = [rows[len(rows) // 3], rows[-2]]
        files = [current.parent / f"{e['seq']}.jpg" for e in pick]
        try:
            view = small(files[1])
            if np.abs(view - small(files[0])).mean() > 4:       # something moves in the picture
                continue
        except OSError:
            continue
        if last is not None and np.abs(view - last).mean() < SAME_VIEW:
            continue
        last, place = view, place + 1
        with index.open("a") as f:
            for i, (e, source) in enumerate(zip(pick, files)):
                name = f"{place:03d}-{i}.jpg"
                shutil.copyfile(source, a.out / name)
                f.write(json.dumps(dict(place=place, file=name, sha256=e.get("sha256"), at=time.strftime("%Y-%m-%d %H:%M:%S"),
                                        light=e.get("light"), **{k: statistics.median(r[k][0] for r in rows) for k in ("front", "rear")},
                                        front_status=e.get("front_status"), rear_status=e.get("rear_status"))) + "\n")
        print(f"place {place} front {pick[1]['front'][0]} status {pick[1].get('front_status')} rear {pick[1]['rear'][0]}", flush=True)
        if not a.quiet:
            subprocess.run(["afplay", "/System/Library/Sounds/Glass.aiff"], check=False)


if __name__ == "__main__":
    main()
