"""The rover's camera on the Deck, live: every frame with the Donkey model's judgement over its nine actions.

Owner task 2026-12-24 (TinyRover task 1, via Codex). Two halves in one file:

* The worker, run with the TinyRover env's python from a transient user unit while the Learn page shows the live view:

      <store>/env/<env>/bin/python -B -s -E tinyrover_live.py --host <store>/src/<snap>/<PACKAGE>/host \
          --out-dir /run/user/<uid>/tinyrover-live [--seconds 3600]

  It reads the station's loopback console only, through tinyrover_shadow_diag's guarded console (GET /, /state and
  /image; anything else raises before it is sent), and judges each new verified frame with the diagnostic weights
  of tinyrover_shadow_diag ("diagnostic weights - not a real-car model", untrained, seeded). It never stops by
  itself on a dropped stream: the console coming back is a recovery. It stops when nobody watches (the page touches
  WATCH at least every WATCH_SECONDS), after --seconds, or when the unit is stopped (Talk stops every
  deckai-tinyrover-* unit).

  It keeps ONE picture: FRAME, rewritten in place (tmp file + rename) in /run/user only, mode 0600, as a 160x120 grey
  thumbnail inside the record. No JPEG is written anywhere, nothing goes on the network, and no picture outlives the
  next frame. EVENTS gets the stall and recovery transitions only (no pictures); SUMMARY the totals at the end.

* The Home half (stdlib only): read() for the page, and Starter, which runs the worker through the shadow
  diagnostic's own gates (tinyrover_shadow_order.ShadowDiag.reason: Talk idle, heat, space, drive=false, the
  station's --no-remote-drive, camera live) and its own unit options.

The decision shown is filtered (stop_filter): STOP unless the frame is live, the model is at least
donkey_replay.CONFIDENCE sure, and policy.allowed passes the frame's own sensors. The raw top-1 is kept beside it.
"""
import argparse
import json
import os
from pathlib import Path
import struct
import sys
import time
from uuid import uuid4

import tinyrover_shadow_diag as D

MAGIC = b"TRL1"
FRAME, WATCH, EVENTS, SUMMARY = "frame.bin", "watch", "events.jsonl", "summary.json"
SIZE = (160, 120)               # the thumbnail: QVGA / 2, grey, one byte a pixel
WATCH_SECONDS = 20              # no page for this long: the worker ends
BEAT = 1.0                      # the record is rewritten at least this often, frame or not
STALL_S = 1.0                   # = donkey_shadow.STALL_NS: no prediction for this long is a stalled stream
MAX_SECONDS = 3600              # one unit's life; the page starts a new one while it stays open
SLEEP = 0.05
UNIT = "deckai-tinyrover-live.service"      # tinyrover_service.UNIT_PREFIX: Talk starting stops it
STATUSES = ("live", "stale", "offline")
FILTERS = ("low_conf", "sensor_block", "sensor_unknown", "stale", "offline")


def stop_filter(status, event, frame, allowed, confidence):
    """(shown action, why it is STOP or None). STOP unless the frame is live, the raw top-1 is confident enough and the
    rover's own sensors allow that move (policy.allowed: STOP always passes)."""
    if status != "live" or not event or event.get("status") != "prediction":
        return "STOP", status if status in ("stale", "offline") else "stale"
    raw = event["raw_top1"]
    if event["conf"] < confidence:
        return "STOP", "low_conf"
    try:
        ok = allowed(raw, frame)
    except (KeyError, TypeError, ValueError, IndexError):
        return "STOP", "sensor_unknown"
    return (raw, None) if ok else ("STOP", "sensor_block")


def grey(jpeg, rotation=0):
    """The SIZE grey thumbnail of one verified frame (bytes, row by row); turned 180 degrees as the station says."""
    import io
    from PIL import Image
    with Image.open(io.BytesIO(jpeg)) as image:
        small = image.convert("L").resize(SIZE, Image.Resampling.BILINEAR)
        if rotation == 180:
            small = small.transpose(Image.Transpose.ROTATE_180)
        return small.tobytes()


def pack(meta, pixels):
    body = json.dumps(meta, ensure_ascii=False, allow_nan=False, sort_keys=True).encode()
    return MAGIC + struct.pack(">I", len(body)) + body + (pixels or b"")


def unpack(data):
    """(meta, pixels or None) of a FRAME record; ValueError if it is not one."""
    if data[:4] != MAGIC or len(data) < 8:
        raise ValueError("not a live record")
    n = struct.unpack(">I", data[4:8])[0]
    if n > 65536 or len(data) < 8 + n:
        raise ValueError("cut live record")
    meta = json.loads(data[8:8 + n])
    if not isinstance(meta, dict):
        raise ValueError("not a live record")
    pixels = data[8 + n:]
    w, h = meta.get("w"), meta.get("h")
    return meta, (pixels if pixels and isinstance(w, int) and isinstance(h, int) and len(pixels) == w * h else None)


def write_atomic(path, data):
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(data)
    os.replace(tmp, path)


class Worker:
    """The loop, with its clocks injectable: mono_ns (monotonic ns), wall (epoch s), sleep. Tests speed them up."""

    def __init__(self, out_dir, console, predict, model_sha, *, policy, confidence, fresh_ns, digest,
                 mono_ns=time.monotonic_ns, wall=time.time, sleep=time.sleep, thumb=grey, watch=True):
        self.dir, self.console, self.predict, self.sha = Path(out_dir), console, predict, model_sha
        self.policy, self.confidence, self.fresh_ns, self.digest = policy, confidence, fresh_ns, digest
        self.mono_ns, self.wall, self.sleep, self.thumb, self.watch = mono_ns, wall, sleep, thumb, watch
        self.run_id = uuid4().hex
        self.pixels = self.picture_meta = None
        self.n = self.stalls = self.recoveries = 0
        self.by_raw, self.by_filter = {}, {}
        self.status, self.last_event, self.last_pred = "offline", None, None
        self.frame, self.rotation, self.jpeg = {}, 0, None
        self.stalled = False
        self.longest_stall = 0.0

    # The guarded console's state() and the model's predict(), wrapped: observe() keeps its own logic, and the
    # worker sees the frame's sensors and the verified JPEG it was judged on.
    def state(self):
        s = self.console.state()
        self.frame, self.rotation = s.get("frame") or {}, s.get("camera_rotation") or 0
        return s

    def image(self):
        return self.console.image()

    def judged(self, jpeg):
        self.jpeg = jpeg
        return self.predict(jpeg)

    def event(self, text):
        with open(self.dir / EVENTS, "a", encoding="utf-8") as out:
            out.write(json.dumps(dict(text, run=self.run_id, wall=round(self.wall(), 3)), sort_keys=True) + "\n")

    def watched(self):
        if not self.watch:
            return True
        try:
            return self.wall() - (self.dir / WATCH).stat().st_mtime < WATCH_SECONDS
        except OSError:
            return False

    def step(self, previous):
        """One poll: observe, then the status of the stream. Returns the new `previous` frame key."""
        self.jpeg = None
        try:
            previous, ev = D.observe(self, self.judged, previous, self.policy.ACTIONS, self.confidence, self.fresh_ns,
                                     self.digest, clock=self.mono_ns)
        except PermissionError:
            raise
        except (OSError, ValueError, KeyError):
            ev = {"status": "console_unavailable"}
        now = self.mono_ns()
        if ev and ev["status"] == "prediction":
            if self.stalled:
                self.recoveries += 1
                self.event({"status": "stream_recovered", "silence_s": round((now - self.last_pred) / 1e9, 2),
                            "seq": ev["seq"]})
                self.stalled = False
            self.last_pred, self.status, self.last_event = now, "live", ev
            self.n += 1
            if self.jpeg is not None:
                self.pixels = self.thumb(self.jpeg, self.rotation)
                self.picture_meta = {"seq": ev["seq"], "session": ev["session"], "wall": round(self.wall(), 3)}
        elif ev and ev["status"] in ("console_unavailable", "no_frame"):
            self.status = "offline"
        elif ev:            # a stale or unverified frame: the console answers, the picture is not live
            self.status = "stale"
        silence = (now - self.last_pred) / 1e9 if self.last_pred is not None else None
        if self.status == "live" and silence is not None and silence >= STALL_S:
            self.status = "stale"
        if silence is not None and silence >= STALL_S:
            self.longest_stall = max(self.longest_stall, silence)
            if not self.stalled:
                self.stalled = True
                self.stalls += 1
                self.event({"status": "stream_stalled", "as": self.status})
        return previous, ev

    def meta(self):
        ev = self.last_event if self.status == "live" else None
        shown, why = stop_filter(self.status, ev, self.frame, self.policy.allowed, self.confidence)
        last = self.last_event or {}
        return {"schema": 1, "run": self.run_id, "status": self.status, "n": self.n,
                "shown": shown, "shown_zh": D.ZH[shown], "filter": why,
                "raw_top1": last.get("raw_top1"), "raw_zh": D.ZH.get(last.get("raw_top1")),
                "conf": last.get("conf"), "seq": last.get("seq"), "session": last.get("session"),
                "hash_ok": last.get("hash_ok"), "inference_ms": last.get("inference_ms"),
                "picture": self.picture_meta, "w": SIZE[0], "h": SIZE[1],
                "model_label": D.MODEL_LABEL, "model_sha256": self.sha, "confidence_threshold": self.confidence,
                "stalls": self.stalls, "recoveries": self.recoveries, "wall": round(self.wall(), 3)}

    def run(self, seconds):
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        started, beat, previous, last_key = self.mono_ns(), None, None, None
        self.started_wall = self.wall()
        self.event({"status": "started", "model_label": D.MODEL_LABEL, "model_sha256": self.sha})
        why = "seconds"
        while (self.mono_ns() - started) / 1e9 < seconds:
            if not self.watched():
                why = "unwatched"
                break
            previous, ev = self.step(previous)
            meta = self.meta()
            key = (meta["status"], meta["n"], meta["filter"])
            now = self.mono_ns()
            if key != last_key or beat is None or (now - beat) / 1e9 >= BEAT:
                write_atomic(self.dir / FRAME, pack(meta, self.pixels))
                last_key, beat = key, now
            if ev and ev.get("status") == "prediction":
                self.by_raw[ev["raw_top1"]] = self.by_raw.get(ev["raw_top1"], 0) + 1
                self.by_filter[str(meta["filter"])] = self.by_filter.get(str(meta["filter"]), 0) + 1
            self.sleep(SLEEP)
        self.status = "offline"
        write_atomic(self.dir / FRAME, pack(dict(self.meta(), ended=why), None))   # the last picture goes too
        summary = {"status": "summary", "run": self.run_id, "ended": why,
                   "seconds": round((self.mono_ns() - started) / 1e9, 1), "predictions": self.n,
                   "stalls": self.stalls, "recoveries": self.recoveries, "longest_stall_s": round(self.longest_stall, 2),
                   "by_raw_top1": self.by_raw, "by_filter": self.by_filter, "model_label": D.MODEL_LABEL,
                   "model_sha256": self.sha}
        self.event(summary)
        write_atomic(self.dir / SUMMARY, json.dumps(summary, sort_keys=True).encode())
        return summary


def run(host, url, out_dir, seconds, predict=None, model_sha=None, allowed=D.ALLOWED_OUT, **clocks):
    donkey_shadow, donkey_replay, policy = D.load_host(host)
    out = D.check_out(out_dir, allowed)
    if predict is None:
        predict, model_sha = D.diagnostic_model(donkey_replay)
    counts = {}
    console = D.guarded_console(donkey_shadow, url, counts)
    worker = Worker(out, console, predict, model_sha, policy=policy, confidence=donkey_replay.CONFIDENCE,
                    fresh_ns=donkey_shadow.FRESH_NS, digest=policy.digest, **clocks)
    summary = worker.run(seconds)
    summary["requests"] = dict(counts)
    summary["action_commands_sent"] = sum(n for k, n in counts.items() if not k.startswith("GET ") and k != "refused")
    write_atomic(out / SUMMARY, json.dumps(summary, sort_keys=True).encode())
    return summary


# ---------------------------------------------------------------- the Home half (stdlib only)

def live_dir():
    return Path(f"/run/user/{os.getuid()}/tinyrover-live")


def read(folder, wall=time.time):
    """What the page draws: {meta, pixels, age} of FRAME, or {"missing": True}. Never raises."""
    try:
        meta, pixels = unpack((Path(folder) / FRAME).read_bytes())
    except (OSError, ValueError):
        return {"missing": True}
    try:
        age = wall() - float(meta.get("wall"))
    except (TypeError, ValueError):
        age = None
    return {"meta": meta, "pixels": pixels, "age": age}


def touch(folder):
    folder = Path(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    (folder / WATCH).touch()


class Starter:
    """Starts the worker from the Learn page, through the shadow diagnostic's gates and unit options."""

    def __init__(self, learner, folder=None):
        self.learner, self.folder = learner, Path(folder or live_dir())

    def __call__(self):
        """None once the unit was started, else the reason (a learn_why_* word where there is one)."""
        import tinyrover_shadow_order as O
        if O.RUNNING.locked():
            return "diag_running"
        launch = self.learner.S._READY.get("launch")
        if launch is None:
            return "busy"
        root = self.learner.store()
        runner = O.ShadowDiag(self.learner.home, launch[0], launch[1], lambda text: print(text, flush=True),
                              run=self.learner.run, get=self.learner.get, root=root)
        why = runner.reason()
        if why == "talk_active":
            return "talk"
        if why in ("drive_not_off", "remote_drive_unproven"):
            return "diag_unsafe"
        if why in ("console_unavailable", "no_console_token") or (why or "").startswith("camera_"):
            return "link"
        if why:
            return "gate"
        python, host = O.S.runtime(root, O.T.read_json(root / "state" / "env.json"))
        work = root / "tmp" / "live"
        work.mkdir(mode=0o700, parents=True, exist_ok=True)
        import zipfile
        with zipfile.ZipFile(launch[0]) as app:
            for name in ("tinyrover_shadow_diag.py", "tinyrover_live.py"):
                with open(work / name, "wb") as out:
                    out.write(app.read(O.FOLDER + name))
                os.chmod(work / name, 0o600)
        touch(self.folder)
        runner.unit(UNIT, MAX_SECONDS + 60, [python, "-B", "-s", "-E", work / "tinyrover_live.py", "--host", host,
                                             "--console", runner.console, "--out-dir", self.folder,
                                             "--seconds", MAX_SECONDS], wait=False)
        print("DECKAI_TINYROVER_LIVE started", flush=True)
        return None


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--host", required=True, help="the prepared TinyRover host/ directory (donkey_shadow.py)")
    p.add_argument("--console", default="http://127.0.0.1:8787")
    p.add_argument("--out-dir", required=True)
    p.add_argument("--seconds", type=int, default=MAX_SECONDS)
    a = p.parse_args()
    if not 1 <= a.seconds <= MAX_SECONDS:
        p.error(f"--seconds must be 1..{MAX_SECONDS}")
    s = run(a.host, a.console, a.out_dir, a.seconds)
    print(json.dumps({k: s[k] for k in ("ended", "seconds", "predictions", "stalls", "recoveries",
                                        "action_commands_sent")}, sort_keys=True))
    return 0 if s["action_commands_sent"] == 0 else 3


if __name__ == "__main__":
    sys.exit(main())
