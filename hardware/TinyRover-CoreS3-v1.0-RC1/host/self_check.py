"""Measure how far short forward and backward presses move the rover today.

It drives through the running Mac console, exactly like a held button, and
measures with the front range sensor against a board. Someone must watch the
rover. Firmware with STEP times each press itself. Older firmware is driven like
a held button and still stops 200 ms after the last renewal.
"""
import argparse
import http.client
import json
import re
import statistics
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlencode

from body import MAX_PRESS_MS, Body

KEEP_MM = 350           # never press forward when closer than this
MARGIN_MM = 250         # extra room before a forward press, on top of the last travel
START_MM = (700, 1500)  # where the board must be at the start
LADDER_MS = (80, 110, 150, 200)
MOVED_MM = 10
MAX_STEP_MM = 300
MAX_YAW_DEG = 15
REPEATS = 3
LATE_MS = 25
REAR_KEEP_MM = 350      # training only: never press backward when closer than this
BACK_SLACK_MM = 40      # training only: how far behind the starting point it may end
TRAIN_STEPS = 16
EXAM_MM = (25, 40, 55)  # distances asked for afterwards, in each direction
EXAM_LIMIT_MM = 10      # the exam passes when the median model error is within this

GAP_MS = 100            # the rover samples every 15 ms
LOST_MS, LONGEST_GAP_MS = 500, 300      # more than this missing and a turn could go unseen

class Abort(Exception):
    pass


class SelfCheck:
    yaw_may_miss = False    # True: a turn that was not measured is None instead of the end
    pictures_flow = False   # with eco: keep the pictures at full rate after all
    eco = False             # True: pictures at about one a second plus one after each step
    window = 10             # steady readings needed to call it stopped
    fresh_ns = 300_000_000
    start_mm = START_MM
    ended = "complete"      # how the rover reports a press that ran its full length

    def __init__(self, port, captures, note=print):
        self.port, self.captures, self.note = port, Path(captures), note
        self.http = http.client.HTTPConnection("127.0.0.1", port, timeout=.3)
        self.origin = f"http://127.0.0.1:{port}"
        self.file = None
        self.rows = []
        self.imu = {}
        self.pictures = 0
        self.done = threading.Event()

    def get(self, path, conn=None):
        conn = conn or self.http
        conn.request("GET", path)
        r = conn.getresponse()
        return r, r.read()

    def keep_video(self):
        """The rover sends pictures and ranges at full rate only while watched."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=1)
        while not self.done.wait(.3):
            try:
                self.get("/frame", conn)
            except (OSError, http.client.HTTPException):
                conn.close()

    def post(self, op, **query):
        query.update(op=op, stamp=time.monotonic_ns())
        self.http.request("POST", "/bench?" + urlencode(query),
                          headers={"Origin": self.origin, "X-Station": self.ui})
        r = self.http.getresponse()
        r.read()
        return r

    def read(self):
        """Append new telemetry from the console's own recording."""
        if self.file is None:
            newest = max(self.captures.glob("*/events.jsonl"), key=lambda p: p.stat().st_mtime)
            self.file = newest.open("rb")
            self.file.seek(0, 2)
            self.tail = b""
        self.tail += self.file.read()
        *lines, self.tail = self.tail.split(b"\n")
        for line in lines:
            e = json.loads(line)
            self.pictures += e.get("type") == "frame"
            if e.get("type") in ("frame", "state") and "front" in e:
                self.rows.append(e)
                self.imu.update((p[0], p[1:]) for p in e.get("imu") or [])
        del self.rows[:-400]

    def latest(self):
        self.read()
        if not self.rows or time.monotonic_ns() - self.rows[-1]["logged_ns"] > self.fresh_ns:
            raise Abort("no fresh telemetry")
        e = self.rows[-1]
        if e["hit"] or e["tilt"] or not e["imu_ok"]:
            raise Abort("impact, tilt or no IMU")
        return e

    @staticmethod
    def front(e, side="front"):
        mm, at = e[side]
        return mm if mm > 0 and (e["ms"] - at) & 0xffffffff < 220 else None

    def settle(self):
        """Median of steady front readings with the rover stopped."""
        time.sleep(.5)
        self.rows.clear()
        end = time.monotonic() + 4
        while time.monotonic() < end:
            time.sleep(.03)
            self.read()
            window = self.rows[-self.window:]
            if len(window) < self.window:
                continue
            self.latest()
            v = [self.front(e) for e in window]
            if None not in v and max(v) - min(v) <= 20 and all(e["active"] == "STOP" for e in window):
                span = window[-1]["ms"] - window[0]["ms"]
                self.bias = self.yaw(window[0]["ms"], window[-1]["ms"]) / span if span > 0 else 0
                return statistics.median(v)
        raise Abort("front range not steady: is the board in place?")

    def missing(self, since, until):
        """(total, longest) time without gyro samples, both ends included."""
        t = [since, *sorted(t for t in self.imu if since <= t <= until), until]
        gaps = [b - a for a, b in zip(t, t[1:]) if b - a > GAP_MS]
        return sum(gaps), max(gaps, default=0)

    def yaw(self, since, until):
        points = sorted((t, p) for t, p in self.imu.items() if since <= t <= until)
        rates = []
        for t, p in points:
            g = sum(x * x for x in p[:3]) ** .5 or 1
            rates.append((t, sum(p[i] * p[i + 3] for i in range(3)) / g))
        total = 0
        for (a, p), (b, q) in zip(rates, rates[1:]):
            rate = (p + q) / 2
            if b - a > GAP_MS:  # Samples are missing. One shaken neighbour must not stand for all of
                                # them: on 2026-12-26 that made a 5 degree turn the camera did not see.
                rate = statistics.median(r for t, r in rates if a - 150 < t < b + 150)
            total += rate * (b - a) / 1000
        return total

    def press(self, action, ms):
        end = time.monotonic() + 2
        while True:             # The console confirms the last stop before a new press.
            r, _ = self.get("/pad?sight=1" if self.eco else "/pad")
            if r.getheader("X-Drive") == "ready":
                break
            if time.monotonic() > end:
                raise Abort("not ready: " + (r.getheader("X-Refused") or "unknown"))
            time.sleep(.05)
        e = self.latest()
        g = dict(token=str(uuid.uuid4()), session=r.getheader("X-Session"), arm=r.getheader("X-Arm"),
                 a=action)
        number, since = e["id"], e["ms"]
        if self.limit:
            r = self.post("step", ms=ms, **g, **(dict(sight=1, **({} if self.pictures_flow else dict(eco=1))) if self.eco else {}))
            if r.status != 200:
                raise Abort("step refused: " + (r.getheader("X-Refused") or "unknown"))
            return number, since
        try:
            if self.post("begin", **g).status != 200:
                raise Abort("press refused")
            due = time.monotonic()
            end = due + ms / 1000
            while time.monotonic() < end:
                if self.post("hold", **g).status != 200:
                    raise Abort("hold refused")
                e = self.latest()
                mm = self.front(e)
                if action == "F" and (mm is None or mm < KEEP_MM):
                    raise Abort("board too close or lost")
                if action == "B" and self.watch_rear:
                    self.rear_clear(e)
                due += .025
                time.sleep(max(0, min(due, end) - time.monotonic()))
        finally:
            self.release(g)
        return number, since

    def rear_clear(self, e):
        mm = self.front(e, "rear")
        if mm is None or mm < REAR_KEEP_MM:
            raise Abort("something behind, or rear range lost")

    def release(self, g):
        for _ in range(2):
            try:
                self.post("release", **g)
                return
            except (OSError, http.client.HTTPException):
                self.http.close()       # The rover stops by itself if this fails too.

    def drive(self, action, ms):
        """One press: (front range after it, what it did, last telemetry)."""
        bias = self.bias        # gyro drift per ms, measured at rest just before
        bumps = [self.latest().get(k) for k in ("hit_ms", "tilt_ms")]
        number, since = self.press(action, ms)
        after = self.settle()
        e = self.rows[-1]
        # The flags last one second, less than it takes to settle. Their times stay.
        if bumps != [e.get(k) for k in ("hit_ms", "tilt_ms")]:
            raise Abort("impact or tilt during the last step")
        driven = (e["end"] - e["start"]) & 0xffffffff if e["id"] != number else 0
        lost, longest = self.missing(since, e["ms"])
        yaw = round(self.yaw(since, e["ms"]) - bias * (e["ms"] - since), 1)
        if lost > LOST_MS or longest > LONGEST_GAP_MS:
            if not self.yaw_may_miss:
                raise Abort(f"turn not measured: {lost} ms without gyro")
            yaw = None
        return after, dict(action=action, asked_ms=ms, driven_ms=driven, yaw_deg=yaw, gyro_lost_ms=lost), e

    def record(self, result, e):
        self.steps.append(result)
        self.note(json.dumps(result))
        if not result["driven_ms"]:
            raise Abort("the rover did not accept the press")
        if self.limit and e["why"] != self.ended:
            raise Abort("the rover stopped the step early")

    def step(self, action, ms, before):
        after, result, e = self.drive(action, ms)
        moved, yaw = round((before - after) * (1 if action == "F" else -1)), result["yaw_deg"]
        self.record(dict(result, moved_mm=moved, front_mm=after), e)
        if moved < -MOVED_MM:
            raise Abort("moved the wrong way")
        if moved > MAX_STEP_MM or abs(yaw) > MAX_YAW_DEG:
            raise Abort("moved too far or turned")
        return after, moved

    def measure(self, here, result):
        origin = here

        def forward(ms, last):
            if here < KEEP_MM + MARGIN_MM + last:
                raise Abort("not enough room ahead")
            return self.step("F", ms, here)

        for ms in LADDER_MS:                    # shortest press that moves it
            here, moved = forward(ms, 0)
            if moved > MOVED_MM:
                break
        else:
            raise Abort("no movement up to %d ms" % LADDER_MS[-1])
        back = 0
        for _ in range(REPEATS):
            # Backward only over ground just covered: nothing looks behind.
            here, back = self.step("B", ms, here)
            here, moved = forward(ms, moved)
        if origin - here < MOVED_MM and back > MOVED_MM:
            self.note("note: it drifts backward overall")
        for a, name in (("F", "forward"), ("B", "backward")):
            mine = [s for s in self.steps if s["action"] == a and s["asked_ms"] == ms]
            # A late release makes a longer press. Report it, but do not average it in.
            v = [s["moved_mm"] for s in mine if abs(s["driven_ms"] - ms) <= LATE_MS]
            if len(v) < 2:
                raise Abort("too many late releases: is the Mac busy?")
            result[name] = dict(ms=ms, median_mm=statistics.median(v), low=min(v), high=max(v),
                                n=len(v), late=len(mine) - len(v))
        result["ok"] = all(result[k]["low"] > MOVED_MM for k in ("forward", "backward"))

    def train(self, here, result):
        """Learn both directions, then ask for distances and see how close it gets."""
        body, origin = Body(), here
        longest = min(self.limit or MAX_PRESS_MS, MAX_PRESS_MS)

        def go(action, ms):
            nonlocal here
            # Before there is a fit, assume a fast rover.
            expected = body.predict(action, ms)
            expected = ms * .5 if expected is None else expected
            if action == "F" and here - expected < KEEP_MM + MARGIN_MM:
                return None
            if action == "B":
                if here + expected > origin + BACK_SLACK_MM:
                    return None         # stay on ground it has just covered
                self.rear_clear(self.latest())
            guess = body.predict
            here, moved = self.step(action, ms, here)
            driven = self.steps[-1]["driven_ms"]
            said = guess(action, driven)
            self.steps[-1]["predicted_mm"] = None if said is None else round(said)
            body.add(action, driven, moved)
            return moved

        base = None
        for ms in (110, 150, 200, 260, min(longest, 330)):
            moved = go("F", ms)
            if moved is None:
                raise Abort("not enough room ahead")
            if moved > MOVED_MM:
                base = ms
                break
        if base is None:
            raise Abort("no movement: charge the drive battery")
        lengths = [min(longest, base + x) for x in (100, 0, 150, 50)]
        count = dict(F=0, B=0)
        while sum(count.values()) < TRAIN_STEPS:
            action = "B" if count["B"] < count["F"] else "F"
            for a in (action, "F" if action == "B" else "B"):
                if go(a, lengths[count[a] % len(lengths)]) is not None:
                    count[a] += 1
                    break
            else:
                raise Abort("no room to train in either direction")
        result["trained"] = body.summary()
        exam = []
        for mm in EXAM_MM:
            for a in "FB":
                # A weak battery may not reach the longest distance in one press.
                reach = body.predict(a, longest) or 0
                target = round(mm * min(1, .9 * reach / EXAM_MM[-1]))
                ms = body.press_for(a, target, longest)
                if ms is None or go(a, ms) is None:
                    exam.append(dict(action=a, target_mm=target, skipped=True))
                    continue
                s = self.steps[-1]
                exam.append(dict(action=a, target_mm=target, moved_mm=s["moved_mm"], predicted_mm=s["predicted_mm"]))
        done = [x for x in exam if "moved_mm" in x and x["predicted_mm"] is not None]
        result.update(exam=exam, body=body.summary(), history=body.steps)
        if len(done) < 4:
            raise Abort("too few exam steps")
        result["model_error_mm"] = statistics.median(abs(x["predicted_mm"] - x["moved_mm"]) for x in done)
        result["target_error_mm"] = statistics.median(abs(x["target_mm"] - x["moved_mm"]) for x in done)
        result["ok"] = result["model_error_mm"] <= EXAM_LIMIT_MM

    def run(self, train=False):
        self.steps, result = [], dict(ok=False)
        self.watch_rear = train
        watcher = threading.Thread(target=self.keep_video, daemon=True)
        try:
            page = self.get("/")[1].decode()
            self.ui = re.search(r"['\"]([0-9a-f]{32})['\"]", page).group(1)
            self.limit = int(self.get("/pad")[0].getheader("X-Step") or 0)
            if not self.eco or self.pictures_flow:
                watcher.start()
            time.sleep(1)
            self.read()
            here = self.settle()
            e = self.latest()
            if e.get("vbus") == 1:
                raise Abort("unplug the USB cable first")
            low, high = self.start_mm
            if not low <= here <= high:
                raise Abort(f"board at {here:.0f} mm, need {low}-{high}")

            (self.train if train else self.measure)(here, result)
        except Abort as x:
            result["why"] = str(x)
        except (OSError, http.client.HTTPException, ValueError, AttributeError) as x:
            result["why"] = "console: " + repr(x)[:80]
        finally:
            self.done.set()
            try:
                if hasattr(self, "ui"):
                    self.http.close()
                    self.post("stop")
            except (OSError, http.client.HTTPException):
                pass
            self.http.close()
            if self.file:
                self.file.close()
        result["steps"] = self.steps
        return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--captures", type=Path, required=True)
    p.add_argument("--port", type=int, default=18788)
    p.add_argument("--watching", action="store_true", required=True,
                   help="confirm that someone is next to the rover and can cut its power")
    p.add_argument("--log", type=Path, help="append the result to this file, to compare days")
    p.add_argument("--train", action="store_true",
                   help="learn travel for different press lengths; also needs a clear rear sensor")
    a = p.parse_args()
    outcome = SelfCheck(a.port, a.captures).run(a.train)
    print(json.dumps({k: v for k, v in outcome.items() if k not in ("steps", "history")}))
    if a.log:
        with a.log.open("a") as f:
            f.write(json.dumps(dict(outcome, at=time.strftime("%Y-%m-%d %H:%M:%S"))) + "\n")
