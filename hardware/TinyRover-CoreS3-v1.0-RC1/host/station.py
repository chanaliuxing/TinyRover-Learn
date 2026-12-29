"""TinyRover Linux/Mac base station. WebSocket data plane + loopback dashboard."""

import argparse, asyncio, contextlib, io, json, hmac, time, os, re, secrets, socket, shutil
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from aiohttp import web, WSMsgType
from PIL import Image
from capture_context import read_capture_context
from policy import (
    ACTIONS,
    active,
    allowed,
    camera_rotation,
    canon,
    features,
    infer,
    remote,
    digest,
    checked,
)
from review import serve_review

clock = time.monotonic_ns
HERE = Path(__file__).resolve().parent
FRAME_MAX_AGE_NS = 280_000_000
PREVIEW_TIMEOUT_NS = 1_000_000_000


@dataclass
class BenchHold:
    token: str
    arm: int
    action: str
    gesture: int
    seen: int


def pair(path):
    if not path.exists():
        with os.fdopen(
            os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
        ) as f:
            f.write(secrets.token_hex(16))
    key = path.read_text().strip()
    if len(key) != 32 or any(c not in "0123456789abcdef" for c in key):
        raise ValueError("invalid pairing key")
    return key.encode()


def sign(k, b):
    return hmac.digest(k, b, "sha256") + b


def unpack(k, b):
    if len(b) < 35 or not hmac.compare_digest(b[:32], hmac.digest(k, b[32:], "sha256")):
        raise ValueError("bad signature")
    raw, sep, pic = b[32:].partition(b"\n")
    if not sep or len(raw) > 7600:
        raise ValueError("invalid header")
    return json.loads(raw), pic


def validate_image(b):
    if not 4 < len(b) < 65000 or not b.endswith(b"\xff\xd9"):
        raise ValueError("invalid JPEG")
    with Image.open(io.BytesIO(b)) as im:
        if im.size != (320, 240) or im.format != "JPEG" or im.mode not in ("L", "RGB"):
            raise ValueError("expected 320x240 grayscale or RGB JPEG")
        im.load()
        return im.mode


KEEP_FREE = 256 * 1024**2               # bytes left on the disk below which nothing more is recorded


class Run:
    def __init__(self, data, hello, split, group, *, capture_context=None):
        self.start = clock()
        self.split, self.group = split, group
        self.d = data / (
            str(time.time_ns()) + "-" + hello["epoch"] + "-" + str(hello["session"])
        )
        self.d.mkdir(parents=True)
        self.pending_restore = []
        self.fp = (self.d / "events.jsonl").open("xb", buffering=0)
        (self.d / "run.json").write_bytes(
            canon(
                dict(
                    schema=1,
                    device=hello,
                    split=split,
                    group=group,
                    created=time.time_ns(),
                )
            )
        )
        if capture_context is not None:
            (self.d / "context.json").write_bytes(canon(capture_context) + b"\n")

    def write_restore(self, at, following=b""):
        # Receipts share the next telemetry write. Never add a disk operation to a STOP or hold.
        data = canon(dict(type="drive_restore", seqs=self.pending_restore, logged_ns=at)) + b"\n" + following
        if self.fp.write(data) != len(data):
            raise OSError("short restore log write")
        self.pending_restore.clear()

    def log(self, e):
        at = clock()
        data = canon(dict(e, logged_ns=at)) + b"\n"
        if self.pending_restore and e.get("type") in ("frame", "state", "pad_status", "capture_end"):
            self.write_restore(at, data)
        else:
            self.fp.write(data)

    def close(self, complete):
        try:
            if self.pending_restore:     # disconnect or turnover before more telemetry
                self.write_restore(clock())
            self.fp.flush()
            os.fsync(self.fp.fileno())
        finally:
            self.fp.close()
        if complete:
            (self.d / "DONE").touch()
        if getattr(self, "experience", False):
            # Stream closed after fsync. This is not approval as training or exam data.
            (self.d / "EXPERIENCE_CLOSED").touch()


class Station:
    def __init__(self, args, key):
        self.args = args
        context = getattr(args, "capture_context", None)
        self.capture_context = read_capture_context(context) if context is not None else None
        self.key = key
        self.ws = None
        self.run = None
        self.ui = secrets.token_hex(16)
        self.last = {}
        self.last_rx = 0
        self.pic = b""
        self.status = "等待小车连接"
        self.auto = None
        self.pred = {}
        self.last_sent = 0
        self.model, self.rev = active(args.models)
        if args.shadow:
            if args.allow_drive:
                raise ValueError("shadow-only candidate cannot drive")
            b = (args.models / (args.shadow + ".json")).read_bytes()
            if digest(b) != args.shadow:
                raise ValueError("invalid candidate")
            self.model = checked(json.loads(b))
            self.rev = args.shadow
        self.clock_samples = deque(maxlen=40)
        self.frames = deque(maxlen=10)
        self.trial_frame = asyncio.Event()
        self.acks = {}
        self.req = 0
        self.lease = 0
        self.thinking = None
        self.cut = 0
        self.finish_serial = None
        self.finish_acked = False
        self.next_capture = None
        self.completed_capture = None
        self.bench_hold = None
        self.bench_gesture = 0

    def write(self, obj):
        if self.run:
            self.run.log(obj)

    async def send(self, what, frame=None, action="STOP", src="human", ms=120, ttl=280):
        if not self.ws or self.ws.closed:
            raise ValueError("offline")
        f = frame or {}
        self.req += 1
        rid = self.req
        at = clock()
        seq = f.get("seq", 0)
        arm = f.get("arm", 0)
        if what == "HB":
            self.acks[rid] = at
            self.acks.pop(rid - 80, None)
            if len(self.acks) > 100:
                self.acks.clear()
        elif what != "HOLD":
            try:
                self.write(
                    dict(
                        type="cmd",
                        serial=rid,
                        source=src,
                        seq=seq,
                        action=action,
                        ms=ms,
                        decision_ns=at,
                        rev=self.rev if src == "model" else None,
                    )
                )
            except OSError:
                if what != "STOP":          # a full disk must never keep the car from stopping
                    raise
            self.last_sent = at
        body = f"{self.session} {rid} {what} {seq} {arm} {action} {ms} {ttl}".encode()
        await self.ws.send_bytes(sign(self.key, body))

    def closing(self):
        """Last chance to log before the run closes. Must not raise."""

    def heartbeat_period(self):
        return 0.09

    async def heartbeat_wait(self):
        await asyncio.sleep(self.heartbeat_period())

    async def heartbeats(self, ws):
        try:
            while self.ws is ws and not ws.closed:
                if self.auto is not None and (
                    clock() - self.lease > 1200000000
                    or not self.frames
                    or clock() - self.frames[-1]["ingress_ns"] > 300000000
                ):
                    self.auto = None
                    await self.send("STOP")
                frame = self.frames[-1] if self.frames else None
                proof = (
                    (getattr(self, "hello", None) or {}).get("trial") == 1
                    and frame and frame.get("jpeg_mode") == "RGB"
                    and frame.get("active") == "STOP" and frame.get("fresh") == "fresh"
                    and 0 <= clock() - frame["ingress_ns"] + frame["age_upper_ns"] < 280000000
                )
                await self.send("HB", frame if proof else None)
                # A trial frame may expire before the next periodic heartbeat.
                # Wake early after a validated frame reaches disk. Normal
                # heartbeats and the motion freshness threshold stay unchanged.
                if (getattr(self, "hello", None) or {}).get("trial") == 1:
                    try:
                        await asyncio.wait_for(self.trial_frame.wait(), timeout=0.09)
                    except asyncio.TimeoutError:
                        pass
                    self.trial_frame.clear()
                else:
                    await self.heartbeat_wait()
        except Exception:
            await ws.close()

    def on_ack(self, m, now):
        if m["result"] == "holding":
            return
        if m["result"] == "hb":
            sent = self.acks.pop(m["serial"], None)
            if sent is not None:
                t = m["rx_us"] * 1000
                self.clock_samples.append((now - sent, (sent + now) // 2 - t, now))
            return
        self.write(m)
        if m["serial"] == self.finish_serial and m["result"] == "stop":
            self.finish_acked = True
        self.status = f"#{m['id']} · {m['result']}"
        if m["result"] != "accepted":
            self.auto = None

    def timing(self, m, now):
        recent = [x for x in self.clock_samples if 0 <= now - x[2] < 2000000000]
        if not recent:
            return dict(fresh="no_sync")
        rtt, offset, at = min(recent)
        uncertainty = rtt // 2 + 2000000 + (now - at) // 1000
        age = now - (m["capture_us"] * 1000 + offset)
        return dict(
            clock_offset_ns=offset,
            error_ns=uncertainty,
            age_upper_ns=age + uncertainty,
            fresh=(
                "fresh"
                if age >= -uncertainty and age + uncertainty < FRAME_MAX_AGE_NS
                else "expired"
            ),
        )

    def usable(self, f):
        return bool(
            self.ws
            and f
            and not self.cut
            and f.get("mode") == "REMOTE"
            and self.last.get("mode") == "REMOTE"
            and f["arm"] == self.last["arm"]
            and f["fresh"] == "fresh"
            and clock() - f["ingress_ns"] + f["age_upper_ns"] < 260000000
        )

    async def predict(self, f, img, run):
        try:
            x = await asyncio.to_thread(features, img, f)
            if self.run is not run:
                return
            if self.model:
                a, p = infer(self.model, x)
                self.pred = dict(
                    type="prediction",
                    seq=f["seq"],
                    action=a,
                    p=p,
                    rev=self.rev,
                    decision_ns=clock(),
                )
                self.write(self.pred)
                if (
                    self.auto == f["arm"]
                    and self.usable(f)
                    and clock() - self.last_sent > 420000000
                ):
                    if p < 0.80 or a == "STOP" or not allowed(a, f):
                        self.auto = None
                        await self.send("STOP", f, src="model")
                    else:
                        await self.send("MOVE", f, a, "model")
            if self.args.teacher and (not self.cloud_job or self.cloud_job.done()):
                self.cloud_job = asyncio.create_task(self.teacher(x, f, run))
        except (ValueError, KeyError) as exc:
            self.status = "预测不可用 " + str(exc)
            if self.auto is not None and self.run is run:
                self.auto = None
                await self.send("STOP")

    async def teacher(self, x, f, run):
        try:
            reply = await asyncio.to_thread(
                remote, self.args.teacher, "predict", {"x": x, "seq": f["seq"]}, 4
            )
            if reply["seq"] != f["seq"] or reply["action"] not in ACTIONS:
                raise ValueError()
            if self.run is run:
                self.write(
                    dict(
                        type="teacher",
                        seq=f["seq"],
                        action=reply["action"],
                        rev=str(reply.get("rev", ""))[:80],
                        decision_ns=clock(),
                    )
                )
        except Exception:
            if self.run is run:
                self.write(dict(type="teacher_unavailable", seq=f["seq"]))

    def split_video(self):
        return False

    async def accept(self, req):
        if req.headers.get("Origin") or self.ws is not None:
            return web.Response(status=403)
        ws = web.WebSocketResponse(max_msg_size=74000, compress=False, heartbeat=8)
        self.ws = ws
        try:
            await ws.prepare(req)
        except Exception:
            self.ws = None
            raise
        hb = None
        self.session = 0
        try:
            msg = await ws.receive(timeout=4)
            if msg.type != WSMsgType.BINARY:
                raise ValueError("missing hello")
            h, _ = unpack(self.key, msg.data)
            if (
                h.get("type") != "hello"
                or h.get("v") != 1
                or len(h["epoch"]) != 16
                or not all(c in "0123456789abcdefABCDEF" for c in h["epoch"])
            ):
                raise ValueError("bad hello")
            self.session = int(h["session"])
            self.req = 0
            self.last = {}
            self.last_rx = 0
            self.bench_hold = None
            self.bench_gesture = 0
            self.frames.clear()
            self.clock_samples.clear()
            self.acks.clear()
            self.pred = {}
            self.pic = b""
            self.cloud_job = None
            self.auto = None
            # How the camera is mounted is known here, not by the firmware.
            if getattr(self.args, "camera_mount", None):
                h["camera_mount"] = self.args.camera_mount
            self.status = "模拟设备 · 不训练" if h["device"] == "SIM" else "连接成功"
            self.hello = h
            self.cut = 0
            self.finish_serial = None
            self.finish_acked = False
            self.run = Run(self.args.data, h, self.args.split, self.args.group,
                           capture_context=self.capture_context)
            print("session", self.run.d, flush=True)
            hb = asyncio.create_task(self.heartbeats(ws))
            prev = None
            async for msg in ws:
                if msg.type != WSMsgType.BINARY:
                    break
                now = clock()
                m, b = unpack(self.key, msg.data)
                if m.get("session") != self.session:
                    raise ValueError("session changed")
                if m["type"] == "hello":
                    continue
                if m["type"] == "ack":
                    self.on_ack(m, now)
                    continue
                if m.get("epoch") != h["epoch"] or m["type"] not in ("state", "frame"):
                    raise ValueError("bad epoch/type")
                if self.split_video():
                    # The control socket never imports camera telemetry into
                    # the live pad state. Only matched heartbeat ACKs own it.
                    if m["type"] != "state" or b:
                        raise ValueError("unexpected video on control connection")
                    self.write(m)
                    continue
                if self.auto is not None and (
                    m["arm"] != self.auto or m["mode"] != "REMOTE"
                ):
                    self.auto = None
                if m["type"] == "frame":
                    if m["seq"] <= 0 or (prev is not None and m["seq"] <= prev):
                        raise ValueError("sequence regression")
                    if (
                        m["seq"] % 30 == 1
                        and shutil.disk_usage(self.run.d).free < KEEP_FREE
                    ):
                        raise ValueError("low disk")
                    m["jpeg_mode"] = validate_image(b)
                    m.update(self.timing(m, now))
                    gap = m["seq"] - prev - 1 if prev is not None else 0
                    m.update(ingress_ns=now, sha256=digest(b), gap=gap)
                    if m["gap"]:
                        m["fresh"] = "gap"
                    prev = m["seq"]
                    self.pic = b
                    self.frames.append(m)
                    (self.run.d / f"{prev}.jpg").write_bytes(b)
                    if h.get("trial") == 1 and m.get("fresh") == "fresh":
                        self.trial_frame.set()
                    if (self.model or self.args.teacher) and (
                        not self.thinking or self.thinking.done()
                    ):
                        self.thinking = asyncio.create_task(
                            self.predict(m, b, self.run)
                        )
                self.write(m)
                self.last = m
                self.last_rx = now
                if (
                    self.cut
                    and self.finish_acked
                    and now >= self.cut
                    and m["mode"] in ("LOCK", "WEB_BENCH")
                    and m["active"] == "STOP"
                ):
                    self.write(dict(type="capture_end", stop_serial=self.finish_serial,
                                    epoch=h["epoch"], session=self.session))
                    self.cut = 0
                    self.finish_serial = None
                    self.finish_acked = False
                    completed, self.run = self.run, None
                    completed.close(True)
                    self.completed_capture = completed.d.name
                    self.run = Run(self.args.data, self.hello, *self.next_capture,
                                   capture_context=self.capture_context)
                    self.next_capture = None
                    self.frames.clear()
                    self.pic = b""
                    self.status = "上一轮已保存，开始新记录"
                elif self.cut and now >= self.cut + 4000000000:
                    self.cut = 0
                    self.finish_serial = None
                    self.finish_acked = False
                    self.next_capture = None
                    self.status = "未确认停止，本轮还未保存"
        except Exception as exc:
            self.status = "离线 · " + str(exc)[:100]
            print("stream:", exc, flush=True)
        finally:
            if hb:
                hb.cancel()
            if self.session and not ws.closed:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(self.send("STOP"), 0.2)
            for t in [self.thinking, getattr(self, "cloud_job", None)]:
                if t:
                    t.cancel()
            self.closing()
            r = self.run
            self.ws = None
            self.run = None
            self.auto = None
            self.last = {}
            self.last_rx = 0
            self.bench_hold = None
            self.frames.clear()
            self.pic = b""
            self.cut = 0
            self.finish_serial = None
            self.finish_acked = False
            self.next_capture = None
            if not self.status.startswith("离线"):
                self.status = "离线 · S3 已断开"
            if r:
                r.close(False)
            await ws.close()
        return ws

    async def bench_input(self, req):
        now = clock()
        op, token = req.query.get("op"), req.query.get("token", "")
        hold = self.bench_hold
        if op == "release":
            if hold is not None and hold.token == token:
                self.bench_hold = None
                if self.ws and not self.ws.closed:
                    await self.send("REL", {"seq": hold.gesture, "arm": hold.arm})
            return web.Response(text="ok")
        if (
            not self.run or not self.ws or self.ws.closed or self.run.split != "bench" or self.cut
            or self.last.get("mode") != "WEB_BENCH" or now - self.last_rx >= 650000000
            or req.query.get("session") != str(self.session)
            or req.query.get("arm") != str(self.last.get("arm"))
        ):
            return web.Response(status=409)
        if op == "begin":
            action = req.query.get("a")
            if action not in ACTIONS or action == "STOP" or len(token) != 36:
                return web.Response(status=400)
            if hold and hold.arm == self.last["arm"] and now - hold.seen < 400000000:
                return web.Response(status=409)
            self.bench_gesture += 1
            self.bench_hold = BenchHold(token, self.last["arm"], action, self.bench_gesture, now)
        elif op == "hold" and hold and hold.token == token and hold.arm == self.last["arm"]:
            if now - hold.seen >= 300000000:
                return web.Response(status=409)
            hold.seen = now
            await self.send("HOLD", {"seq": hold.gesture, "arm": hold.arm}, hold.action)
        else:
            return web.Response(status=409)
        return web.Response(text="ok")

    async def dashboard(self, req):
        if req.host not in ("127.0.0.1:8787", "localhost:8787"):
            return web.Response(status=403)
        headers = {"Cache-Control": "no-store", "X-Frame-Options": "DENY"}
        if req.path == "/":
            return web.Response(
                text=(HERE / "dashboard.html")
                .read_text()
                .replace("TOKEN_HERE", self.ui),
                content_type="text/html",
                headers=headers,
            )
        if req.path == "/reviews" or req.path.startswith("/review/"):
            return await serve_review(req, self.args.data, self.ui)
        if req.headers.get("X-Station") != self.ui:
            return web.Response(status=403)
        if req.path == "/bench" and req.method == "POST":
            return await self.bench_input(req)
        if req.path in ("/state", "/image"):
            now = clock()
            newest = self.frames[-1] if self.frames else None
            preview_live = newest is not None and now - newest["ingress_ns"] < PREVIEW_TIMEOUT_NS
        if req.path == "/state":
            frame = dict(self.last)
            if frame.get("type") == "frame" and "age_upper_ns" in frame:
                frame["age_upper_ns"] += now - frame["ingress_ns"]
                if frame["fresh"] == "fresh" and frame["age_upper_ns"] >= FRAME_MAX_AGE_NS:
                    frame["fresh"] = "expired"
            return web.json_response(
                dict(
                    frame=frame,
                    seq=newest["seq"] if newest else 0,
                    camera="live" if preview_live else "stalled" if newest else "waiting",
                    camera_rotation=camera_rotation(self.hello) if self.run else 0,
                    msg=self.status,
                    auto=self.auto is not None,
                    bench=bool(self.run and self.run.split == "bench" and not self.cut),
                    capture=dict(split=self.run.split, group=self.run.group) if self.run else None,
                    reset_reason=self.hello.get("reset_reason") if self.run else None,
                    completed_capture=self.completed_capture,
                    finishing=bool(self.cut),
                    rev=self.rev,
                    guess=self.pred,
                    drive=bool(self.args.allow_drive and self.model),
                ),
                headers=headers,
            )
        if req.path == "/image":
            return web.Response(
                body=self.pic if preview_live else b"",
                headers=dict(
                    headers,
                    **{"X-Frame": str(newest["seq"] if preview_live else 0)},
                ),
                content_type="image/jpeg",
            )
        if req.path != "/input" or req.method != "POST" or not self.ws:
            return web.Response(status=409)
        a = req.query.get("a")
        if self.cut and a != "STOP":
            return web.Response(status=409, text="等本轮结束后再继续")
        f = next(
            (m for m in self.frames if str(m["seq"]) == req.query.get("seq")), None
        )
        if a == "FINISH":
            if not self.frames or not self.run:
                return web.Response(status=409, text="等本轮结束或收到画面后再保存")
            split = req.query.get("next_split", self.run.split)
            group = req.query.get("next_group", self.run.group)
            if "next_split" in req.query or "next_group" in req.query:
                if split not in ("bench", "train", "eval") or not re.fullmatch(
                    r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}", group
                ):
                    return web.Response(status=400, text="路线名用 1–48 个英文字母、数字、下划线或短横线")
                if split == "eval" and self.args.allow_drive:
                    return web.Response(status=409, text="独立评估需要关闭模型驾驶")
            self.next_capture = (split, group)
            self.auto = None
            self.bench_hold = None
            self.cut = clock() + 1100000000
            self.finish_serial = self.req + 1
            self.finish_acked = False
            await self.send("STOP")
            self.status = "锁定中，等待最后一秒观测"
        elif a == "STOP":
            self.auto = None
            self.bench_hold = None
            await self.send("STOP")
        elif a == "KEEP":
            if self.auto is not None:
                self.lease = clock()
        elif a == "LABEL" and f and clock() - f["ingress_ns"] < 300000000:
            self.write(dict(type="label", action="STOP", seq=f["seq"]))
            self.status = "标记停止示范"
        elif a == "AUTO" and self.args.allow_drive and self.model and self.usable(f):
            self.auto = f["arm"]
            self.lease = clock()
        elif a in ACTIONS and self.usable(f):
            self.auto = None
            await self.send("MOVE", f, a)
        else:
            return web.Response(status=409, text="请检查 ARM、画面时延和授权")
        return web.Response(text="ok")


async def start(s, rover_bind="0.0.0.0"):
    for port, host, handler in [
        (8765, rover_bind, s.accept),
        (8787, "127.0.0.1", s.dashboard),
    ]:
        app = web.Application()
        app.router.add_route("*", "/rover" if port == 8765 else "/{path:.*}", handler)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        await web.TCPSite(runner, host, port).start()
    print("控制台 http://127.0.0.1:8787/  |  WebSocket :8765/rover", flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--data", type=Path, default=Path("captures"))
    p.add_argument("--models", type=Path, default=Path("models"))
    p.add_argument("--rover-bind", default="0.0.0.0")
    p.add_argument("--pair-key", type=Path, help="reuse an existing local pairing file")
    p.add_argument("--group", default="bench")
    p.add_argument("--capture-context", type=Path, help="copy this context.json into each new capture")
    p.add_argument("--split", choices=("bench", "train", "eval"), default="bench")
    p.add_argument("--camera-mount", choices=("inverted",),
                   help="record that the camera is mounted so that its raw image is upright")
    p.add_argument("--teacher")
    p.add_argument("--shadow")
    p.add_argument("--allow-drive", action="store_true")
    args = p.parse_args()
    if args.split == "eval" and args.allow_drive:
        p.error("holdout is manual-only")
    if args.pair_key is not None and not args.pair_key.is_file():
        p.error("--pair-key points to an existing local pairing file")
    key = pair(args.pair_key or Path(".rover-key"))
    if args.pair_key is None:
        print("首次配网密钥（勿分享）", key.decode(), flush=True)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.168.1.1", 8765))
            print("本机参考 IPv4（请核对 Wi-Fi 网卡）", probe.getsockname()[0])
    except OSError:
        pass
    try:
        asyncio.run(start(Station(args, key), args.rover_bind))
    except KeyboardInterrupt:
        pass
