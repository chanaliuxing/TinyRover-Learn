"""Compare the network with the front range sensor on recorded pictures.

    real_check.py MODEL CAPTURES SESSION:FIRST_SEQ ...
Name the recordings made on the floor, and where that part starts: on a bench
the picture and the range have nothing to do with each other.
Reads only. Prints numbers, never pictures. Only the middle of each picture is
checked: that is all the range sensor can see.
"""
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
from event_log import open_log                              # noqa: E402
from freespace import COLUMNS, distances                    # noqa: E402


def frames(folder, gap_ms=400, first=0):
    last, seen = None, None
    for line in open_log(folder, binary=True):
        if b'"type":"frame"' not in line.replace(b" ", b"") or not line.endswith(b"\n"):
            continue
        e = json.loads(line)
        if e["seq"] < first:
            continue
        mm, at = e["front"]
        if (e.get("jpeg_mode") != "RGB" or e.get("active") != "STOP" or mm <= 0 or e["ms"] - at > 200
                or last is not None and 0 <= e["ms"] - last < gap_ms):
            continue
        # A parked car repeats one view: keep a picture only when the range or the time has moved on.
        if seen is not None and abs(mm - seen[0]) < 8 and e["ms"] - seen[1] < 20_000:
            continue
        path = folder / f"{e['seq']}.jpg"
        if path.is_file():
            last, seen = e["ms"], (mm, e["ms"])
            yield mm / 1000, path


def main(model_path, captures, *parts):
    from tensorflow import keras
    model = keras.models.load_model(model_path, compile=False, safe_mode=True)
    true, said = [], []
    for part in parts:
        session, first = part.split(":")
        folder, = Path(captures).glob(session + "*/")
        rows = list(frames(folder, first=int(first)))
        for i in range(0, len(rows), 32):
            part = rows[i:i + 32]
            y = distances(model, [p.read_bytes() for _, p in part])
            said += y[:, COLUMNS // 2 - 2:COLUMNS // 2 + 2].min(1).tolist()
            true += [d for d, _ in part]
    true, said = np.array(true), np.array(said)
    print(json.dumps(dict(pictures=len(true), rank_correlation=round(float(
        np.corrcoef(true.argsort().argsort(), said.argsort().argsort())[0, 1]), 3) if len(true) > 2 else None)))
    for low, high in ((0, .25), (.25, .5), (.5, .9), (.9, 1.5), (1.5, 4)):
        k = (true >= low) & (true < high)
        if k.any():
            print(json.dumps(dict(range_m=[low, high], n=int(k.sum()), sensor=round(float(np.median(true[k])), 2),
                                  network=round(float(np.median(said[k])), 2),
                                  too_far=round(float(np.mean(said[k] > 1.5 * true[k] + .05)), 3))))


if __name__ == "__main__":
    main(*sys.argv[1:])
