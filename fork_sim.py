"""Resettable camera/pose simulation. No device, network, or motor interfaces."""
from dataclasses import asdict, dataclass
import json
import random

from vision_replay import extract

W, H = 48, 24
LEFT, RIGHT, STRAIGHT, STOP = -1, 1, 0, 2
HEADER = f"P6\n{W} {H}\n255\n".encode()


@dataclass(frozen=True)
class Layout:
    suite: str
    seed: int
    goal: int
    start: int
    gate: int
    palette: int
    occluded_from: int | None = None


def layouts():
    # Each episode starts at a new pose; both sides occur at each start offset.
    for suite in ('clean', 'distractor', 'occlusion'):
        for i in range(12):
            yield Layout(suite, 1000 * (1 + ('clean', 'distractor', 'occlusion').index(suite)) + i,
                         (-1, 1)[i % 2], (i // 2) % 3 - 1, 6 + i % 3,
                         (-1, 1)[(i // 2) % 2], 2 if suite == 'occlusion' else None)


def camera(layout, x, y):
    rng = random.Random(layout.seed + 100 * y)
    pixels = bytearray(W * H * 3)
    for p in range(0, len(pixels), 3):
        v = rng.randrange(52, 137)
        pixels[p:p+3] = bytes((v, v, v))
    dx = lambda world: W // 2 + 2 * (world - x)
    def paint(cx, cy, radius, plus, rgb):
        for iy in range(cy-radius,cy+radius+1):
            for ix in range(cx-radius,cx+radius+1):
                if 0 <= ix < W and 0 <= iy < H and (not plus or ix == cx or iy == cy):
                    p = 3 * (iy * W + ix)
                    pixels[p:p+3] = bytes(rgb)
    if layout.occluded_from is None or y < layout.occluded_from:
        paint(dx(4 * layout.goal), 9, 2 + (y % 2), True,
              (237, 95, 38) if layout.palette == 1 else (38, 95, 237))
    if layout.suite != 'clean':
        paint(dx(-4 * layout.goal), 16, 3, False, (240, 165, 38))
    return HEADER + pixels


def centroid(frame):
    # Previous feature counts all chromatic energy to either side of center.
    try:
        offset = extract(frame)[1]
    except ValueError:
        return STOP
    return int(offset > 0) - int(offset < 0)


def shape_rule(frame):
    """Frozen classical template. This is not a pretrained visual model."""
    if not frame.startswith(HEADER) or len(frame) != len(HEADER) + W*H*3:
        return STOP
    px = frame[len(HEADER):]
    def marker(x,y):
        pos = 3*(y*W + x)
        return abs(px[pos] - px[pos+2]) > 120
    centers = []
    for y in range(2, H-2):
        for x in range(2, W-2):
            if not marker(x,y):
                continue
            if all(marker(x+a,y+b) for a,b in ((-2,0),(2,0),(0,-2),(0,2))) and not any(
                marker(x+a,y+b) for a,b in ((-1,-1),(-1,1),(1,-1),(1,1))
            ):
                centers.append(x)
    if len(centers) != 1:
        return STOP
    offset = centers[0] - W//2
    return int(offset > 0) - int(offset < 0)


def episode(layout, policy):
    pose = (layout.start, 0)
    trace = []
    for _ in range(layout.gate):
        x,y = pose
        action = policy(camera(layout,x,y))
        if type(action) is not int or action not in (LEFT, RIGHT, STRAIGHT, STOP):
            action = STOP
        trace.append([x,y,action])
        if action == STOP:
            return {'outcome': 'stop', 'trace': trace}
        pose = (x + action,y + 1)
    return {'outcome': 'goal' if abs(pose[0]-4*layout.goal) <= 1 else 'wrong_exit',
            'trace':trace,'final_pose':list(pose)}


def run():
    runs = []
    counts = {}
    for layout in layouts():
        for name, policy in [('color-centroid',centroid),('frozen-shape-rule',shape_rule)]:
            receipt = episode(layout, policy)
            counts.setdefault(layout.suite,{}).setdefault(name,dict(goal=0,stop=0,wrong_exit=0))[receipt['outcome']] += 1
            runs.append({'layout':asdict(layout), 'policy':name, **receipt})
    return {'scope':'synthetic 2D camera simulation, no physical dynamics', 'counts':counts, 'episodes':runs}


if __name__ == '__main__':
    print(json.dumps(run(),sort_keys=True,indent=2))
