"""A loopback fake CoreS3 for the Drive / Observe / Learn end-to-end tests. Test-only; never packaged, never on a Deck.

It speaks the deployed firmware's protocol (TinyRover-Learn codex/cores3-link-recovery 25ab6d7, read only):

* Link.h: the car is the WebSocket CLIENT of ws://<station>:8765/rover. Every binary message is
  HMAC-SHA256(key, body) || body. Car -> station bodies are one JSON line (hello / ack / state / frame), a frame's
  line followed by its JPEG. Station -> car bodies are "<tag> <serial> <op> <seq> <key> <action> <ms> <ttl>";
  serial must grow, tag must be the session; ops HB, STOP, MOVE, HOLD, REL. Each command is answered by an ack.
* Gate.h, ported one to one (class Gate): holdWeb (WEB_BENCH, no range checks), the 200 ms web hold timeout,
  releaseWeb (gesture must not be older), the 200 ms cool-down, beat() LOCK -> WEB_BENCH, stop() ++arm,
  beginHold() action_seq (frame) = 0, fireRemote's checks, block().
* The sender fills "active", "arm", "id" ... from the gate WHEN THE FRAME IS SENT, not when it was captured
  (Link.h:390-419); capture_us is the camera's 64-bit microsecond clock; ms / start / end / sensor "at" are the
  32-bit millisecond clock msNow() = uint32(us / 1000), which wraps (clock_base_us puts the wrap inside a test).

Everything received is recorded with a monotonic timestamp (FakeS3.commands); motor output changes are recorded too
(FakeS3.motor), as is the true gate state at every capture (FakeS3.captured) for the label oracle.

Faults (FakeS3.fault): camera_stall (state packets only), link_stall (nothing sent at all), stale_ms (capture_us
lags), front_close, rear_no_echo, imu_stale, send_delay_ms (slow uplink), rx_delay_ms (slow downlink: commands are
applied late, in order), drop() (close the socket; reconnect=True opens a new session).

The JPEGs are synthetic grey bars made at run time; none is written to disk by this module.
"""
import asyncio
import hashlib
import hmac
import io
import json
import random
import threading
import time

ACTS = ("STOP", "F", "B", "L", "R", "FL", "FR", "BL", "BR")
BITS = (0, 1, 2, 4, 8, 5, 9, 6, 10)
LOCK, LOCAL, REMOTE, WEB_BENCH, BODY_CALIBRATION = range(5)
NAMES = ("LOCK", "LOCAL", "REMOTE", "WEB_BENCH", "BODY_CAL")
U32 = 0xFFFFFFFF


def u32(x):
    return x & U32


def action_of(p):
    return ACTS.index(p) if p in ACTS else -1


class Distance:
    def __init__(self, mm=-1, at=0):
        self.mm, self.at = mm, at

    def fresh(self, now, limit=220):
        return self.mm > 0 and u32(now - self.at) < limit


class Data:
    def __init__(self):
        self.front, self.rear, self.sonar = Distance(), Distance(), Distance()
        self.imuAt = 0
        self.ok = False
        self.hit = self.tilt = False


class Gate:
    """Gate.h at 25ab6d7, line by line (uint32 arithmetic)."""
    webHoldTimeout = 200

    def __init__(self):
        self.mode = LOCK
        self.arm = self.holdAt = self.webGesture = self.hb = self.serial = 0
        self.start = self.duration = self.ended = self.number = self.frame = 0
        self.linked = self.cool = False
        self.moving = self.last = 0
        self.why = "boot"
        self.recent = [(0, 0, 0)] * 6

    def snapshot(self):
        return dict(arm=self.arm, mode=NAMES[self.mode], id=self.number, active=ACTS[self.moving],
                    last=ACTS[self.last], action_seq=self.frame, start=self.start, end=self.ended,
                    duration=self.duration, why=self.why, moving=self.moving)

    def release(self, now, reason):
        if self.moving:
            if self.mode in (LOCAL, WEB_BENCH):
                self.duration = u32(now - self.start)
            self.ended = now
            self.cool = True
            self.moving = 0
        self.why = reason

    def stop(self, now, reason):
        self.release(now, reason)
        self.mode = LOCK
        self.arm = u32(self.arm + 1)

    def link_fault(self, now, reason):
        if self.mode != LOCAL:
            self.stop(now, reason)

    def reset(self, now):
        self.link_fault(now, "disconnect")
        self.linked = False
        self.serial = 0
        self.recent = [(0, 0, 0)] * 6

    def web_mode(self):
        return self.mode in (REMOTE, WEB_BENCH, BODY_CALIBRATION)

    def beat(self, now):
        if self.linked and u32(now - self.hb) >= 300 and self.web_mode():
            self.stop(now, "link_timeout")
        self.linked = True
        self.hb = now
        if self.mode == LOCK:
            self.mode = WEB_BENCH
            self.webGesture = 0
            self.why = "ready"

    def block(self, a, now, d):
        if not d.ok or u32(now - d.imuAt) >= 120:
            return "imu_stale"
        if d.hit:
            return "impact"
        if d.tilt:
            return "tilt"
        if BITS[a] & 1:
            if not d.front.fresh(now):
                return "front_unknown"
            if d.front.mm < 350 or (d.sonar.fresh(now, 350) and d.sonar.mm < 350):
                return "front_close"
        if BITS[a] & 2:
            if not d.rear.fresh(now):
                return "rear_unknown"
            if d.rear.mm < 300:
                return "rear_close"
        return None

    def tick(self, now, d):
        if self.linked and u32(now - self.hb) >= 300:
            self.linked = False
            if self.web_mode():
                self.stop(now, "link_timeout")
        if self.mode == WEB_BENCH and self.moving and u32(now - self.holdAt) >= self.webHoldTimeout:
            self.release(now, "hold_timeout")
        if self.mode == REMOTE:
            r = self.block(self.moving, now, d)
            if r:
                self.stop(now, r)
            elif self.moving and u32(now - self.start) >= self.duration:
                self.release(now, "complete")
        if self.cool and u32(now - self.ended) >= 200:
            self.cool = False

    def hold_web(self, key, gesture, action, now, d):
        self.tick(now, d)
        if self.mode != WEB_BENCH or key != self.arm:
            return "locked"
        if action < 1 or action > 8 or not gesture:
            return "invalid"
        if self.moving:
            if gesture != self.webGesture or action != self.moving:
                return "busy"
            self.holdAt = now
            return "holding"
        if gesture <= self.webGesture:
            return "stale"
        if self.cool:
            return "busy"
        self.webGesture = gesture
        self.holdAt = now
        self.begin_hold(action, now)
        return "accepted"

    def release_web(self, key, gesture, now):
        if self.mode != WEB_BENCH or key != self.arm:
            return "locked"
        if not gesture or gesture < self.webGesture:
            return "stale"
        self.webGesture = gesture
        if self.moving:
            self.release(now, "released")
        return "released"

    def begin_hold(self, action, now):
        self.start = now
        self.duration = 0
        self.frame = 0
        self.moving = self.last = action
        self.number += 1
        self.why = "hold"

    def observe(self, seq, at, key):
        self.recent[seq % 6] = (seq, at, key)

    def fire_remote(self, key, seq, a, ms, ttl, now, d):
        self.tick(now, d)
        if a == 0:
            self.stop(now, "stop")
            return "stop"
        if a < 1 or a > 8 or ms < 50 or ms > 180 or ttl < 1 or ttl > 300:
            return "invalid"
        if self.mode != REMOTE or key != self.arm:
            return "locked"
        if self.moving or self.cool:
            return "busy"
        fseq, fat, farm = self.recent[seq % 6]
        if not seq or seq != fseq or farm != self.arm or u32(now - fat) >= ttl:
            return "stale"
        r = self.block(a, now, d)
        if r:
            self.stop(now, r)
            return r
        self.recent = [(0, 0, 0)] * 6
        self.start, self.duration, self.frame = now, ms, seq
        self.moving = self.last = a
        self.number += 1
        self.why = "pulse"
        return "accepted"


_JPEGS = {}


def jpeg(level):
    """A 320x240 grey (mode L) JPEG ending FF D9, as the camera task makes (quality 65). Cached in memory only."""
    level = level % 8
    if level not in _JPEGS:
        from PIL import Image, ImageDraw
        im = Image.new("L", (320, 240), 40 + 20 * level)
        draw = ImageDraw.Draw(im)
        for x in range(0, 320, 40):
            draw.rectangle((x, 0, x + 19, 239), fill=(x + 30 * level) % 256)
        out = io.BytesIO()
        im.save(out, "JPEG", quality=65)
        _JPEGS[level] = out.getvalue()
    return _JPEGS[level]


class Fault:
    def __init__(self):
        self.camera_stall = False
        self.link_stall = False
        self.stale_ms = 0
        self.front_close = False
        self.rear_no_echo = False
        self.imu_stale = False
        self.send_delay_ms = 0
        self.rx_delay_ms = 0


class FakeS3:
    """Run with start() (its own thread and event loop); stop() closes it. All times: time.monotonic_ns()."""

    def __init__(self, key, url="ws://127.0.0.1:8765/rover", *, clock_base_us=10_000_000, device="Rover-FAKE",
                 frame_ms=100, front_mm=900, rear_mm=800, sonar_mm=1200, reconnect=True):
        self.key = key if isinstance(key, bytes) else key.encode()
        self.url, self.device, self.frame_ms = url, device, frame_ms
        self.base_us, self.t0 = clock_base_us, time.monotonic_ns()
        self.mm = dict(front=front_mm, rear=rear_mm, sonar=sonar_mm)
        self.reconnect = reconnect
        self.fault = Fault()
        self.gate, self.data = Gate(), Data()
        self.lock = threading.RLock()
        self.epoch = "%016X" % random.getrandbits(64)
        self.session = 0
        self.sessions = []
        self.commands = []     # dicts: t_ns, session, serial, op, seq, key, action, ms, ttl, result, applied_ns
        self.motor = []        # (t_ns, ms, action) at each output change
        self.captured = {}     # (session, seq) -> dict(capture_us, gate snapshot at capture)
        self.sent = []         # (t_ns, type, seq) for every packet sent
        self.mismatched = []   # (seq, active at capture, active in the header): the late frames
        self.rejected = 0      # packets with a bad MAC or format
        self.connected = threading.Event()
        self._loop = self._thread = self._ws = None
        self._closing = False
        self._drop = None
        self._serial = 0

    # ---------------------------------------------------------------- clocks (esp_timer_get_time / msNow)
    def us(self):
        return self.base_us + (time.monotonic_ns() - self.t0) // 1000

    def ms_now(self):
        return u32(self.us() // 1000)

    # ---------------------------------------------------------------- sensors (Sensors.h stands in: fresh each tick)
    def sense(self, now):
        f = self.fault
        d = self.data
        d.front = Distance(200 if f.front_close else self.mm["front"], now)
        d.rear = Distance(-1, u32(now - 1000)) if f.rear_no_echo else Distance(self.mm["rear"], now)
        d.sonar = Distance(self.mm["sonar"], now)
        if not f.imu_stale:
            d.ok, d.imuAt = True, now

    def outputs(self):
        a = self.gate.moving
        if not self.motor or self.motor[-1][2] != ACTS[a]:
            self.motor.append((time.monotonic_ns(), self.ms_now(), ACTS[a]))

    # ---------------------------------------------------------------- query helpers for tests
    def ops(self, *names):
        with self.lock:
            return [c for c in self.commands if not names or c["op"] in names]

    def motion_commands(self):
        """Everything but the station's own heartbeat."""
        return [c for c in self.ops() if c["op"] != "HB"]

    def moving(self):
        with self.lock:
            return ACTS[self.gate.moving]

    def snapshot(self):
        with self.lock:
            return self.gate.snapshot()

    # ---------------------------------------------------------------- lifecycle
    def start(self, timeout=8):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        if not self.connected.wait(timeout):
            raise TimeoutError("fake S3 did not connect")
        return self

    def stop(self):
        self._closing = True
        if self._loop and not self._loop.is_closed():     # a dropped link without reconnect has ended it
            self._loop.call_soon_threadsafe(lambda: None)
        if self._thread:
            self._thread.join(5)

    def drop(self):
        """Close the socket now (Wi-Fi gone). With reconnect, a new session is opened about 0.5 s later."""
        if self._loop and self._drop:
            self._loop.call_soon_threadsafe(self._drop.set)

    def _run(self):
        self._loop = asyncio.new_event_loop()
        try:
            self._loop.run_until_complete(self._main())
        finally:
            self._loop.close()

    async def _main(self):
        import aiohttp
        safety = asyncio.ensure_future(self._safety())
        try:
            while not self._closing:
                try:
                    async with aiohttp.ClientSession() as http:
                        async with http.ws_connect(self.url, autoping=True, max_msg_size=0) as ws:
                            await self._session(ws)
                except (OSError, aiohttp.ClientError, asyncio.TimeoutError):
                    pass
                with self.lock:
                    self.gate.reset(self.ms_now())
                    self.outputs()
                self.connected.clear()
                if not self.reconnect or self._closing:
                    break
                await asyncio.sleep(0.5)
        finally:
            safety.cancel()

    async def _safety(self):
        """Common.h safety(): tick every 3 ticks (~3 ms); here every 5 ms."""
        while True:
            with self.lock:
                now = self.ms_now()
                self.sense(now)
                self.gate.tick(now, self.data)
                self.outputs()
            await asyncio.sleep(0.005)

    def _sign(self, body):
        return hmac.digest(self.key, body, "sha256") + body

    async def _send(self, ws, obj, pic=b"", delay=True):
        """Queue one packet for the uplink. send_delay_ms is latency, not bandwidth: packets keep their order and
        the command path never waits for it (Link.h: acks go through the receipts queue to the sender task)."""
        if self.fault.link_stall:
            return
        body = json.dumps(obj, separators=(",", ":")).encode() + b"\n" + pic
        due = time.monotonic() + (self.fault.send_delay_ms / 1000 if delay else 0)
        self._outq.put_nowait((due, self._sign(body), obj["type"], obj.get("seq")))

    async def _uplink(self, ws):
        while True:
            due, data, kind, seq = await self._outq.get()
            wait = due - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            await ws.send_bytes(data)
            self.sent.append((time.monotonic_ns(), kind, seq))

    async def _session(self, ws):
        self._ws = ws
        self._drop = asyncio.Event()
        self._outq = asyncio.Queue()
        self.session = random.getrandbits(31) | 1
        self.sessions.append(self.session)
        with self.lock:
            self.gate.serial = 0
        await self._send(ws, dict(type="hello", v=1, epoch=self.epoch, session=self.session, device=self.device,
                                  camera=1, reset_reason=1))
        self.connected.set()
        up = asyncio.ensure_future(self._uplink(ws))
        rx = asyncio.ensure_future(self._receive(ws))
        cam = asyncio.ensure_future(self._camera(ws))
        drop = asyncio.ensure_future(self._drop.wait())
        try:
            while not self._closing:
                done, _ = await asyncio.wait({up, rx, cam, drop}, timeout=0.05)
                if done:
                    break
        finally:
            for t in (up, rx, cam, drop):
                t.cancel()
            await ws.close()

    async def _receive(self, ws):
        import aiohttp
        queue = asyncio.Queue()

        async def apply():
            while True:
                due, data, recv_ns, recv_us = await queue.get()
                wait = due - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                await self._command(ws, data, recv_ns, recv_us)
        worker = asyncio.ensure_future(apply())
        try:
            async for msg in ws:
                if msg.type != aiohttp.WSMsgType.BINARY:
                    break
                queue.put_nowait((time.monotonic() + self.fault.rx_delay_ms / 1000, msg.data,
                                  time.monotonic_ns(), self.us()))
        finally:
            worker.cancel()

    async def _command(self, ws, p, recv_ns, recv_us):
        if not 36 <= len(p) <= 148 or not hmac.compare_digest(p[:32], hmac.digest(self.key, p[32:], "sha256")):
            self.rejected += 1
            return
        parts = p[32:].decode("ascii", "replace").split()
        if len(parts) != 8 or not all(parts[i].isdigit() for i in (0, 1, 3, 4, 6, 7)):
            self.rejected += 1
            return
        tag, serial, op, seq, key, a, ms, ttl = (int(parts[0]), int(parts[1]), parts[2], int(parts[3]),
                                                 int(parts[4]), parts[5], int(parts[6]), int(parts[7]))
        with self.lock:
            t = self.ms_now()
            if not tag or tag != self.session or serial <= self.gate.serial:
                self.rejected += 1
                return
            self.gate.serial = serial
            g, d = self.gate, self.data
            if op == "HB":
                g.beat(t)
                what = "hb"
            elif op == "STOP":
                g.stop(t, "stop")
                what = "stop"
            elif op == "MOVE":
                what = g.fire_remote(key, seq, action_of(a), ms, ttl, t, d)
            elif op == "HOLD":
                what = g.hold_web(key, seq, action_of(a), t, d)
            elif op == "REL":
                what = g.release_web(key, seq, t)
            else:
                what = "invalid"
            self.outputs()
            self.commands.append(dict(t_ns=recv_ns, applied_ns=time.monotonic_ns(), ms=t, session=tag,
                                      serial=serial, op=op, seq=seq, key=key, action=a, dur=ms, ttl=ttl,
                                      result=what, moving=ACTS[g.moving]))
            ack = dict(type="ack", session=tag, serial=serial, seq=seq, id=g.number, rx_us=recv_us, result=what)
        await self._send(ws, ack)

    async def _camera(self, ws):
        """encode() + sender(): a frame about every frame_ms; a state packet when no frame for 210 ms."""
        seq, last_tx, level = 0, 0, 0
        while True:
            await asyncio.sleep(0.002)
            with self.lock:
                linked = self.gate.linked
            if not linked:
                continue
            now_ns = time.monotonic_ns()
            has = not self.fault.camera_stall and (now_ns - last_tx) / 1e6 >= self.frame_ms
            if not has and (now_ns - last_tx) / 1e6 < 210:
                continue
            capture = self.us() - self.fault.stale_ms * 1000 - (8_000 if has else 0)
            if has:
                seq += 1
                level += 1
                with self.lock:
                    # The truth at capture time, for the label oracle (the header gets the gate at send time).
                    self.captured[(self.session, seq)] = dict(capture_us=capture, **self.gate.snapshot())
            if self.fault.send_delay_ms:
                await asyncio.sleep(self.fault.send_delay_ms / 1000)
            with self.lock:
                g, d = self.gate.snapshot(), self.data
                ms = self.ms_now()
                m = dict(type="frame" if has else "state", session=self.session, epoch=self.epoch,
                         seq=seq if has else 0, capture_us=capture if has else 0, send_us=self.us(), ms=ms,
                         arm=g["arm"], mode=g["mode"], id=g["id"], active=g["active"], last=g["last"],
                         action_seq=g["action_seq"], start=g["start"], end=g["end"], duration=g["duration"],
                         why=g["why"], front=[d.front.mm, d.front.at], rear=[d.rear.mm, d.rear.at],
                         sonar=[d.sonar.mm, d.sonar.at], imu_ok=int(d.ok and u32(ms - d.imuAt) < 120),
                         hit=0, tilt=0, hit_ms=0, tilt_ms=0, battery=[90, 4100], light=[10, 10, 0, ms],
                         env=[2300, 4000, ms], rssi=-50, hub=1, imu_total=seq, imu_drop=0,
                         imu=[[ms, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]])
                if has:
                    self.gate.observe(seq, u32(capture // 1000), g["arm"])
                    truth = self.captured[(self.session, seq)]["active"]
                    if truth != g["active"]:
                        self.mismatched.append((seq, truth, g["active"]))   # captured X, sent saying Y
            last_tx = time.monotonic_ns()
            await self._send(ws, m, jpeg(level) if has else b"", delay=False)   # already waited once


def key_digest(key):
    """For receipts: a short fingerprint, never the key."""
    return hashlib.sha256(key).hexdigest()[:8]
