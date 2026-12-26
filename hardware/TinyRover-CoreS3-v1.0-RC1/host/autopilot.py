"""Look, remember, take one short step, look again. No network and no hardware here.

The camera sees only what is ahead, so things that leave the picture stay on a
small map that moves with the car, and it never drives into a place no picture
has shown. The rover's own Gate still times every step and enforces the range
limits. Start it with about 20 cm clear all round: that part it cannot see.
"""
import math

import numpy as np

from body import Body
from freespace import COLUMNS

FOCAL = 251.0                       # 320-pixel picture, camera at the front edge
SIDE = (np.arange(COLUMNS) + .5) * 320 / COLUMNS / FOCAL - 160 / FOCAL     # right is positive
HALF_LONG, HALF_WIDE = .10, .055
OUTLINE = np.array([(x, y) for x in np.linspace(-HALF_LONG, HALF_LONG, 7) for y in (-HALF_WIDE, HALF_WIDE)]
                   + [(x, 0) for x in (-HALF_LONG, HALF_LONG)])
ARCS = {"F": (1, 0), "FL": (1, 1), "FR": (1, -1), "BL": (-1, 1), "BR": (-1, -1)}
MARGIN = .06                        # keep this far from anything on the map
TRUST = 1.5                         # metres: farther pictures are too vague to keep
FORGET = 3.0                        # metres driven since: by then the dead reckoning has drifted
STEP_MM, NEAR_MM, FIRST_MS = 60, 40, 150
KEEP = .12                          # metres of preference for turning the same way round
MAX_WAITS = 4                       # then stop and call a person


def arc(action, metres, radius):
    """The car's pose after an arc, as (x, y, heading) in its old frame."""
    way, steer = ARCS[action]
    turn = way * metres * steer / radius
    return way * metres * math.cos(turn / 2), way * metres * math.sin(turn / 2), turn


class Autopilot:
    def __init__(self, limit_ms=300):
        self.body, self.limit = Body(), limit_ms
        self.map = np.zeros((0, 3))         # x ahead, y left, metres driven since
        self.views = []                     # [x, y, heading, metres driven since, distances]
        self.start = [0., 0.]               # where the owner put it down
        self.turns, self.since = 0, 99      # radius samples, steps since the range confirmed the speed
        self.radius, self.waits, self.steer = .45, 0, None
        self.last = None

    def moved(self, ms, yaw, telemetry):
        """Shift the map by the step just taken. `yaw` is the gyro's turn, radians, left positive."""
        if not self.last:
            return
        action, before = self.last
        self.last = None
        after = telemetry["front"][0]
        guess = self.body.predict("F", ms)
        metres = (max(0, ms - 110) * .5 if guess is None else guess) / 1000
        way, steer = ARCS[action]
        if steer:
            # The turning radius is the car's own, so the gyro also tells the distance.
            turned = yaw * way * steer
            self.since += 1
            if turned > .02 and metres > .02:
                # Learn the radius only while the speed is freshly measured, else each would chase the other.
                if self.since <= 4:
                    self.turns += 1
                    self.radius += max(.05, 1 / self.turns) * (float(np.clip(metres / turned, .2, 1.2)) - self.radius)
                elif self.turns >= 4:
                    metres = turned * self.radius
                    self.body.add("F", ms, metres * 1000 / (1 if way > 0 else .9))
        elif 0 < before < 2000 and 0 < after < 2000:
            seen = before - after
            # A jump means the sensor now sees something else.
            if -10 <= seen <= 200 and (guess is None or abs(seen - guess) <= max(15, .5 * guess)):
                self.body.add("F", ms, seen)
                metres = max(0, seen) / 1000
                self.since = 0
        x, y = way * metres * math.cos(yaw / 2), way * metres * math.sin(yaw / 2)
        c, s = math.cos(yaw), math.sin(yaw)
        turn = np.array([[c, -s], [s, c]])
        self.map = np.c_[(self.map[:, :2] - (x, y)) @ turn, self.map[:, 2] + metres]
        self.start = (np.array(self.start) - (x, y)) @ turn
        self.views = [[*((np.array(v[:2]) - (x, y)) @ turn), v[2] - yaw, v[3] + metres, v[4]]
                      for v in self.views if v[3] < FORGET][-60:]

    def known(self, points):
        """Which of these points some picture showed to be clear, or the car has stood on."""
        ok = np.hypot(*(points - self.start).T) < .2
        for x, y, turn, _, ahead in self.views:
            c, s = math.cos(turn), math.sin(turn)
            p = points - (x, y)
            px, py = c * p[:, 0] + s * p[:, 1], c * p[:, 1] - s * p[:, 0]
            z = px - HALF_LONG
            side = -py / np.maximum(z, 1e-3)
            column = np.clip(((side - SIDE[0]) / (SIDE[1] - SIDE[0])).round().astype(int), 0, COLUMNS - 1)
            ok |= (z > .005) & (np.abs(side) <= .5 * 320 / FOCAL) & (z < ahead[column])
            ok |= (np.abs(px) < HALF_LONG + .02) & (np.abs(py) < HALF_WIDE + .02)
        return ok

    def shown(self, action):
        """Whether the ground of the next step is known to be clear."""
        way = ARCS[action][0]
        corners = np.array([(way * HALF_LONG, y) for y in (-HALF_WIDE, 0, HALF_WIDE)])
        points = []
        for metres in (.03, .06, .09):
            x, y, turn = arc(action, metres, self.radius)
            c, s = math.cos(turn), math.sin(turn)
            points.append(corners @ np.array([[c, s], [-s, c]]) + (x, y))
        return self.known(np.concatenate(points)).all()

    def see(self, ahead, telemetry):
        """Replace what the picture shows. Keep what is outside it or hidden behind something."""
        x, y = self.map[:, 0] - HALF_LONG, self.map[:, 1]
        side = -y / np.maximum(x, .02)
        column = np.clip(((side - SIDE[0]) / (SIDE[1] - SIDE[0])).round().astype(int), 0, COLUMNS - 1)
        replaced = (x > .02) & (np.abs(side) < -SIDE[0]) & (x < ahead[column] + .08)
        self.map = self.map[~replaced & (self.map[:, 2] < FORGET)]
        self.views.append([0., 0., 0., 0., ahead])
        near = ahead < TRUST
        new = [np.c_[HALF_LONG + ahead, -SIDE * ahead][near]]
        for key, way in (("front", 1), ("rear", -1)):
            mm = telemetry[key][0]
            if 0 < mm < TRUST * 1000:
                new.append(way * np.array([(HALF_LONG + mm / 1000, mm / 1000 * a) for a in (-.08, 0, .08)]))
        new = np.concatenate(new)
        self.map = np.r_[self.map, np.c_[new, np.zeros(len(new))]]

    def free(self, action, longest, margin=MARGIN, start=(0., 0., 0.)):
        """How far this arc stays clear of the map, and where it ends."""
        gone, pose = 0., start
        here = self.clearance(start)
        while gone < longest - 1e-6:
            x, y, turn = arc(action, gone + .04, self.radius)
            c, s = math.cos(start[2]), math.sin(start[2])
            nxt = start[0] + c * x - s * y, start[1] + s * x + c * y, start[2] + turn
            room = self.clearance(nxt)
            # Already closer than the margin: moving away is fine, moving closer is not.
            if room < margin and room <= here:
                break
            here, gone, pose = max(here, room) if room < margin else margin, gone + .04, nxt
        return gone, pose

    def ranges(self, pose):
        """What the front and rear sensors would read there, from the map."""
        c, s = math.cos(pose[2]), math.sin(pose[2])
        p = self.map[:, :2] - pose[:2]
        x, y = c * p[:, 0] + s * p[:, 1], c * p[:, 1] - s * p[:, 0]
        x, y = x[np.abs(x) > HALF_LONG], y[np.abs(x) > HALF_LONG]
        near = np.abs(y) < .03 + .18 * (np.abs(x) - HALF_LONG)
        ahead, behind = x[near & (x > 0)], -x[near & (x < 0)]
        return (ahead.min() - HALF_LONG if len(ahead) else 9.), (behind.min() - HALF_LONG if len(behind) else 9.)

    def trapped(self, pose):
        front, rear = self.ranges(pose)
        return front < .40 and rear < .36

    def option(self, action, longest, least, then=None):
        """How attractive this arc is, or None when too little of it is free.

        Preferences only rank arcs that are already free enough.
        """
        gone, pose = self.free(action, longest)
        shown = self.shown(action)
        # Ahead only the camera sees the sides. Behind, the rear sensor watches too.
        if gone < least - 1e-6 or not (shown or then):
            return None
        score = gone - (0 if shown else .5) + (KEEP if (then or action) == self.steer else 0)
        if then:
            score += self.free(then, .8, start=pose)[0]
        elif gone > .2:
            pose = self.free(action, .2)[1]
        return score - (1 if self.trapped(pose) else 0)

    @staticmethod
    def best(options):
        options = {a: s for a, s in options.items() if s is not None}
        return max(options, key=options.get) if options else None

    def clearance(self, pose):
        if not len(self.map):
            return 9.
        c, s = math.cos(pose[2]), math.sin(pose[2])
        p = self.map[:, :2] - pose[:2]
        x, y = np.abs(c * p[:, 0] + s * p[:, 1]), np.abs(c * p[:, 1] - s * p[:, 0])
        dx, dy = np.maximum(x - HALF_LONG, 0), np.maximum(y - HALF_WIDE, 0)
        return float(np.sqrt(dx * dx + dy * dy).min())

    def decide(self, ahead, telemetry):
        """(action, press ms, why). STOP with why "stuck" means a person must help."""
        self.see(np.asarray(ahead, float), telemetry)
        front, rear = telemetry["front"][0], telemetry["rear"][0]
        action, why = None, "clear"
        if front >= 390:
            if self.free("F", .72)[0] >= .7 and self.shown("F"):
                action = "F"
            else:
                action = self.best({a: self.option(a, .92, .28) for a in ("FL", "FR")})
                why = "turn"
        if action is None and rear >= 320:
            reach = min(.24, max(.08, rear / 1000 - .30))
            action, why = self.best({a: self.option(a, reach, .08, then)
                                     for a, then in (("BL", "FR"), ("BR", "FL"))}), "back"
        if action is None and front >= 360:         # a tight spot: creep if anything is free
            room = {a: self.free(a, .4, .04)[0] for a in ("FL", "FR", "F") if self.shown(a)}
            best = max(room, key=room.get, default=None)
            if best and room[best] >= .12:
                action, why = best, "creep"
        self.waits = 0 if action else self.waits + 1
        if action is None:
            return "STOP", 0, "stuck" if self.waits > MAX_WAITS else "wait"
        # Keep turning the same way round: backing left and then ahead right is one manoeuvre.
        self.steer = dict(FL="FL", FR="FR", BL="FR", BR="FL").get(action, None)
        self.last = action, front
        return action, self.press(NEAR_MM if why == "creep" or front < 500 or why == "back" and rear < 450 else STEP_MM), why

    def press(self, mm):
        if "F" not in self.body.fit:
            return FIRST_MS
        return max(60, self.body.press_for("F", mm, self.limit) or self.limit)
