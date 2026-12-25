"""Manual drive end to end: the real station (pinned host + deck-native.patch + manual-drive.patch) on loopback, a fake
CoreS3 that speaks the real WebSocket protocol (HMAC, hello, frames, acks) with Gate.h's WEB_BENCH rules, and the real
tinyrover_drive_panel Controller sending through the station's console.

    TINYROVER_HOST=<patched host/ dir> TINYROVER_PYTHON=<python with aiohttp, numpy, pillow> \
        python -m unittest test_tinyrover_drive_end_to_end_vm -v

Skipped without TINYROVER_HOST. Ports 8765 and 8787 on 127.0.0.1 must be free. Nothing leaves loopback; the fake car
has no motor, its "motion" is Gate.moving, logged with the time it changed.
"""
import asyncio
import hmac
import io
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid

PYTHON = os.environ.get("TINYROVER_PYTHON", sys.executable)
SOURCE = os.environ.get("TINYROVER_SOURCE")     # an unpatched fec654b tree: both hosts are built with the Deck's applier
PACKAGE = "hardware/TinyRover-CoreS3-v1.0-RC1/host"
_BUILT = {}


def built_host(manual):
    """host/ of fec654b + deck-native.patch (+ manual-drive.patch), applied by tinyrover_service.apply_patch."""
    if manual not in _BUILT:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import tinyrover_service as T
        here = Path(__file__).resolve().parent
        patch = (here / T.PATCH_MEMBER).read_bytes()
        if manual:
            patch += (here / T.MANUAL_PATCH_MEMBER).read_bytes()
        tree = Path(tempfile.mkdtemp(prefix="trhost-"))
        shutil.copytree(SOURCE, tree / "src")
        T.apply_patch(tree / "src", patch)
        _BUILT[manual] = str(tree / "src" / PACKAGE)
    return _BUILT[manual]


# The manual-drive host: built from TINYROVER_SOURCE, else TINYROVER_MANUAL_HOST (test_tinyrover_drive_e2e's name for
# it; its TINYROVER_HOST is the default build's host), else TINYROVER_HOST.
HOST = ((built_host(True) if SOURCE else None) or os.environ.get("TINYROVER_MANUAL_HOST")
        or os.environ.get("TINYROVER_HOST"))
DEFAULT_HOST = built_host(False) if SOURCE else HOST    # without SOURCE: the manual host, run without the flag
MASK = 0xFFFFFFFF
ACTS = ("STOP", "F", "B", "L", "R", "FL", "FR", "BL", "BR")
BASE_US = (MASK - 6000) * 1000       # the fake car's msNow() wraps about 6 s after it starts


class Gate:
    """Gate.h (TinyRover-Learn codex/cores3-link-recovery 25ab6d7), the WEB_BENCH paths, in wrapping ms."""

    def __init__(self, log):
        self.mode, self.arm, self.hold_at, self.web_gesture, self.hb = "LOCK", 0, 0, 0, 0
        self.serial = self.start = self.ended = self.number = self.duration = 0
        self.linked = self.cool = False
        self.cool_ms = 200              # Gate.h's cool-down; a test lengthens it to make the CoreS3 answer busy
        self.moving, self.last, self.why = 0, 0, "boot"
        self.log = log

    def _release(self, now, reason):
        if self.moving:
            self.duration = (now - self.start) & MASK
            self.ended = now
            self.cool = True
            self.log(ACTS[self.moving], "end", reason)
            self.moving = 0
        self.why = reason

    def stop(self, now, reason):
        self._release(now, reason)
        self.mode = "LOCK"
        self.arm += 1

    def beat(self, now):
        if self.linked and (now - self.hb) & MASK >= 300 and self.mode == "WEB_BENCH":
            self.stop(now, "link_timeout")
        self.linked, self.hb = True, now
        if self.mode == "LOCK":
            self.mode, self.web_gesture, self.why = "WEB_BENCH", 0, "ready"

    def tick(self, now):
        if self.linked and (now - self.hb) & MASK >= 300:
            self.linked = False
            if self.mode == "WEB_BENCH":
                self.stop(now, "link_timeout")
        if self.mode == "WEB_BENCH" and self.moving and (now - self.hold_at) & MASK >= 200:
            self._release(now, "hold_timeout")
        if self.cool and (now - self.ended) & MASK >= self.cool_ms:
            self.cool = False

    def hold_web(self, key, gesture, action, now):
        self.tick(now)
        if self.mode != "WEB_BENCH" or key != self.arm:
            return "locked"
        if action < 1 or action > 8 or not gesture:
            return "invalid"
        if self.moving:
            if gesture != self.web_gesture or action != self.moving:
                return "busy"
            self.hold_at = now
            return "holding"
        if gesture <= self.web_gesture:
            return "stale"
        if self.cool:
            return "busy"
        self.web_gesture, self.hold_at = gesture, now
        self.start, self.duration, self.moving, self.last = now, 0, action, action
        self.number += 1
        self.why = "hold"
        self.log(ACTS[action], "begin", "hold")
        return "accepted"

    def release_web(self, key, gesture, now):
        if self.mode != "WEB_BENCH" or key != self.arm:
            return "locked"
        if not gesture or gesture < self.web_gesture:
            return "stale"
        self.web_gesture = gesture
        if self.moving:
            self._release(now, "released")
        return "released"


def jpeg(level):
    from PIL import Image
    out = io.BytesIO()
    Image.new("L", (320, 240), level % 256).save(out, "JPEG", quality=65)
    return out.getvalue()


class FakeS3(threading.Thread):
    """The CoreS3 side of Link.h: hello, HB/HOLD/REL/STOP/MOVE with acks, a frame every 100 ms."""

    def __init__(self, key):
        super().__init__(daemon=True)
        self.key = key
        self.t0 = time.monotonic()
        self.lock = threading.Lock()
        self.motion = []        # (monotonic s, action, "begin"|"end", why)
        self.gate = Gate(self._log)
        self.sensors = {"front": 900, "rear": 900, "sonar": 1000, "imu_ok": True, "hit": False, "tilt": False}
        self.frames_on = True
        self.mute = False               # a silent uplink: the link stays up, nothing comes back (no frame, no ack)
        self.hold_picture = None        # (capture_us, seq to come) of a picture sent late on purpose
        self.late = None
        self.sent_frames = []           # (seq, capture_us)
        self.commands = []              # (op, seq, key, action)
        self.connected = threading.Event()
        self.drop = threading.Event()
        self.quit = threading.Event()
        self.loop = None

    def _log(self, action, what, why):
        self.motion.append((time.monotonic(), action, what, why))

    def us(self):
        return BASE_US + int((time.monotonic() - self.t0) * 1e6)

    def ms(self):
        return (self.us() // 1000) & MASK

    def moving(self):
        with self.lock:
            return ACTS[self.gate.moving]

    def run(self):
        asyncio.run(self.main())

    async def main(self):
        import aiohttp
        while not self.quit.is_set():
            self.drop.clear()
            try:
                async with aiohttp.ClientSession() as http:
                    async with http.ws_connect("ws://127.0.0.1:8765/rover", autoping=True) as ws:
                        await self.session(ws)
            except (aiohttp.ClientError, OSError, asyncio.TimeoutError):
                pass
            with self.lock:
                self.gate.stop(self.ms(), "disconnect")
                self.gate.linked, self.gate.serial = False, 0
            self.connected.clear()
            await asyncio.sleep(0.3)

    def pack(self, header, picture=b""):
        body = json.dumps(header, separators=(",", ":")).encode() + b"\n" + picture
        return hmac.digest(self.key, body, "sha256") + body

    async def session(self, ws):
        self.tag = secrets.randbits(31) | 1
        self.epoch = secrets.token_hex(8).upper()
        await ws.send_bytes(self.pack({"type": "hello", "v": 1, "epoch": self.epoch, "session": self.tag,
                                       "device": "Rover-E2E", "camera": 1, "reset_reason": 1}))
        tasks = [asyncio.create_task(self.receive(ws)), asyncio.create_task(self.frames(ws)),
                 asyncio.create_task(self.ticker())]
        while not self.drop.is_set() and not self.quit.is_set() and not ws.closed:
            await asyncio.sleep(0.01)
        for t in tasks:
            t.cancel()
        await ws.close()

    async def ticker(self):
        while True:
            with self.lock:
                self.gate.tick(self.ms())
            await asyncio.sleep(0.004)

    async def receive(self, ws):
        import aiohttp
        async for msg in ws:
            if msg.type != aiohttp.WSMsgType.BINARY:
                break
            rx = self.us()
            data = msg.data
            if not hmac.compare_digest(data[:32], hmac.digest(self.key, data[32:], "sha256")):
                continue
            tag, serial, op, seq, key, a, _ms, _ttl = data[32:].decode().split()
            tag, serial, seq, key = int(tag), int(serial), int(seq), int(key)
            with self.lock:
                if tag != self.tag or serial <= self.gate.serial:
                    continue
                self.gate.serial = serial
                now = (rx // 1000) & MASK
                self.commands.append((op, seq, key, a))
                if op == "HB":
                    self.gate.beat(now)
                    self.connected.set()
                    what = "hb"
                elif op == "STOP":
                    self.gate.stop(now, "stop")
                    what = "stop"
                elif op == "HOLD":
                    what = self.gate.hold_web(key, seq, ACTS.index(a) if a in ACTS else -1, now)
                elif op == "REL":
                    what = self.gate.release_web(key, seq, now)
                elif op == "MOVE":
                    what = "locked"     # never REMOTE here: the Deck must not even send it (checked below)
                else:
                    what = "invalid"
                number = self.gate.number
            if self.mute:
                continue
            await ws.send_bytes(self.pack({"type": "ack", "session": tag, "serial": serial, "seq": seq,
                                           "id": number, "rx_us": rx, "result": what}))

    async def frames(self, ws):
        seq, level = 0, 0
        while True:
            await asyncio.sleep(0.1)
            if not self.frames_on or self.mute:
                continue
            capture = self.us() - 20_000
            if self.late is not None and self.late["state"] == "take":
                self.late.update(state="held", capture=capture)     # this picture goes out later, on purpose
                continue
            if self.late is not None and self.late["state"] == "send":
                capture, self.late["state"] = self.late["capture"], "sent"
            seq += 1
            level += 7
            if self.late is not None and self.late["state"] == "sent" and "seq" not in self.late:
                self.late["seq"] = seq
            with self.lock:
                g, s, now = self.gate, dict(self.sensors), self.ms()
                header = {"type": "frame", "session": self.tag, "epoch": self.epoch, "seq": seq,
                          "capture_us": capture, "send_us": self.us(), "ms": now, "arm": g.arm, "mode": g.mode,
                          "id": g.number, "active": ACTS[g.moving], "last": ACTS[g.last], "action_seq": 0,
                          "start": g.start, "end": g.ended, "duration": g.duration, "why": g.why,
                          "front": [s["front"], (now - 30) & MASK], "rear": [s["rear"], (now - 30) & MASK],
                          "sonar": [s["sonar"], (now - 40) & MASK], "imu_ok": int(s["imu_ok"]),
                          "hit": int(s["hit"]), "tilt": int(s["tilt"]), "hit_ms": 0, "tilt_ms": 0,
                          "battery": [80, 7900], "light": [1, 1, 1, 0], "env": [2200, 4000, 0], "rssi": -50,
                          "hub": 1, "imu_total": seq, "imu_drop": 0,
                          "imu": [[(now - 5) & MASK, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]]}
            self.sent_frames.append((seq, capture))
            await ws.send_bytes(self.pack(header, jpeg(level)))

    # ---- what the tests read

    def motion_since(self, t):
        return [m for m in self.motion if m[0] >= t]

    def ended_at(self, t):
        """When motion that was going at or after t ended (monotonic), or None."""
        return next((m[0] for m in self.motion if m[0] >= t and m[2] == "end"), None)


def wait_for(cond, timeout=3.0, step=0.01):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(step)
    return cond()


@unittest.skipUnless(HOST, "TINYROVER_HOST (the patched pinned host/ folder) is not set")
class Base(unittest.TestCase):
    MANUAL = True

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        cls.tmp = Path(tempfile.mkdtemp(prefix="trdrive-"))
        (cls.tmp / "state").mkdir()
        (cls.tmp / "models").mkdir()
        key = secrets.token_hex(16)
        (cls.tmp / "key").write_text(key)
        host = HOST if cls.MANUAL else DEFAULT_HOST
        argv = [PYTHON, "-B", str(Path(host) / "station.py"), "--data", str(cls.tmp / "captures"),
                "--models", str(cls.tmp / "models"), "--pair-key", str(cls.tmp / "key"), "--rover-bind", "127.0.0.1",
                "--no-remote-drive", "--ui-token-file", str(cls.tmp / "state" / "ui-token"),
                "--split", "bench", "--group", "bench"] + (["--manual-hold"] if cls.MANUAL else [])
        cls.station = subprocess.Popen(argv, cwd=str(cls.tmp), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        cls.s3 = FakeS3(key.encode())
        if not wait_for(lambda: (cls.tmp / "state" / "ui-token").is_file(), 30):
            cls.station.kill()
            raise RuntimeError("station did not start: " + cls.station.stdout.read(4000).decode(errors="replace"))
        cls.s3.start()
        if not wait_for(cls.s3.connected.is_set, 10):
            raise RuntimeError("the fake CoreS3 did not link")
        import tinyrover_drive_panel as P
        cls.P = P
        cls.console = P.Console(cls.tmp)
        wait_for(lambda: (cls.console.state().get("camera") == "live"), 10)

    @classmethod
    def tearDownClass(cls):
        cls.s3.quit.set()
        cls.s3.join(3)
        cls.station.terminate()
        try:
            cls.station.wait(10)
        except subprocess.TimeoutExpired:
            cls.station.kill()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.s3.sensors.update(front=900, rear=900, sonar=1000, imu_ok=True, hit=False, tilt=False)
        self.s3.frames_on = True
        self.s3.mute = False
        self.s3.gate.cool_ms = 200
        self.talk = False
        self.c = self.P.Controller(self.console, talk_busy=lambda: self.talk)
        self.inputs = self.P.Inputs(self.c)
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self.c.run, args=(self.stopped,), daemon=True)
        self.thread.start()
        wait_for(lambda: self.s3.moving() == "STOP" and self.s3.gate.mode == "WEB_BENCH" and not self.s3.gate.cool, 3)
        time.sleep(0.3)

    def tearDown(self):
        self.stopped.set()
        self.c.wake.set()
        self.thread.join(2)
        wait_for(lambda: self.s3.moving() == "STOP", 1)


class ManualDrive(Base):
    def drive(self, action, seconds):
        self.c.press(action)
        self.assertTrue(wait_for(lambda: self.s3.moving() == action, 1.0), (action, self.s3.motion[-3:], self.c.sent))
        time.sleep(seconds)
        self.assertEqual(self.s3.moving(), action, (self.c.last_stop, self.s3.motion[-3:], self.c.sent))

    def assert_stops(self, trigger, why=None, within=0.25):
        t = time.monotonic()
        trigger()
        self.assertTrue(wait_for(lambda: self.s3.moving() == "STOP", within + 0.5))
        ended = self.s3.ended_at(t - 0.01)
        self.assertIsNotNone(ended)
        self.assertLess(ended - t, within, self.s3.motion[-3:])
        time.sleep(0.8)
        self.assertEqual([m for m in self.s3.motion_since(ended + 0.001) if m[2] == "begin"], [],
                         "no auto resume")
        if why:
            self.assertTrue(self.c.last_stop and self.c.last_stop[0].startswith(why), self.c.last_stop)
        return ended - t

    def test_continuous_hold_then_release_stops_fast(self):
        t = time.monotonic()
        self.drive("F", 1.5)
        latency = self.assert_stops(lambda: self.c.stop("released"), "released", within=0.1)
        span = [m for m in self.s3.motion_since(t)]
        self.assertEqual([(m[1], m[2], m[3]) for m in span], [("F", "begin", "hold"), ("F", "end", "released")])
        self.assertGreater(span[1][0] - span[0][0], 1.45)       # one gesture, never lapsed
        print(f"release->STOP latency {latency * 1000:.1f} ms")

    def test_dpad_diagonals_and_no_auto_resume(self):
        for keys, action in (((103, 105), "FL"), ((103, 106), "FR"), ((108, 105), "BL"), ((108, 106), "BR")):
            # Both keys together: the diagonal.
            self.inputs.key(keys[0], 1)
            self.inputs.key(keys[1], 1)
            self.assertTrue(wait_for(lambda: self.s3.moving() == action, 1.5), (action, self.s3.motion[-4:]))
            time.sleep(0.4)
            self.assertEqual(self.s3.moving(), action)
            self.assert_stops(lambda: self.inputs.key(keys[1], 0), "released")   # the first key is still held
            time.sleep(0.5)
            self.assertEqual(self.s3.moving(), "STOP")                          # no auto resume
            self.inputs.key(keys[0], 0)
            time.sleep(0.3)
        # A second key added while driving is a new gesture inside the CoreS3's cool-down: the car stops, the page
        # says busy, nothing starts by itself (Codex 12-24 rule 5); a new press drives.
        self.inputs.key(103, 1)
        self.assertTrue(wait_for(lambda: self.s3.moving() == "F", 1.0))
        self.s3.gate.cool_ms = 900          # the new arm can take longer than 200 ms to show: keep the car cooling
        self.inputs.key(105, 1)
        self.assertTrue(wait_for(lambda: self.s3.moving() == "STOP", 0.5))
        self.assertTrue(wait_for(lambda: (self.c.last_stop or ("",))[0] == "busy", 1.0), self.c.last_stop)
        self.s3.gate.cool_ms = 200
        time.sleep(1.0)
        self.assertEqual(self.s3.moving(), "STOP")
        self.inputs.key(105, 0)
        self.inputs.key(105, 1)
        self.assertTrue(wait_for(lambda: self.s3.moving() == "FL", 1.0), self.c.last_stop)
        self.inputs.key(105, 0)
        self.inputs.key(103, 0)
        self.assertTrue(wait_for(lambda: self.s3.moving() == "STOP", 0.5))
        time.sleep(0.3)

    def test_touch_down_hold_up(self):
        x, y = self.P.PAD_X + self.P.CELL + 10, self.P.PAD_Y + 10      # the F cell
        self.inputs.touch_down(self.P.cell_at(x, y))
        self.assertTrue(wait_for(lambda: self.s3.moving() == "F", 1.0))
        time.sleep(0.5)
        self.assert_stops(self.inputs.touch_up, "released", within=0.1)

    def test_touch_slide_off_cell_stops(self):
        self.inputs.touch_down("R")
        self.assertTrue(wait_for(lambda: self.s3.moving() == "R", 1.0))
        self.assert_stops(lambda: self.inputs.touch_move("FR"), "released")

    def test_cancel_blur_talk_exit(self):
        for trigger, why in ((lambda: self.inputs.clear("cancel"), "cancel"), (lambda: self.inputs.clear("blur"), "blur"),
                             (lambda: setattr(self, "talk", True), "talk")):
            self.talk = False
            self.drive("L", 0.3)
            self.assert_stops(trigger, why)
            self.c.press("L")               # while Talk owns the Deck a press is refused
            time.sleep(0.4)
            if why == "talk":
                self.assertEqual(self.s3.moving(), "STOP")
            self.c.stop("released")
            time.sleep(0.3)
        self.talk = False
        self.drive("R", 0.3)
        t = time.monotonic()
        self.stopped.set()                  # page exit: the sender's last act is a STOP
        self.c.wake.set()
        self.thread.join(2)
        self.assertTrue(wait_for(lambda: self.s3.moving() == "STOP", 0.5))
        self.assertLess(self.s3.ended_at(t - 0.01) - t, 0.25)

    def test_stale_frame_stops(self):
        self.drive("F", 0.3)
        self.assert_stops(lambda: setattr(self.s3, "frames_on", False), None, within=0.4)
        self.s3.frames_on = True
        time.sleep(0.5)

    def test_front_close_mid_hold_stops(self):
        self.drive("F", 0.3)
        self.assert_stops(lambda: self.s3.sensors.update(front=200), "refused", within=0.35)

    def test_refusals_before_motion(self):
        for change, action, word in ((dict(rear=-1), "B", "rear_no_echo"), (dict(front=200), "FL", "front_close"),
                                     (dict(imu_ok=False), "L", "imu_stale"), (dict(tilt=True), "R", "tilt")):
            self.s3.sensors.update(front=900, rear=900, imu_ok=True, tilt=False)
            self.s3.sensors.update(change)
            time.sleep(0.3)
            t = time.monotonic()
            self.c.press(action)
            time.sleep(0.6)
            self.assertEqual([m for m in self.s3.motion_since(t) if m[2] == "begin"], [], word)
            self.assertEqual(self.c.last_stop[0], "refused:" + word)
        self.s3.sensors.update(front=900, rear=900, imu_ok=True, tilt=False)

    def test_stalled_sender_stops(self):
        self.drive("B", 0.3)
        real = self.console.post

        def slow(path):
            if "op=hold" in path:
                time.sleep(0.35)
            return real(path)
        self.c.console = type("Slow", (), {"post": staticmethod(slow), "state": self.console.state})()
        t = time.monotonic()
        self.assertTrue(wait_for(lambda: self.s3.moving() == "STOP", 1.0))
        self.assertLess(self.s3.ended_at(t - 0.01) - t, 0.45)
        time.sleep(0.8)
        self.c.console = self.console
        time.sleep(0.5)
        self.assertEqual([m for m in self.s3.motion_since(t) if m[2] == "begin"], [], "no resume after a stall")

    def test_dropped_link_stops(self):
        self.drive("R", 0.3)
        self.assert_stops(self.s3.drop.set, None, within=0.35)
        self.assertTrue(wait_for(self.s3.connected.is_set, 5))
        wait_for(lambda: self.console.state().get("camera") == "live", 5)
        time.sleep(0.5)
        self.assertEqual(self.s3.moving(), "STOP")

    def test_no_rel_for_a_gesture_never_held_and_no_delayed_start_in_the_cool_down(self):
        """Codex 12-24 rules 4 and 5: a gesture that never got a HOLD gets no REL (nor STOP) at the car; a begin
        inside the CoreS3's cool-down after a release is refused ("cooling"), not queued."""
        wait_for(lambda: self.console.state().get("frame", {}).get("mode") == "WEB_BENCH", 2)
        time.sleep(0.3)
        frame = self.console.state()["frame"]
        where = f"session={frame['session']}&arm={frame['arm']}"
        before = len(self.s3.commands)
        token = str(uuid.uuid4())
        self.assertEqual(self.console.post(f"/bench?op=begin&token={token}&{where}&a=F&t={time.monotonic_ns()}")[0],
                         200)
        self.assertEqual(self.console.post(f"/bench?op=release&token={token}&why=released")[0], 200)
        time.sleep(0.3)
        self.assertEqual([op for op, *_ in self.s3.commands[before:] if op in ("HOLD", "REL", "STOP")], [])
        self.drive("F", 0.3)
        self.c.stop("released")
        self.assertTrue(wait_for(lambda: self.s3.moving() == "STOP", 0.3))
        self.assertTrue(wait_for(lambda: str(self.console.state()["frame"]["arm"]) != str(frame["arm"]), 0.3))
        frame = self.console.state()["frame"]
        token = str(uuid.uuid4())
        status = self.console.post(f"/bench?op=begin&token={token}&session={frame['session']}&arm={frame['arm']}"
                                   f"&a=F&t={time.monotonic_ns()}")
        self.assertEqual(status, (409, "cooling"))
        time.sleep(0.4)
        self.assertEqual(self.s3.moving(), "STOP")

    def test_busy_ack_ends_the_gesture_and_never_starts_late(self):
        """Coordinator 12-24 item 1: a HOLD the CoreS3 answers busy (its cool-down) ends that gesture at once; the
        page shows busy; the still-held press never starts the car once the cool-down ends; a new press drives."""
        self.drive("F", 0.3)
        self.s3.gate.cool_ms = 900                  # longer than the station's own 220 ms: the CoreS3 says busy
        self.c.stop("released")
        self.assertTrue(wait_for(lambda: self.s3.moving() == "STOP", 0.3))
        time.sleep(0.3)
        t = time.monotonic()
        self.c.press("F")
        self.assertTrue(wait_for(lambda: (self.c.last_stop or ("",))[0] == "busy", 1.0), self.c.last_stop)
        self.assertIsNone(self.c.want)
        time.sleep(1.0)                             # well past the CoreS3's cool-down
        self.assertEqual([m for m in self.s3.motion_since(t) if m[2] == "begin"], [], "no delayed start")
        self.s3.gate.cool_ms = 200
        self.drive("F", 0.3)                        # a new press
        self.c.stop("released")
        self.assertTrue(wait_for(lambda: self.s3.moving() == "STOP", 0.3))

    def test_no_rel_on_a_new_session(self):
        """Coordinator 12-24 item 2: the gesture held on one CoreS3 session gets no REL on the next one (STOP may
        go out); the car never moves again by itself."""
        self.drive("R", 0.3)
        gesture = int(self.c.gesture["seq"]) if self.c.gesture and "seq" in self.c.gesture else None
        before = len(self.s3.commands)
        old_tag = self.s3.tag
        self.s3.drop.set()
        self.assertTrue(wait_for(lambda: not self.s3.connected.is_set(), 2))
        before = len(self.s3.commands)          # what still reached the old session is not counted
        self.assertTrue(wait_for(lambda: self.s3.connected.is_set() and self.s3.tag != old_tag, 5))
        time.sleep(1.0)
        after = self.s3.commands[before:]
        self.assertEqual([c for c in after if c[0] == "REL"], [], after[:8])
        self.assertEqual([c for c in after if c[0] == "HOLD"], [])
        self.assertEqual(self.s3.moving(), "STOP")
        del gesture

    def test_silent_uplink_stops_within_the_bound_and_needs_a_new_press(self):
        """Coordinator 12-24 item 3: the link stays up but nothing comes back (no frame, no ack): the station's
        telemetry goes stale (300 ms) and the gesture ends: STOP at the car, no further HOLD, no replay after."""
        self.drive("F", 0.4)
        t = time.monotonic()
        self.s3.mute = True
        self.assertTrue(wait_for(lambda: self.s3.moving() == "STOP", 1.0), self.s3.motion[-3:])
        ended = self.s3.ended_at(t - 0.01)
        self.assertLess(ended - t, 0.45, self.s3.motion[-3:])
        holds = len([c for c in self.s3.commands if c[0] == "HOLD"])
        time.sleep(0.5)
        self.assertLessEqual(len([c for c in self.s3.commands if c[0] == "HOLD"]) - holds, 1)
        self.s3.mute = False                        # the uplink recovers; the press is still "held" on the page
        time.sleep(1.0)
        self.assertEqual([m for m in self.s3.motion_since(ended + 0.001) if m[2] == "begin"], [], "no replay")
        self.assertIsNone(self.c.want)
        self.drive("F", 0.3)                        # a fresh press drives
        self.c.stop("released")
        self.assertTrue(wait_for(lambda: self.s3.moving() == "STOP", 0.3))

    def test_replay_and_late_holds_are_refused(self):
        self.drive("F", 0.2)
        gesture = dict(self.c.gesture)
        self.assert_stops(lambda: self.c.stop("released"), "released")
        frame = self.console.state()["frame"]
        t = time.monotonic()
        replay = f"/bench?op=hold&token={gesture['token']}&session={frame['session']}&arm={frame['arm']}" \
                 f"&t={time.monotonic_ns()}"
        self.assertEqual(self.console.post(replay)[0], 409)
        again = f"/bench?op=begin&token={gesture['token']}&session={frame['session']}&arm={frame['arm']}&a=F" \
                f"&t={time.monotonic_ns()}"
        self.assertEqual(self.console.post(again), (409, "busy"))     # a token is one gesture only
        token = str(uuid.uuid4())
        late = f"/bench?op=begin&token={token}&session={frame['session']}&arm={frame['arm']}&a=F" \
               f"&t={time.monotonic_ns() - 200_000_000}"
        self.assertEqual(self.console.post(late), (409, "late"))
        time.sleep(0.4)
        self.assertEqual([m for m in self.s3.motion_since(t) if m[2] == "begin"], [])

    def test_model_and_pulse_inputs_stay_refused(self):
        frame = self.console.state()["frame"]
        for a in ("AUTO", "F", "FL"):
            self.assertEqual(self.console.post(f"/input?a={a}&seq={frame.get('seq', 0)}")[0], 403, a)
        self.assertNotIn("MOVE", {c[0] for c in self.s3.commands})


class DefaultBuild(Base):
    MANUAL = False

    def test_default_build_refuses_every_hold(self):
        frame = self.console.state()["frame"]
        token = str(uuid.uuid4())
        for op in ("begin", "hold", "release"):
            path = f"/bench?op={op}&token={token}&session={frame['session']}&arm={frame['arm']}&a=F" \
                   f"&t={time.monotonic_ns()}"
            self.assertEqual(self.console.post(path)[0], 403, op)
        t = time.monotonic()
        self.c.press("F")
        time.sleep(0.8)
        self.assertEqual([m for m in self.s3.motion_since(t) if m[2] == "begin"], [])
        self.assertNotIn("HOLD", {c[0] for c in self.s3.commands})
        self.assertNotIn("MOVE", {c[0] for c in self.s3.commands})


class Capture(Base):
    def test_capture_labels_applied_actions_by_capture_time(self):
        import tinyrover_drive_capture as D
        self.s3.late = {"state": "take"}           # the next picture is taken now, before the press...
        wait_for(lambda: self.s3.late["state"] == "held", 1, 0.001)
        self.c.press("F")
        self.assertTrue(wait_for(lambda: self.s3.moving() == "F", 1.0, 0.001))
        self.s3.late["state"] = "send"             # ...and delivered during the hold, still fresh for the station
        time.sleep(1.2)
        self.c.stop("released")
        time.sleep(1.3)                             # STOP pictures after the end
        self.c.press("FR")
        self.assertTrue(wait_for(lambda: self.s3.moving() == "FR", 1.0))
        time.sleep(0.4)
        self.s3.sensors.update(front=200)          # refused mid-hold: this gesture is excluded
        wait_for(lambda: self.s3.moving() == "STOP", 1.0)
        time.sleep(0.6)
        self.s3.sensors.update(front=900)
        self.s3.drop.set()                          # the station closes the round (DISCONNECTED)
        wait_for(lambda: any((self.tmp / "captures").glob("*/DISCONNECTED")), 5)
        name = next(p.parent.name for p in (self.tmp / "captures").glob("*/DISCONNECTED"))
        record = D.make(self.tmp, name)
        labels = json.loads((self.tmp / "state" / "drive" / name / "labels.json").read_text())
        ends = [e for e in map(json.loads, (self.tmp / "captures" / name / "events.jsonl").read_text().splitlines())
                if e.get("type") in ("drive_refused", "drive_end")]
        self.assertGreater(record["labels"], 3, (record, ends))
        self.assertEqual(set(labels.values()), {"F", "STOP"}, record)     # FR was refused: none of it
        self.assertNotIn(str(self.s3.late["seq"]), labels, "a picture taken before the press is not the hold's")
        self.assertGreater(record["dropped"].get("before_start", 0), 0, record)
        self.assertEqual(record["dropped"].get("refused", 0), 1, record)
        events = [json.loads(r) for r in (self.tmp / "captures" / name / "events.jsonl").read_text().splitlines()]
        start = next(e for e in events if e.get("type") == "ack" and e.get("result") == "accepted")["rx_us"] // 1000
        for seq, action in labels.items():
            frame = next(e for e in events if e.get("type") == "frame" and e["seq"] == int(seq))
            self.assertGreater(D.after(D.capture_ms(frame), start & MASK), 0, seq)
        self.assertEqual(len(D.rounds(self.tmp)), 1)


@unittest.skipUnless(HOST, "TINYROVER_HOST (the patched pinned host/ folder) is not set")
class ModelGuard(unittest.TestCase):
    """A model's output never reaches the CoreS3 command path, in the default and in the manual-drive build."""

    def test_model_output_never_reaches_the_command_path(self):
        import argparse
        from unittest import mock
        sys.path.insert(0, HOST)
        import station
        tmp = Path(tempfile.mkdtemp(prefix="trguard-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        for manual in (False, True):
            args = argparse.Namespace(manual_hold=manual, no_remote_drive=True, allow_drive=False, models=tmp,
                                      shadow=None, teacher=None, capture_context=None, ui_token_file=None, data=tmp,
                                      split="bench", group="bench")
            s = station.Station(args, b"0" * 32)

            class WS:
                closed, sent = False, []

                async def send_bytes(self, b):
                    self.sent.append(b)
            s.ws, s.session = WS(), 1
            for what in ("MOVE", "HOLD", "REL"):
                with self.assertRaises(PermissionError, msg=(manual, what)):
                    asyncio.run(s.send(what, {"seq": 1, "arm": 1}, "F", src="model"))
            asyncio.run(s.send("STOP", src="model"))            # a model may only ever stop the car
            frame = {"seq": 1, "arm": 1, "mode": "REMOTE", "fresh": "fresh", "ingress_ns": station.clock(),
                     "age_upper_ns": 0}
            s.model, s.auto, s.last, s.last_sent = {"fake": 1}, 1, dict(frame), 0
            with mock.patch.object(station, "features", return_value=[0.0]), \
                    mock.patch.object(station, "infer", return_value=("F", 0.99)), \
                    mock.patch.object(station, "allowed", return_value=True), \
                    mock.patch.object(s, "usable", return_value=True):
                with self.assertRaises(PermissionError):
                    asyncio.run(s.predict(frame, b"", s.run))
            bodies = [b[32:].split() for b in WS.sent]
            self.assertEqual([b[2] for b in bodies], [b"STOP"], manual)
            WS.sent.clear()


if __name__ == "__main__":
    unittest.main()
