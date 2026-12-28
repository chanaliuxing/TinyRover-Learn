"""Which people and things are in a picture, which way, and about how far. Decides and sends nothing.

    python spotter.py [--dfine FOLDER]            worker: JPEGs on stdin (4 bytes length first), one JSON line each
    python spotter.py [--dfine FOLDER] FILE...    the same answer for pictures on this machine

A detector is any callable: JPEG bytes -> [(name, score, left, top, right, bottom)], the box in
pixels of the 320x240 picture, or None when the name is about the whole picture. `apple` uses what
macOS has built in: nothing to download, and pictures stay here. It boxes people, cats and dogs;
other things it can only name for the whole picture. It probably misses most people of whom only legs
show, and does not run on the Deck: another detector is to take its place, see `dfine` and docs/Summon.md. It says "a person", never who.

The camera is 14 cm up and looks 12 degrees down, so a person a metre away is two shins. Where the
box ends below is where the feet stand, and that row gives the distance (depth_view.GROUND).
"""
import asyncio
import json
import math
import struct
import sys

import numpy as np

from depth_view import FAR, FOCAL, GROUND
from roam_eyes import RoamEyes

WIDTH, HEIGHT = 320, 240
MIDDLE_DEG = 8                  # nearer to straight on than this is "middle"
BEAM_DEG = 10                   # the front laser covers about this much to each side
HIDDEN_ROW = 236                # a box down to here has its feet below the picture
OLD_MS = 2000                   # a picture older than this says nothing about now
SURE = .5                       # less sure than this is not reported


def degrees(x):
    """Direction of a picture column, left positive, as the rover counts turns."""
    return math.degrees(math.atan((WIDTH / 2 - x) / FOCAL))


def place(found, front=None, ahead=None):
    """What the voice and the summons need of one detection. `front` is the laser in metres (None for no
    reading, infinity for nothing in reach), `ahead` the 20 distances of depth_view.distances.

    Of all that is known about the distance the nearest counts: about a person it may only be too near."""
    name, score, *box = found
    if box[0] is None:
        return dict(name=name, score=round(score, 2), side=None, degrees=None, metres=None, by=None)
    left, top, right, bottom = box
    way = degrees((left + right) / 2)
    known = {}
    row = min(HEIGHT - 1, max(0, int(bottom)))
    if math.isfinite(GROUND[row]) and GROUND[row] < 2 * FAR:
        known["feet"] = float(GROUND[row])          # with the feet below the picture: at most this
    if ahead is not None:
        part = np.asarray(ahead)[int(max(0, left) // 16):int(min(WIDTH - 1, right) // 16) + 1]
        part = part[np.isfinite(part) & (part < FAR)]
        if len(part):
            known["depth"] = float(np.median(part))
    if front is not None and math.isfinite(front) and degrees(left) > -BEAM_DEG and degrees(right) < BEAM_DEG:
        known["laser"] = front
    by = min(known, key=known.get) if known else None
    return dict(name=name, score=round(score, 2), degrees=round(way, 1),
                side="middle" if abs(way) < MIDDLE_DEG else "left" if way > 0 else "right",
                metres=round(known[by], 2) if by else None, by=by)


def spot(detector, jpeg, front=None, ahead=None):
    """Everything seen, nearest first; what has no distance comes last."""
    out = [place(f, front, ahead) for f in detector(jpeg) if f[1] >= SURE]
    return sorted(out, key=lambda t: math.inf if t["metres"] is None else t["metres"])


def answer(order, things, age_ms):
    """Reply to the voice's "what do you see": words only, no picture. `things` as `spot` gives them, None for no answer."""
    out = dict(id=order.get("id"), ok=False, age_ms=age_ms, things=[])
    if order.get("v") != 1 or order.get("intent") != "what_do_you_see":
        return dict(out, reason="unknown")
    if things is None or not 0 <= age_ms < OLD_MS:
        return dict(out, reason="no_picture")
    return dict(out, ok=True, things=[{k: t[k] for k in ("name", "side", "metres")} for t in things[:5]])


def apple(words=0):
    """The detector built into macOS. `words`: how many names for the whole picture to add."""
    import Vision
    from Foundation import NSData

    def look(jpeg):
        people = Vision.VNDetectHumanRectanglesRequest.alloc().init()
        people.setUpperBodyOnly_(False)
        animals = Vision.VNRecognizeAnimalsRequest.alloc().init()
        ask = [people, animals] + ([Vision.VNClassifyImageRequest.alloc().init()] if words else [])
        handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(
            NSData.dataWithBytes_length_(jpeg, len(jpeg)), None)
        ok, _ = handler.performRequests_error_(ask, None)
        if not ok:
            raise ValueError("picture not readable")

        def row(name, score, o):
            b = o.boundingBox()             # from the lower left, 0 to 1
            return (name, float(score), b.origin.x * WIDTH, (1 - b.origin.y - b.size.height) * HEIGHT,
                    (b.origin.x + b.size.width) * WIDTH, (1 - b.origin.y) * HEIGHT)
        out = [row("person", o.confidence(), o) for o in people.results() or ()]
        out += [row(str(o.labels()[0].identifier()).lower(), o.labels()[0].confidence(), o) for o in animals.results() or ()]
        if words:
            best = sorted(ask[2].results() or (), key=lambda o: -o.confidence())[:words]
            out += [(str(o.identifier()), float(o.confidence()), None, None, None, None) for o in best]
        return out
    return look


def dfine(folder, session=None, threads=2):
    """D-FINE as ONNX: 80 kinds of things, each with a place. FOLDER holds model.onnx and its config.json."""
    import io
    from pathlib import Path
    from PIL import Image
    folder = Path(folder)
    names = json.loads((folder / "config.json").read_text())["id2label"]
    if session is None:
        import onnxruntime
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = threads      # the console and the depth model need the rest
        session = onnxruntime.InferenceSession(str(folder / "model.onnx"), options, providers=["CPUExecutionProvider"])

    def look(jpeg):
        with Image.open(io.BytesIO(jpeg)) as im:
            x = np.asarray(im.convert("RGB").resize((640, 640), Image.Resampling.BILINEAR), np.float32) / 255
        logits, boxes = session.run(["logits", "pred_boxes"], {"pixel_values": x.transpose(2, 0, 1)[None]})
        score = 1 / (1 + np.exp(-logits[0]))
        out = []
        for i in np.flatnonzero(score.max(1) >= .3):
            cx, cy, w, h = map(float, boxes[0][i])
            k = int(score[i].argmax())
            out.append((names[str(k)], float(score[i, k]), (cx - w / 2) * WIDTH, (cy - h / 2) * HEIGHT,
                        (cx + w / 2) * WIDTH, (cy + h / 2) * HEIGHT))
        return out
    return look


class Spotter(RoamEyes):
    """The console's side, as RoamEyes: a slow, missing or dead worker is no answer, never a hang."""

    def __init__(self, python, model=None):
        super().__init__(python, None)
        self.command = [self.python, "-B", __file__] + (["--dfine", str(model)] if model else [])

    async def ask(self, jpeg):
        """[(name, score, left, top, right, bottom)], or None for no answer. None is not "nobody there"."""
        try:
            self.proc.stdin.write(struct.pack("<I", len(jpeg)) + jpeg)
            await self.proc.stdin.drain()
            found = json.loads(await asyncio.wait_for(self.proc.stdout.readline(), 1))
            if found is not None and not all(isinstance(f[0], str) and len(f) == 6 for f in found):
                raise ValueError
            return found
        except (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError, asyncio.TimeoutError):
            self.stop()
            return None
        except asyncio.CancelledError:
            self.stop()                 # or the next question would read this one's answer
            raise


def worker(detector):
    out, sys.stdout = sys.stdout, sys.stderr
    print("ready", file=out, flush=True)
    while len(head := sys.stdin.buffer.read(4)) == 4:
        jpeg = sys.stdin.buffer.read(struct.unpack("<I", head)[0])
        try:
            found = detector(jpeg)
        except (OSError, ValueError):
            found = None
        print(json.dumps(found), file=out, flush=True)


if __name__ == "__main__":
    args = sys.argv[1:]
    model = args[1] if args[:1] == ["--dfine"] else None
    files = args[2:] if model else args
    detector = dfine(model) if model else apple(words=3 if files else 0)
    for name in files:
        with open(name, "rb") as f:
            print(json.dumps(spot(detector, f.read())))
    if not files:
        worker(detector)
