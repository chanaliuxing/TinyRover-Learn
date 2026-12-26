"""A small room, a cheap car and its sensors, driven through the real Gate.

Assumptions that have NOT been measured on the real car: it steers like a car
(turning needs F or B), its turning radius, the camera's field of view and the
range sensor's cone. Everything here is synthetic.
"""
import io
import math

import numpy as np
from PIL import Image

WIDTH, HEIGHT, FOCAL, EYE = 320, 240, 251.0, .07
HALF_LONG, HALF_WIDE = .10, .055
ARCS = {"F": (1, 0), "FL": (1, 1), "FR": (1, -1), "B": (-1, 0), "BL": (-1, 1), "BR": (-1, -1)}
OUTLINE = np.array([(x, y) for x in np.linspace(-HALF_LONG, HALF_LONG, 7) for y in (-HALF_WIDE, HALF_WIDE)]
                   + [(x, 0) for x in (-HALF_LONG, HALF_LONG)])


def box(cx, cy, w, h, angle):
    c, s = math.cos(angle), math.sin(angle)
    p = [(cx + c * x - s * y, cy + s * x + c * y) for x, y in ((-w, -h), (w, -h), (w, h), (-w, h))]
    return [(*p[i], *p[(i + 1) % 4]) for i in range(4)]


class Room:
    def __init__(self, seed):
        r = self.rng = np.random.default_rng(seed)
        self.w, self.h = r.uniform(2.0, 3.6, 2)
        segments = box(self.w / 2, self.h / 2, self.w / 2, self.h / 2, 0)
        heights, colors = [2.5] * 4, [r.uniform(.45, .9, 3) * .4 + .4] * 4
        for _ in range(r.integers(2, 6)):
            segments += box(r.uniform(.2, self.w - .2), r.uniform(.2, self.h - .2),
                            *r.uniform(.07, .25, 2), r.uniform(0, math.pi))
            heights += [r.uniform(.12, .6)] * 4
            colors += [r.uniform(.05, .95, 3)] * 4
        for _ in range(r.integers(0, 6)):       # chair legs
            segments += box(r.uniform(.2, self.w - .2), r.uniform(.2, self.h - .2), .017, .017, 0)
            heights += [.75] * 4
            colors += [r.uniform(.05, .6, 3)] * 4
        self.s = np.array(segments)
        self.heights, self.colors = np.array(heights), np.array(colors)
        shade = np.abs(np.sin(np.arctan2(self.s[:, 3] - self.s[:, 1], self.s[:, 2] - self.s[:, 0]) + .6))
        self.shade = .65 + .35 * shade
        self.skirting = r.uniform(.5, .95, 3)
        self.floor, self.plank = r.uniform(.2, .7) * np.array([1, r.uniform(.7, 1), r.uniform(.45, 1)]), r.uniform(.07, .2)
        self.light, self.tint = r.uniform(.3, 1.1), np.array([1, r.uniform(.75, 1), r.uniform(.55, 1)])
        self.radius = r.uniform(.32, .6)
        while True:
            self.pose = np.array([r.uniform(.3, self.w - .3), r.uniform(.3, self.h - .3), r.uniform(-math.pi, math.pi)])
            if self.clearance(self.pose) > .12:
                break

    def hits(self, x, y, dx, dy):
        """Ray lengths in units of (dx, dy), rays by segments. inf is a miss."""
        ax, ay, bx, by = self.s.T
        ex, ey = bx - ax, by - ay
        cross = dx[:, None] * ey - dy[:, None] * ex
        cross = np.where(np.abs(cross) < 1e-9, 1e-9, cross)
        t = ((ax - x) * ey - (ay - y) * ex) / cross
        u = ((ax - x) * dy[:, None] - (ay - y) * dx[:, None]) / cross
        return np.where((t > 1e-3) & (u >= 0) & (u <= 1), t, np.inf)

    def clearance(self, pose):
        """Metres from the car's outline to the nearest thing, 0 inside a box."""
        c, s = math.cos(pose[2]), math.sin(pose[2])
        p = np.c_[pose[0] + c * OUTLINE[:, 0] - s * OUTLINE[:, 1], pose[1] + s * OUTLINE[:, 0] + c * OUTLINE[:, 1]]
        a, e = self.s[:, :2], self.s[:, 2:] - self.s[:, :2]
        rel = p[:, None] - a
        u = np.clip((rel * e).sum(2) / (e * e).sum(1), 0, 1)
        near = np.sqrt(((rel - u[..., None] * e) ** 2).sum(2)).min()
        side = (e[:, 0] * rel[..., 1] - e[:, 1] * rel[..., 0]).reshape(len(p), -1, 4)
        # Boxes run anticlockwise: outside the room, or inside any other box.
        if (side[:, 0] < 0).any() or (side[:, 1:] > 0).all(2).any():
            return 0.0
        return near

    def move(self, pose, action, metres, radius=None):
        way, steer = ARCS[action]
        d = way * metres
        turn = d * steer / (radius or self.radius)
        mid = pose[2] + turn / 2
        return np.array([pose[0] + d * math.cos(mid), pose[1] + d * math.sin(mid), pose[2] + turn])

    def range_mm(self, pose, back, reach, beyond=-1):
        """Nearest thing at least two of nine rays agree on, or `beyond`."""
        angle = pose[2] + (math.pi if back else 0) + np.linspace(-.18, .18, 9)
        x, y = pose[0] + HALF_LONG * math.cos(angle[4]), pose[1] + HALF_LONG * math.sin(angle[4])
        mm = np.sort(self.hits(x, y, np.cos(angle), np.sin(angle)).min(1))[1] * 1000
        mm += self.rng.normal(0, 5)
        return int(mm) if 40 <= mm <= reach else beyond if mm > reach else -1

    def picture(self, pose):
        c, s = math.cos(pose[2]), math.sin(pose[2])
        x, y = pose[0] + HALF_LONG * c, pose[1] + HALF_LONG * s
        side = (np.arange(WIDTH) - WIDTH / 2 + .5) / FOCAL      # right is positive
        dx, dy = c + side * s, s - side * c
        rows = np.arange(HEIGHT)[:, None] - HEIGHT / 2 + .5
        depth = FOCAL * EYE / np.maximum(rows, .5)
        fx, fy = x + depth * dx, y + depth * dy
        plank = np.floor(fy / self.plank)
        grain = .85 + .15 * np.sin(plank * 12.9898) + .04 * np.sin(fx * 40 + plank * 5)
        seam = np.where(fy / self.plank - plank < .05, .6, 1)
        image = (grain * seam)[..., None] * self.floor
        t = self.hits(x, y, dx, dy)
        order = np.argsort(t, 1)[:, :5]
        for k in range(4, -1, -1):
            i = order[:, k]
            z = t[np.arange(WIDTH), i]
            seen = np.isfinite(z)
            z = np.where(seen, z, 1e3)
            bottom, top = FOCAL * EYE / z, FOCAL * (EYE - self.heights[i]) / z
            mask = seen & (rows <= bottom) & (rows >= top)
            fade = self.shade[i] / (1 + .12 * z)
            color = self.colors[i] * fade[:, None]
            image = np.where(mask[..., None], color[None], image)
            skirt = mask & (i < 4) & (rows >= FOCAL * (EYE - .09) / z)
            image = np.where(skirt[..., None], (self.skirting * fade[:, None])[None], image)
        # The car's own nose shows at the bottom of the real picture.
        nose = (np.arange(HEIGHT)[:, None] - 203) > ((np.arange(WIDTH) - 160) / 22.) ** 2
        image = np.where(nose[..., None], np.array([.85, .6, .45]), image)
        image = image * self.light * self.tint
        image = image + self.rng.normal(0, .025, image.shape)
        out = io.BytesIO()
        Image.fromarray((np.clip(image, 0, 1) * 255).astype(np.uint8)).save(out, "JPEG", quality=60)
        return out.getvalue()


class Car:
    """Virtual time. The Gate decides when the motor is on, never the simulator."""

    def __init__(self, room, gate, reach=4000, battery=1.0, fade=.997, open_ok=True):
        # The firmware today treats "nothing in range" as unknown and refuses (open_ok=False).
        self.beyond = 4000 if open_ok else -1
        self.room, self.gate, self.reach = room, gate, reach
        self.battery, self.fade = battery, fade
        self.pose, self.now = room.pose.copy(), 100_000
        self.gesture = self.pictures = self.range_stops = 0
        self.hit = False
        gate.setup(7)
        self.trail = [self.pose.copy()]
        self.sense()
        gate.beat(self.now)
        self.wait(300)

    def sense(self):
        self.front = [self.room.range_mm(self.pose, False, self.reach, self.beyond), self.now]
        self.rear = [self.room.range_mm(self.pose, True, 2000, self.beyond), self.now]
        self.gate.range(self.front[0], self.rear[0], self.now)

    def telemetry(self):
        return dict(ms=self.now, front=list(self.front), rear=list(self.rear), sonar=[-1, 0],
                    hit=0, tilt=0, imu_ok=1, imu=[[self.now, 0, 0, 1, 0, 0, 0]])

    def tick(self):
        self.now += 3
        if self.now % 45 < 3:
            self.gate.beat(self.now)
        if self.now % 66 < 3:
            self.sense()
        self.gate.tick(self.now)

    def wait(self, ms):
        end = self.now + ms
        while self.now < end:
            self.tick()

    def look(self):
        self.pictures += 1
        return self.room.picture(self.pose)

    def step(self, action, ms, delay=60):
        """(result, motor on ms). The command arrives `delay` after its telemetry."""
        r = self.room.rng
        seen, arm = self.now, self.gate.arm()
        self.wait(delay)
        self.gesture += 1
        result = self.gate.step(arm, self.gesture, action.encode(), ms, seen, self.now).decode()
        if result != "accepted":
            self.wait(250)
            return result, 0
        began, startup = self.now, r.uniform(95, 125)
        speed = (.5 if action[0] == "F" else .44) * self.battery * r.normal(1, .1)
        radius = self.room.radius * r.normal(1, .08)
        self.battery = max(.35, self.battery * self.fade)
        while self.gate.active() != b"STOP":
            assert self.now - began < 320, "the Gate let a step run on"
            self.tick()
            if self.now - began > startup:
                self.pose = self.room.move(self.pose, action, speed * .003, radius)
                self.hit = self.hit or self.room.clearance(self.pose) <= .004
        on = self.now - began
        if self.gate.why() != b"complete":
            self.range_stops += 1
        self.wait(260)
        self.trail.append(self.pose.copy())
        return "done", on

    def covered(self):
        return len({(int(p[0] / .2), int(p[1] / .2)) for p in self.trail})


def teacher(room, pose, telemetry):
    """The label a careful driver would give, from the true map. Never used in the exam."""
    def free(action, longest, margin=.045):
        p, gone = pose, 0
        while gone < longest:
            p = room.move(p, action, .05, .5)
            if room.clearance(p) < margin:
                break
            gone += .05
        return gone, p
    front, rear = telemetry["front"][0], telemetry["rear"][0]
    ahead = free("F", .8)[0]
    if front < 0 or front >= 400:
        if ahead >= .75:
            return "F"
        left, right = free("FL", .9)[0], free("FR", .9)[0]
        if max(left, right) >= .25:
            return "FL" if left >= right else "FR"
    options = {}
    for a, then in (("BL", "FR"), ("BR", "FL")):
        gone, p = free(a, .25)
        if gone >= .1 and rear >= 330:
            q, further = p, 0
            while further < .9 and room.clearance(q := room.move(q, then, .05, .5)) >= .045:
                further += .05
            options[a] = further + gone
    if options:
        return max(options, key=options.get)
    if front < 0 or front >= 370:               # a tight spot: creep out if anything is free
        a = max(("FL", "FR", "F"), key=lambda a: free(a, .4, .03)[0])
        if free(a, .4, .03)[0] >= .1:
            return a
    return "STOP"
