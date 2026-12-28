"""Look at a picture and say which button to hold. Decides only: sends nothing.

A ready-made depth model (Depth Anything V2 Small, not in Git) gives relative depth. The
floor just ahead, whose distance follows from the camera's height and pitch, turns that
into metres. `autopilot.py` assumes a car that turns within 45 cm. This one, measured on
2026-12-26, needs 1.2 m or much more and only turns during a long press, so the choice here
is made for that: which way of holding a button for 0.6 to 0.9 s stays clear.

Nearer than about 35 cm the floor is hidden and the model must not be believed: the range
sensors decide there, and they see nothing beside the car. Pictures from before firmware
V18 are mirrored.
"""
import math

import numpy as np

from autopilot import HALF_WIDE, SIDE
from drive_steps import LONGEST_BACK_MS, room
from freespace import COLUMNS, FAR

# Height and pitch checked on 2026-12-27 against the laser, each recording judged with values chosen on the
# others. One picture is still off by about 24 cm (docs/Driving-Loop.md): where the laser sees it, the laser counts.
FOCAL, EYE, PITCH = 251.0, .14, .215
SIZE = 252
FLOOR = slice(150, 186)                     # rows with floor in them, above the car's own nose
TOLERANCE = .12                             # this much nearer than the floor is an obstacle
HIGH = 30                                   # this many rows of a thing at most tell how far it is
LEAN = .35                                  # 1/m from the middle to the edge
ROUGH = .05                                 # 42 pictures of open floor gave .005 to .027, things at 30 cm .08 to .10
NEAR_M = .6                                 # a picture spoiled by something this near is no riddle
CAUTION = .8                                # believe only this much of a distance
LENGTHS = range(900, 599, -50)              # ms
RADII = dict(F=(math.inf, 6, -6), FL=(math.inf, 6, 2.5, 1.2), FR=(math.inf, -6, -2.5, -1.2))
HALF = HALF_WIDE + .08                      # half the width that must be free, metres
OPEN_M = 1.5                                # straight on when this much is clear
MOST_BACKS = 4                              # presses backward in a row, 2 left it stuck in 27 of 30 simulated rooms, 4 in 13. rounds.py allows more than 2 only after short ones
KEEP = .2                                   # metres of preference for turning the same way again

_rows = PITCH + np.arctan((np.arange(240) - 120) / FOCAL)
GROUND = np.where(_rows > .01, EYE / np.tan(np.maximum(_rows, .01)), np.inf)
_z = GROUND * math.cos(PITCH) + EYE * math.sin(PITCH)
INVERSE = np.where(np.isfinite(_z), 1 / _z, 0)


def floor_plane(depth):
    """(a, b, lean, rough) of the floor just ahead: depth = a / metres + b + lean * side."""
    y = depth[FLOOR][:, 20:300]
    x = np.repeat(INVERSE[FLOOR], y.shape[1])
    side = np.tile(np.linspace(-.875, .875, y.shape[1]), y.shape[0])
    y = y.ravel()
    use = np.ones(len(y), bool)
    for _ in range(5):
        (a, b, c), *_ = np.linalg.lstsq(np.c_[x[use], np.ones(use.sum()), side[use]], y[use], rcond=None)
        # The floor leans a little to one side. More than this is a thing beside the car.
        lean = float(np.clip(c, -LEAN * a, LEAN * a)) if a > 0 else 0
        off = np.abs(a * x + b + lean * side - y)
        use = off <= np.quantile(off, .7)
    return a, b, lean, float(np.median(off) / (a * np.ptp(x))) if a > 0 else math.inf


def distances(depth):
    """Metres to the first thing on the floor in 20 directions, left to right, and how rough
    the floor fit was. `depth` is the model's 240x320 output, larger is nearer."""
    a, b, lean, rough = floor_plane(depth)
    if a <= 0:
        return np.full(COLUMNS, np.nan), math.inf
    out = np.full(COLUMNS, FAR)
    for i, strip in enumerate(np.split(depth, COLUMNS, axis=1)):
        inverse = (strip.mean(1) - b - lean * (i - 9.5) / 10) / a
        near = inverse - INVERSE > TOLERANCE * np.maximum(INVERSE, .35)
        for v in range(FLOOR.stop - 1, 70, -1):
            if near[v - 6:v + 1].all():
                # How far it looks, not the row where it meets the floor: one row there is 30 cm at 2 m.
                # Only the rows of the thing itself: above a low one is what lies behind it.
                top = v - 6
                while top > max(66, v - HIGH) and near[top - 1]:
                    top -= 1
                z = 1 / max(np.median(inverse[top:v + 1]), .3)
                out[i] = min(FAR, max(0., (z - EYE * math.sin(PITCH)) / math.cos(PITCH)))
                break
    return out, rough


def clear(ahead, action):
    """Metres free for this button, whatever radius the car manages this time."""
    x, y = ahead, -SIDE * ahead
    seen = ahead < FAR
    free = FAR
    for r in RADII[action]:
        off = np.abs(y) if math.isinf(r) else np.abs(np.hypot(x, y - r) - abs(r))
        hit = seen & (off < HALF)
        if hit.any():
            free = min(free, float(x[hit].min()))
    return free


def longest(metres):
    return next((ms for ms in LENGTHS if room(ms) <= metres * 1000), None)


def judged(ahead, rough):
    return bool(np.isfinite(ahead).all() and rough <= ROUGH)


def possible(ahead, rough, front, rear, backs=0):
    """{button: ms} of every press that has room. Ranges in metres, infinity when open.

    Without a usable picture there is none, except backward when the front sensor says
    that something close fills the view. Nothing looks behind but one range sensor, so
    after `backs` presses backward in a row it must go forward or call a person.
    """
    out = {}
    if judged(ahead, rough):
        out = {a: longest(min(CAUTION * clear(ahead, a), front)) for a in RADII}
    elif front > NEAR_M:
        return {}
    if backs < MOST_BACKS:
        # It starts late backward. The press ends by itself when the front range shows it moves.
        back = LONGEST_BACK_MS if math.isinf(rear) and math.isfinite(front) else longest(rear)
        out.update(dict.fromkeys(("BL", "BR"), back))
    return {a: ms for a, ms in out.items() if ms}


def choose(ahead, rough, front, rear, last=None, lessons=None, backs=0):
    """(button or STOP, ms, why). `last` is the button before, `lessons` a model of learn.py.

    What was learned only ranks presses that have room; it cannot add one.
    """
    if front is None or rear is None:
        return "STOP", 0, "range fault"
    can = possible(ahead, rough, front, rear, backs)
    if not can:
        return "STOP", 0, "no room" if judged(ahead, rough) else "cannot judge the picture"
    if lessons:
        a = max(can, key=lessons(features(ahead, front, rear, last)).get)
        return a, can[a], "learned"
    v = np.nan_to_num(np.minimum(ahead, 2))
    # Backing to one side points the nose to the other: BR then FL is one turn to the left.
    keep = KEEP * (last in ("FL", "BR")) - KEEP * (last in ("FR", "BL"))
    turn, back = ("FL", "FR"), ("BR", "BL")
    if v[:8].mean() + keep < v[12:].mean():
        turn, back = turn[::-1], back[::-1]
    if "F" in can and min(CAUTION * clear(ahead, "F"), front) >= OPEN_M:
        return "F", can["F"], "open"
    for a in (*turn, "F", *back):
        if a in can:
            return a, can[a], "turn" if a in turn else "narrow" if a == "F" else "back"


BUTTONS = ("F", "FL", "FR", "BL", "BR")


def features(ahead, front, rear, last):
    """What the learner sees, all between 0 and 1."""
    near = lambda x: np.nan_to_num(np.minimum(x, FAR), nan=0.) / FAR
    return np.r_[near(ahead), near(front), near(rear), [float(a == last) for a in BUTTONS]]


def enlarge(y, rows=240, columns=320):
    """(N, h, w) to 240x320, halfway points straight between their neighbours, as torch does it without corners."""
    for axis, n in ((1, rows), (2, columns)):
        m = y.shape[axis]
        at = np.clip((np.arange(n) + .5) * m / n - .5, 0, m - 1)
        i = np.minimum(at.astype(int), m - 2)
        part = (at - i).astype(np.float32).reshape((-1, 1) if axis == 1 else (-1,))
        y = np.take(y, i, axis) * (1 - part) + np.take(y, i + 1, axis) * part
    return y


class OnnxEyes:
    """The same as Eyes without torch, from the depth.onnx that depth_export.py makes. For any computer."""
    MEAN, STD = (np.array(v, np.float32) for v in ((.485, .456, .406), (.229, .224, .225)))

    def __init__(self, folder):
        import os
        import onnxruntime
        threads = max(1, int(os.environ.get("ROVER_EYE_THREADS", 2)))
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads, options.inter_op_num_threads = threads, 1
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")      # an idle one costs nothing
        self.net = onnxruntime.InferenceSession(str(folder) + "/depth.onnx", options, providers=["CPUExecutionProvider"])

    def look(self, images):
        from PIL import Image
        x = np.stack([np.asarray(i.convert("RGB").resize((336, SIZE), Image.Resampling.BICUBIC), np.float32) for i in images])
        x = ((x / 255 - self.MEAN) / self.STD).transpose(0, 3, 1, 2)
        got = [self.net.run(["depth", "inner"], {"pixels": one[None]}) for one in x]
        return enlarge(np.concatenate([d for d, _ in got])), np.concatenate([f for _, f in got])

    def __call__(self, images):
        return self.look(images)[0]


def eyes_of(folder):
    """From depth.onnx where the folder has one, else with torch."""
    from pathlib import Path
    return OnnxEyes(folder) if Path(folder, "depth.onnx").exists() else Eyes(folder)


class Eyes:
    def __init__(self, folder):
        import torch
        from transformers import AutoImageProcessor, AutoModelForDepthEstimation
        self.torch = torch
        self.prepare = AutoImageProcessor.from_pretrained(folder, local_files_only=True)
        self.net = AutoModelForDepthEstimation.from_pretrained(folder, local_files_only=True).eval()
        self.device = "mps" if torch.backends.mps.is_available() else "cpu"
        self.net.to(self.device)

    def look(self, images):
        """(depth as below, what the network's encoder made of rows 67 to 240: 13 x 24 places, 384 numbers each)."""
        kept = []
        hook = self.net.backbone.register_forward_hook(lambda m, i, o: kept.append(o.feature_maps[-1]))
        try:
            depth = self(images)
        finally:
            hook.remove()
        f = kept[0]
        if f.shape[1:] != (1 + 18 * 24, 384):
            raise ValueError("another depth model")
        return depth, f[:, -13 * 24:].reshape(-1, 13, 24, 384).float().cpu().numpy()

    def __call__(self, images):
        """Relative depth, 240x320 each, for PIL images."""
        t = self.torch
        with t.inference_mode():
            x = self.prepare(images=images, return_tensors="pt", size=dict(height=SIZE, width=SIZE))
            y = self.net(**x.to(self.device)).predicted_depth
            return t.nn.functional.interpolate(y[:, None], (240, 320), mode="bilinear",
                                               align_corners=False)[:, 0].cpu().numpy()
