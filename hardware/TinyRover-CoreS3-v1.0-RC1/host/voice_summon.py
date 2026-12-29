"""One simulated summons for one trusted wake and one separately selected track.

No sockets, actuators or device-control imports. Only the simulator consumes
these wishes. The caller owns session authentication, expiry, track identity,
fresh sensor sampling and cancellation. Never take these from ASR or /ask.
"""
from dataclasses import dataclass
import math
import re

from summon import FRESH_MS, MOST_MS, NEAR_M, SAME_DEG, SAME_M, STOP_M, Summon


@dataclass(frozen=True)
class Selection:
    session: str
    nonce: str
    track: str                    # stable ID from the independent selection, never list position


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


class Approach:
    """One attempt. On any loss, new frames cannot restart it."""
    def __init__(self, selection, *, permitted=None):
        self.permitted = permitted
        self.selected = selection
        self.plan = Summon()
        self.used = False
        self.last = None

    def allowed(self):
        try:
            return callable(getattr(self.permitted, "confirm", None)) and self.permitted() is True
        except Exception:
            return False

    def command(self, order, now_ms, current_session):
        if not isinstance(order, dict):
            return "refused:order"
        if order.get("intent") == "stop":
            self.used = True
            return self.plan.command(order, now_ms)
        if self.used:
            return "refused:spent"
        self.used = True
        pick = self.selected
        if (not self.allowed() or not isinstance(pick, Selection) or not isinstance(pick.track, str) or not pick.track.strip()
                or not all(isinstance(s, str) and re.fullmatch("[0-9a-f]{32}", s) for s in (pick.session, pick.nonce))
                or current_session != pick.session or order.get("id") != pick.nonce):
            return "refused:selection"
        if (set(order) != {"v", "intent", "id", "source", "session", "age_ms"}
                or order["source"] != "rover-voice" or type(order["v"]) is not int
                or type(now_ms) is not int or now_ms < 0):
            return "refused:order"
        self.plan.session = current_session
        return self.plan.command(order, now_ms)

    def cancel(self, reason="stop"):
        self.used = True
        self.plan.stop(reason)
        return self.plan.wish()

    def watchdog(self, now):
        """Poll even without frames. Check the old deadline before accepting a new picture."""
        p = self.plan
        if p.active():
            if not self.allowed():
                return self.cancel("revoked")
            origin = p.began if self.last is None else p.seen_at
            if type(now) is not int or not 0 <= now - origin < FRESH_MS:
                return self.cancel("stale")
        return None

    def observe(self, now, taken, things, *, session, linked, safe, manual, front, rear, clear, evidence=None):
        """One new spotter frame with track tags, metres and local monotonic ms.
        safe is the simulator's independent health/STOP gate. Missing data stops.
        """
        p = self.plan
        if not p.active():
            return p.wish()
        if linked is not True or session != p.session or safe is not True or manual is not False:
            return self.cancel("interlock")
        stopped = self.watchdog(now)
        if stopped:
            return stopped
        if (type(taken) is not int or taken < p.began or not 0 <= now - taken < FRESH_MS
                or self.last is not None and (now < self.last or taken <= p.seen_at)):
            return self.cancel("stale")
        if now - p.began >= MOST_MS:
            return self.cancel("time")
        self.last = now
        if (not isinstance(clear, (tuple, list)) or len(clear) != 3
                or not all(number(x) and x > 0 for x in (front, rear, *clear))):
            return self.cancel("range")
        # No filtering to "my person" first. Even a bystander with unknown
        # distance is enough to make a detection ambiguous.
        if not isinstance(things, list) or not all(isinstance(t, dict) for t in things):
            return self.cancel("detector")
        people = [t for t in things if t.get("name") == "person"]
        if len(people) != 1 or people[0].get("track") != self.selected.track:
            return self.cancel("target")
        person = people[0]
        deg, metres = person.get("degrees"), person.get("metres")
        if (not number(deg) or abs(deg) > 32 or not number(metres) or metres <= 0
                or not number(person.get("score")) or not .5 <= person["score"] <= 1):
            return self.cancel("direction")
        # The two-repo observer is installed by the trusted controller.
        # An incoming frame cannot opt out of the local evidence requirement.
        def corroborate(box):
            from spotter import place
            observed = place(("person", person["score"], *box))
            return (number(observed["metres"]) and abs(observed["degrees"]-deg) <= 2
                    and abs(observed["metres"]-metres) <= .20)
        try:
            if self.permitted.confirm(evidence, now, taken, corroborate) is not True:
                return self.cancel("continuity")
        except Exception:
            return self.cancel("continuity")
        if p.track:
            _, prev_deg, prev_m = p.track[-1]
            if abs(deg - prev_deg) > SAME_DEG or abs(metres - prev_m) > SAME_M:
                return self.cancel("jump")
        if (any(t.get("name") != "person" and
                (not number(t.get("metres")) or t["metres"] <= NEAR_M) for t in things)
                or min(clear) < STOP_M or front < STOP_M or metres < STOP_M
                or front <= NEAR_M and (abs(deg) > 10 or abs(front - metres) > .20)):
            return self.cancel("obstacle")
        p.picture(taken, people)
        # Let go on the nearer laser immediately. Only corroborating target
        # frames can claim arrival, not a range return from a chair. A delayed
        # picture can still show the person farther away than the live laser.
        if (front <= NEAR_M) != (metres <= NEAR_M):
            p.state, p.why = "waiting", "confirm"
            return p.wish()
        w = p.step(now, front, rear, clear)
        if w["way"] == "back" or (w["way"] == "ahead" and min(clear) < NEAR_M):
            return self.cancel("blocked")
        return w
