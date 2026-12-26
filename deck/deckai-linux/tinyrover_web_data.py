"""Deck Home's authenticated web poll. Read only, except Observe's existing worker lease.

The caller serialises polls off the control path and stops polling when no client
is watching. No background timer here: the shared Observe lease expires naturally.
"""
import base64
import contextlib
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import struct
import time
import zlib

import tinyrover_observe as O
import tinyrover_service as T

ACTIONS = ("STOP", "F", "B", "L", "R", "FL", "FR", "BL", "BR")
DECISIONS = ("improved", "tie_only", "no_improvement", "inputs_changed")


def uint(value):
    return value if type(value) is int and 0 <= value <= 0xffffffff else None


def training(root, hold):
    """Progress counts receipted jobs, not guessed epochs or a claim the watcher is alive."""
    out = dict(status="waiting", samples=None, progress=None, detail="")
    state = root / "state"
    summary = T.read_json(state / "intake" / "summary.json")
    labels = summary.get("labels") if isinstance(summary, dict) else None
    if isinstance(labels, dict):
        train, test = (uint(labels.get(k)) for k in ("train", "eval"))
        if train is not None and test is not None:
            out.update(samples=train + test, detail=f"训练 {train} · 评估 {test}")
    path = state / "training.sqlite"
    if path.is_file():
        # One snapshot; never create a database or read model weights.
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.025)) as db:
            total, done, last = db.execute(
                "SELECT count(*), count(receipt), (SELECT receipt FROM visual_jobs ORDER BY seq DESC LIMIT 1) "
                "FROM visual_jobs").fetchone()
        if total:
            out.update(progress=done / total, detail=(out["detail"] + f" · 已回执 {done}/{total}").lstrip(" ·"))
            if done < total:
                out["status"] = "queued"
            else:
                decision = json.loads(last).get("decision")
                out["status"] = decision if decision in DECISIONS else "unavailable"
    if hold and out["status"] in ("queued", "waiting"):
        out["status"] = "paused"
    return out


def data_url(kind, data):
    return "data:image/" + kind + ";base64," + base64.b64encode(data).decode("ascii")


def thumbnail(pixels):
    """Observe's 160x120 grey record as PNG. Home has no Pillow."""
    def chunk(name, body):
        return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))

    rows = b"".join(b"\x00" + pixels[i:i+160] for i in range(0, len(pixels), 160))
    return data_url("png", b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 160, 120, 8, 0, 0, 0, 0))
                    + chunk(b"IDAT", zlib.compress(rows, 1)) + chunk(b"IEND", b""))


def judgement(snap, frame):
    """A decision belongs to its own thumbnail, never to the newer station JPEG."""
    m, pixels = snap.get("meta") or {}, snap.get("pixels")
    pic = m.get("picture") or {}
    sha, conf = m.get("model_sha256"), m.get("conf")
    seq, kind = uint(m.get("seq")), m.get("model_kind")
    if (m.get("status") != "live" or m.get("ended") or m.get("hash_ok") is not True
            or not seq or seq > frame["seq"] or seq != pic.get("seq")
            or m.get("session") != frame["session"] or pic.get("session") != frame["session"]
            or kind not in ("approved", "diagnostic") or not isinstance(sha, str)
            or not re.fullmatch("[0-9a-f]{64}", sha) or m.get("judged_sha256") != sha
            or m.get("shown") not in ACTIONS or m.get("raw_top1") not in ACTIONS
            or type(conf) not in (float, int) or not 0 <= conf <= 1
            or (m.get("w"), m.get("h")) != (160, 120) or not pixels or len(pixels) != 19200):
        return None
    elapsed = time.time() - pic["wall"]
    latency = m["frame_age_ms"]
    if not (0 <= snap["age"] < .6 and -.001 <= elapsed < .6 and 0 <= latency < 400):
        return None
    age = latency + max(0, elapsed) * 1000
    if age >= 240:
        return None
    reason = m.get("filter")
    return dict(image=thumbnail(pixels), seq=seq, age_ms=int(age),
                model=dict(id=sha[:12], status=kind, action=m["shown"], raw=m["raw_top1"], confidence=conf,
                           filter=reason if reason in ("low_conf", "sensor_block", "sensor_unknown") else None))


def distance(frame, key, limit):
    pair = frame.get(key)
    if isinstance(pair, list) and len(pair) == 2:
        mm, at = map(uint, pair)
        ms = uint(frame.get("ms"))
        if mm and ms is not None and at is not None and ((ms - at) & 0xffffffff) < limit:
            return mm
    return None


class Source:
    def __init__(self, home, root):
        self.root = Path(root)
        self.link = O.ReadOnlyLink(home, store=lambda: self.root)
        self.observe = O.ObservePanel(home, link=self.link, threads=False)
        self.next_training = 0
        self.training = None

    def read(self):
        now = time.monotonic()
        if now >= self.next_training:
            self.next_training = now + 2
            try:
                self.training = training(self.root, self.link.S._READY.get("watch"))
            except (OSError, ValueError, TypeError, AttributeError, sqlite3.Error):
                self.training = dict(status="unavailable", samples=None, progress=None, detail="")
        result = dict(image=None, live=False, seq=None, session=None, arm=None, active=None, age_ms=None,
                      bench=False, manual_hold=False, front_mm=None, rear_mm=None, sonar_mm=None, imu_ok=None,
                      model=dict(id=None, action=None, raw=None, filter=None, confidence=None, status="unavailable"),
                      training=self.training)
        snap = {}
        # Starter is gated by Home's station and Talk state. A refused or broken
        # worker must not prevent a verified raw camera view.
        with contextlib.suppress(Exception):
            snap = self.observe.step(now)
        try:
            self.camera(result, snap)
        except (OSError, ValueError, KeyError, AttributeError, TypeError, OverflowError):
            pass
        return result

    def camera(self, result, snap, retry=True):
        token = self.link.S.read_ui_token(self.root)
        if not token:
            return
        started = time.monotonic()
        state = json.loads(self.link.get("/state", token, timeout=.15)[1])
        frame = state.get("frame") or {}
        age = uint(frame.get("age_upper_ns"))
        if (state.get("camera") != "live" or frame.get("type") != "frame" or frame.get("fresh") != "fresh"
                or not uint(frame.get("seq")) or uint(frame.get("session")) is None or age is None
                or age / 1e6 + (time.monotonic() - started) * 1000 >= 280):
            return
        view = None
        with contextlib.suppress(KeyError, AttributeError, ValueError, TypeError, OverflowError):
            view = judgement(snap, frame)
        if not view:
            headers, jpeg = self.link.get("/image", token, timeout=.15)
            if headers.get("X-Frame") != str(frame["seq"]):
                # A frame can arrive between the two GETs. Fetch one new
                # matched pair, never reuse a picture or retry an input.
                if retry:
                    self.camera(result, {}, retry=False)
                return
            if hashlib.sha256(jpeg).hexdigest() != frame.get("sha256"):
                return
            self.link.S.validate_jpeg(jpeg)
            current = json.loads(self.link.get("/state", token, timeout=.15)[1])
            if current.get("camera") != "live" or any(
                    current["frame"].get(k) != frame.get(k) for k in ("epoch", "session", "arm")):
                return
            elapsed = age / 1e6 + (time.monotonic() - started) * 1000
            if elapsed >= 280:
                return
            view = dict(image=data_url("jpeg", jpeg), seq=frame["seq"], age_ms=int(elapsed))
        active = frame.get("active")
        result.update(view, live=True, session=frame["session"], arm=uint(frame.get("arm")),
                      active=active if active in ACTIONS else None, bench=state.get("bench") is True and frame.get("mode") == "WEB_BENCH",
                      manual_hold=state.get("manual_hold") is True, front_mm=distance(frame, "front", 220),
                      rear_mm=distance(frame, "rear", 220), sonar_mm=distance(frame, "sonar", 350),
                      imu_ok=frame.get("imu_ok") if type(frame.get("imu_ok")) is bool else None)
