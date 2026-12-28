"""Come to me: turns what spotter.py sees into "a bit left, straight on, a bit right, there, lost".

Pure logic with the clock handed in. It sends nothing and drives nothing: what comes out is a wish,
and the rover's own limits (Gate, STOP, link, ranges) always have the last word. See docs/Summon.md.

"Me" is the person seen nearest when the call came; nobody is recognised. For every person, not only
that one, it stops earlier than for a thing, never later. Without a fresh sighting it does not go:
the last direction is never driven on from memory.
"""
import math

STOP_M = .6                     # what must be left to a person when it stands
ROLL_M = .45                    # rolling out at 0.4 m/s (Roam.h: 0.85 s x speed) and 0.3 s of old picture
NEAR_M = STOP_M + ROLL_M        # so it lets go here
CALL_MS = 3000                  # a call older than this is not obeyed
FRESH_MS = 700                  # as Roam::eyeFresh
LOST_MS = 15000                 # nobody seen for so long ends it
MOST_MS = 60000                 # and so does this, whatever happens
SURE_OF = 2                     # sightings within AGAIN_MS before it goes: each picture finds a person only about half the time
AGAIN_MS = 1500
SAME_DEG, SAME_M = 25, .8       # a sighting farther off than this is somebody else
FAST_M, FAST_DEG = 1.3, 60      # per second: the person moves, wait
STEADY_MS = 1000                # and go on this long after
WHILE_MS = 400                  # motion is judged over at least this long
STRAIGHT_DEG, KEEP_DEG = 9, 5   # start and stop steering
WIDE_M = 2.5                    # turning circle it can count on: a person inside it needs a swing backward first
REAR_M, SWINGS = .7, 4          # room behind for that, and how often in a row
CAME_M = .45                    # the laser may show the person this much nearer than last seen
FREE_M = .8                     # free floor wanted on the way it goes


class Summon:
    def __init__(self):
        self.done = []              # ids of calls already obeyed
        self.state, self.why = "idle", ""
        self.id = None
        self.session = None         # the wake-up the voice is in now; None: no voice connected, no call counts

    def active(self):
        return self.state in ("searching", "coming", "waiting")

    def command(self, order, now_ms):
        """One spoken order (docs/Summon.md). `stop` always works; `come` is once, only when new, and only from
        the present session. A summons already under way goes on when the talk is over: that takes 6 s."""
        if order.get("intent") == "stop":
            self.stop("stop")
            return self.state
        if order.get("intent") != "come" or order.get("v") != 1:
            return "refused:unknown"
        key, age = order.get("id"), order.get("age_ms")
        if not isinstance(key, str) or not key or type(age) is not int or not 0 <= age < CALL_MS:
            return "refused:stale"
        if self.session is None or order.get("session") != self.session:
            return "refused:session"
        if key in self.done:
            return "refused:repeated"
        if self.active():
            return "refused:busy"
        self.done = self.done[-99:] + [key]
        self.id, self.state, self.why = key, "searching", ""
        self.began = self.seen_at = now_ms
        self.track, self.wait_until, self.steer, self.swings, self.best = [], 0, 0, 0, math.inf
        self.near, self.swinging, self.side = [], None, 0
        return "accepted"

    def stop(self, why="stop"):
        if self.active():
            self.state, self.why = "stopped", why

    def end(self, state, why):
        self.state, self.why = state, why
        return self.wish()

    def wish(self, way="stand", steer=0):
        """way: stand, ahead or back; steer: 1 left, -1 right. Back with 1 swings the NOSE to the left."""
        last = self.track[-1] if getattr(self, "track", None) else None
        return dict(state=self.state, why=self.why, way=way, steer=steer, metres=last and last[2], degrees=last and last[1])

    def picture(self, taken_ms, things):
        """One answer of the detector, `things` as spotter.spot gives them. No answer (None) is not told."""
        if not self.active() or (self.track and taken_ms <= self.track[-1][0]):
            return
        people = [t for t in things if t["name"] == "person" and t["metres"] is not None]
        if any(t["metres"] <= NEAR_M for t in people):          # whoever it is
            self.near = [t for t in self.near if t > taken_ms - AGAIN_MS] + [taken_ms]
        if self.track and self.track[-1][0] > taken_ms - AGAIN_MS:
            _, deg, m = self.track[-1]
            people = [t for t in people if abs(t["degrees"] - deg) <= SAME_DEG and abs(t["metres"] - m) <= SAME_M]
            people.sort(key=lambda t: abs(t["degrees"] - deg) / SAME_DEG + abs(t["metres"] - m) / SAME_M)
        if not people:
            return
        # `spot` puts the nearest first: that is "me" when the call came.
        me = people[0]
        if not self.track or self.track[-1][0] <= taken_ms - AGAIN_MS:
            self.track = []
        self.seen_at = taken_ms
        self.track = [p for p in self.track if p[0] > taken_ms - AGAIN_MS] + [(taken_ms, me["degrees"], me["metres"])]
        if me["metres"] < self.best - .3:           # it gets nearer
            self.best, self.swings = me["metres"], 0
        old = [p for p in self.track if p[0] <= taken_ms - WHILE_MS]
        if old:
            t, deg, m = old[-1]
            s = (taken_ms - t) / 1000
            if abs(me["metres"] - m) / s > FAST_M or abs(me["degrees"] - deg) / s > FAST_DEG:
                self.wait_until = taken_ms + STEADY_MS

    def step(self, now, front, rear, free=None):
        """What to do now. `front`, `rear`: laser metres, infinity for nothing in reach, None for no reading.
        `free`: free floor [left, middle, right] in metres from roam_eyes, None when not known."""
        if not self.active():
            return self.wish()
        if now - self.began >= MOST_MS:
            return self.end("lost", "time")
        if now - self.seen_at >= LOST_MS:
            return self.end("lost", "nobody" if not self.track else "out_of_sight")
        if front is None or rear is None:
            self.state, self.why = "waiting", "range"
            return self.wish()
        age = now - self.track[-1][0] if self.track else math.inf
        if self.near and now - self.near[-1] < AGAIN_MS:        # one sighting stands it, a second ends it
            if len(self.near) > 1 and self.track[-1][2] <= NEAR_M:
                return self.end("arrived", "person")
            self.state, self.why = "waiting", "person_near"
            return self.wish()
        # So near it sees only shoes and may miss them: the laser still has what stood there.
        if age < 3000 and front <= NEAR_M and self.track[-1][2] - front < CAME_M and abs(self.track[-1][1]) < 12:
            return self.end("arrived", "laser")
        if age >= FRESH_MS or len(self.track) < SURE_OF:
            # Out of the side of the picture: one swing toward where it went. Otherwise stand and look.
            if self.track and age >= FRESH_MS and abs(self.track[-1][1]) > 20 and self.track[-1][2] > NEAR_M + .3:
                return self.swing(now, rear, 1 if self.track[-1][1] > 0 else -1, "out_of_sight")
            self.state, self.why = ("waiting", "out_of_sight") if self.track else ("searching", "")
            return self.wish()
        if now < self.wait_until:
            self.state, self.why = "waiting", "moving"
            return self.wish()
        _, deg, metres = self.track[-1]
        if front < NEAR_M:                      # a thing: the person is farther away or to the side
            return self.swing(now, rear, 1 if deg > 0 else -1, "blocked")
        if abs(deg) > STRAIGHT_DEG and metres < 2 * WIDE_M * math.sin(math.radians(abs(deg))) * .8:
            return self.swing(now, rear, 1 if deg > 0 else -1, "too_sharp")
        self.steer = (1 if deg > 0 else -1) if abs(deg) > (KEEP_DEG if self.steer else STRAIGHT_DEG) else 0
        steer = self.steer
        if free:
            open_ = dict(zip((1, 0, -1), free))
            enough = min(FREE_M, metres - .3)
            if open_[steer] < enough:           # round it, on the side nearer to the person
                can = [s for s in (1, 0, -1) if open_[s] >= enough]
                if not can:
                    return self.swing(now, rear, 1 if deg > 0 else -1, "blocked")
                steer = min(can, key=lambda s: abs(s * 15 - deg))
        self.state, self.why, self.swinging = "coming", "", None
        return self.wish("ahead", steer)

    def swing(self, now, rear, side, why):
        """A short way back with the wheels turned, so that the nose comes round to `side`."""
        self.state, self.why = "waiting", why
        if self.swinging is None or now - self.swinging >= 3000:        # moving 1.4 s, then look for 1.6 s
            if rear < REAR_M or self.swings >= SWINGS:
                return self.wish()
            self.swings += 1
            self.swinging, self.side = now, side
        if now - self.swinging < 1400 and rear >= REAR_M - .2:
            return self.wish("back", self.side)
        return self.wish()
