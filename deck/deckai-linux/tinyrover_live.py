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

Which weights (Models, owner task 2026-12-24 via Codex): the approved Donkey model only, else the diagnostic ones. The
queue's newest review (approve or roll back, state/training.sqlite) names the job; Home's POINTER (approved.json, written
by publish() from the Learn page about every second) must name the same review and say the Deck's own check passes;
the staged bundle is copied whole into a private folder, checked with the pinned verify_bundle against the queue's
model sha and loaded from that copy (never a file that is still being written); it must answer 9 probabilities.
Anything else is the diagnostic weights with the reason (no approved model, sha mismatch, unreadable, wrong shape...).
The worker looks again every POINTER_EVERY s and switches between frames only: each judgement carries the weights
it was made with, and after a switch the old judgement is not shown again.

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

try:
    import tinyrover_shadow_diag as D
except ModuleNotFoundError as exc:     # in Home's stage-b overlay it is carried once, under shadow-diag/
    if exc.name != "tinyrover_shadow_diag":
        raise
    sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "shadow-diag"))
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


# ---------------------------------------------------------------- which weights: the approved model or the diagnostic

POINTER = "approved.json"       # Home's word on the queue's newest review: {seq, job, model_sha256, why}
POINTER_EVERY = 1.0             # the worker and the page look again this often
RETRY_REJECTED = 30.0           # rejected weights of the same review are tried again at most this often
MAX_FILE = 64 << 20
BUNDLE = ("receipt.json", "manifest.json", "report.json", "donkey.keras")
APPROVED_LABEL = "approved model"
REJECTED = ("no_approved", "waiting_check", "no_shadow_evidence", "deck_check_failed", "bundle_missing",
            "sha_mismatch", "unreadable", "wrong_shape", "bundle_invalid", "no_store")


class Rejected(Exception):
    """Approved weights that are not loaded; args[0] is one of REJECTED."""


def review_row(root):
    """(seq, job, operation, has_evidence) of the queue's newest review (approve or roll back), or None before the
    first one. Read only. sqlite3.Error while the queue writes: the caller keeps what it had."""
    import contextlib
    import sqlite3
    path = Path(root) / "state" / "training.sqlite"
    if not path.is_file():
        return None
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        row = db.execute("SELECT seq, job, operation, evidence IS NOT NULL FROM visual_shadow_reviews "
                         "ORDER BY seq DESC LIMIT 1").fetchone()
    return (row[0], row[1], row[2], bool(row[3])) if row else None


def diagnostic_ident(why):
    return {"kind": "diagnostic", "label": D.MODEL_LABEL, "why": why, "job": None, "data_sha256": None,
            "labels": None, "review_seq": None, "operation": None}


def keras_loader(donkey_replay, actions=9):
    """path -> predict(jpeg): the approved donkey.keras, refused unless it reads and answers 9 probabilities."""
    def load(path):
        import numpy as np
        from tensorflow import keras
        try:
            model = keras.models.load_model(path, compile=False, safe_mode=True)
        except Exception as exc:  # noqa: BLE001 - any failure to read the file is the same answer
            raise Rejected("unreadable") from exc
        w, h = donkey_replay.IMAGE_SIZE
        try:
            out = np.asarray(model({"img_in": np.zeros((1, h, w, 3), np.float32)}, training=False))
        except Exception as exc:  # noqa: BLE001 - wrong input layout
            raise Rejected("wrong_shape") from exc
        if out.shape != (1, actions) or not np.all(np.isfinite(out)) or abs(float(out.sum()) - 1) > 1e-3:
            raise Rejected("wrong_shape")

        def predict(jpeg):
            return [float(p) for p in np.asarray(model({"img_in": donkey_replay.preprocess(jpeg)[None]},
                                                       training=False))[0]]
        return predict
    return load


class Models:
    """The weights the worker judges with. Approved weights only when all of these hold: the queue's newest review
    names a job (approve or roll back) with shadow evidence; Home's POINTER names the same review and job and says
    the Deck's own check passes (tinyrover_pipeline.verdict, which the worker cannot run); the staged bundle, copied
    whole into a private folder first, passes the pinned verify_bundle with the same model sha as the queue; and the
    model loads and answers 9 probabilities. Anything else: the diagnostic weights, with the reason. Never raises."""

    def __init__(self, store, folder, diagnostic, verify, load, mono=time.monotonic):
        self.store, self.folder = (Path(store) if store else None), Path(folder)
        self.diagnostic, self.verify, self.load, self.mono = diagnostic, verify, load, mono
        self.key, self.predict, self.ident, self.retry_at, self.checked = None, None, None, 0.0, None
        self.use_diagnostic("no_store" if store is None else "waiting_check", None)

    def use_diagnostic(self, why, key):
        predict, sha = self.diagnostic
        self.key, self.predict, self.ident = key, predict, dict(diagnostic_ident(why), sha256=sha)

    def wanted(self):
        """(key, approved) where key names the state the worker should be in; None: keep the current one."""
        if self.store is None:
            return ("no_store",), False
        try:
            row = review_row(self.store)
        except Exception:  # noqa: BLE001 - sqlite3.Error while the queue writes, or a missing table: look again
            return None
        if row is None or row[1] is None:
            return ("no_approved", row and row[0]), False
        seq, job, operation, evidence = row
        try:
            pointer = json.loads((self.folder / POINTER).read_bytes())
        except (OSError, ValueError):
            pointer = None
        if not isinstance(pointer, dict) or (pointer.get("seq"), pointer.get("job")) != (seq, job):
            return ("waiting_check", seq, job), False
        if not evidence:
            return ("no_shadow_evidence", seq, job), False
        if pointer.get("why"):
            why = pointer["why"] if pointer["why"] in REJECTED else "deck_check_failed"
            return (why, seq, job), False
        sha = pointer.get("model_sha256")
        if not isinstance(sha, str) or len(sha) != 64:
            return ("sha_mismatch", seq, job), False
        return ("approved", seq, job, sha, operation), True

    def refresh(self, force=False):
        """Look at the pointer at most every POINTER_EVERY s. True when the weights in use changed."""
        now = self.mono()
        if not force and self.checked is not None and now - self.checked < POINTER_EVERY:
            return False
        self.checked = now
        found = self.wanted()
        if found is None:
            return False
        key, approved = found
        if key == self.key and (self.ident["kind"] == "approved" or not approved or now < self.retry_at):
            return False
        before = (self.ident["kind"], self.ident["sha256"], self.ident["why"])
        if not approved:
            self.use_diagnostic(key[0], key)
        else:
            _, seq, job, sha, operation = key
            try:
                predict, ident = self.open(job, sha)
                self.key, self.predict = key, predict
                self.ident = dict(ident, review_seq=seq, operation=operation)
            except Rejected as exc:
                self.use_diagnostic(exc.args[0], key)
                self.retry_at = now + RETRY_REJECTED
        return (self.ident["kind"], self.ident["sha256"], self.ident["why"]) != before

    def open(self, job, sha):
        """(predict, ident) of the staged bundle of this job, read once into a private copy. Rejected otherwise."""
        import shutil
        source = self.store / "state" / "shadow-ready" / job
        if not source.is_dir():
            raise Rejected("bundle_missing")
        copy = self.folder / f".model-{uuid4().hex}"
        copy.mkdir(mode=0o700)
        try:
            for name in BUNDLE:
                try:
                    st = os.lstat(source / name)
                except FileNotFoundError:
                    raise Rejected("bundle_missing") from None
                except OSError:
                    raise Rejected("unreadable") from None
                if not (st.st_mode & 0o170000 == 0o100000) or st.st_size > MAX_FILE:
                    raise Rejected("unreadable")
                try:
                    data = (source / name).read_bytes()
                except OSError:
                    raise Rejected("unreadable") from None
                write_atomic(copy / name, data)
            try:
                provenance = self.verify(copy)
                records = json.loads((copy / "manifest.json").read_bytes())["records"]
            except json.JSONDecodeError:
                raise Rejected("unreadable") from None
            except ValueError as exc:
                raise Rejected("sha_mismatch" if "checksum" in str(exc) else "bundle_invalid") from None
            except (OSError, KeyError, TypeError, AttributeError):
                raise Rejected("unreadable") from None
            if provenance.get("job") != job or provenance.get("model_sha256") != sha:
                raise Rejected("sha_mismatch")
            try:
                predict = self.load(copy / "donkey.keras")
            except Rejected:
                raise
            except Exception:  # noqa: BLE001 - a loader that fails is an unreadable file
                raise Rejected("unreadable") from None
        finally:
            shutil.rmtree(copy, ignore_errors=True)
        return predict, {"kind": "approved", "label": APPROVED_LABEL, "why": None, "sha256": sha, "job": job,
                         "data_sha256": provenance.get("data_sha256"), "labels": len(records)}


class Worker:
    """The loop, with its clocks injectable: mono_ns (monotonic ns), wall (epoch s), sleep. Tests speed them up."""

    def __init__(self, out_dir, console, predict, model_sha, *, policy, confidence, fresh_ns, digest,
                 mono_ns=time.monotonic_ns, wall=time.time, sleep=time.sleep, thumb=grey, watch=True, models=None):
        self.dir, self.console = Path(out_dir), console
        self.models = models or Models(None, out_dir, (predict, model_sha), None, None,
                                       mono=lambda: mono_ns() / 1e9)
        self.judge, self.judged_ident = None, None   # the weights of the frame being judged, then of the last one
        self.policy, self.confidence, self.fresh_ns, self.digest = policy, confidence, fresh_ns, digest
        self.mono_ns, self.wall, self.sleep, self.thumb, self.watch = mono_ns, wall, sleep, thumb, watch
        self.run_id = uuid4().hex
        self.pixels = self.picture_meta = None
        self.n = self.stalls = self.recoveries = self.switches = 0
        self.by_raw, self.by_filter = {}, {}
        self.status, self.last_event, self.last_pred = "offline", None, None
        self.frame, self.rotation, self.jpeg = {}, 0, None
        self.probs = self.last_probs = None     # the nine probabilities of the frame judged now, then of the last one
        self.stalled = False
        self.longest_stall = 0.0

    # The guarded console's state() and the model's predict(), wrapped: observe() keeps its own logic, and the
    # worker sees the frame's sensors and the verified JPEG it was judged on.
    def state(self):
        s = self.console.state()
        # Fixed inverted CoreS3 mount. The pinned legacy station still advertises
        # 180 for every Rover. Match Donkey's raw input on both station builds.
        self.frame, self.rotation = s.get("frame") or {}, 0
        return s

    def image(self):
        return self.console.image()

    def judged(self, jpeg):
        self.jpeg = jpeg
        self.probs = self.judge(jpeg)
        return self.probs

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
        self.jpeg = self.probs = None
        # The weights are taken once per poll: a pointer change while this frame is judged applies to the next one.
        self.judge, ident = self.models.predict, self.models.ident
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
            self.last_pred, self.status, self.last_event, self.judged_ident = now, "live", ev, ident
            # Observe (owner requirement 1): the raw confidence of every class, of this frame only.
            self.last_probs = [round(float(x), 4) for x in self.probs] if self.probs is not None else None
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

    def model_fields(self):
        m = self.models.ident
        return {"model_label": m["label"], "model_sha256": m["sha256"], "model_kind": m["kind"], "model_why": m["why"],
                "model_job": m["job"], "model_data_sha256": m["data_sha256"], "model_review_seq": m["review_seq"]}

    def switched(self):
        """New weights: the last judgement was made with the old ones, so it is not shown again (STOP until the next
        frame is judged) and the record is rewritten at once."""
        self.switches += 1
        self.last_event = self.judged_ident = self.last_probs = None
        if self.status == "live":
            self.status = "stale"
        self.event(dict(self.model_fields(), status="model_switched"))
        write_atomic(self.dir / FRAME, pack(self.meta(), self.pixels))

    def meta(self):
        ev = self.last_event if self.status == "live" else None
        shown, why = stop_filter(self.status, ev, self.frame, self.policy.allowed, self.confidence)
        last = self.last_event or {}
        m = self.models.ident
        return {"schema": 1, "run": self.run_id, "status": self.status, "n": self.n,
                "shown": shown, "shown_zh": D.ZH[shown], "filter": why,
                "raw_top1": last.get("raw_top1"), "raw_zh": D.ZH.get(last.get("raw_top1")),
                "conf": last.get("conf"), "seq": last.get("seq"), "session": last.get("session"),
                "hash_ok": last.get("hash_ok"), "inference_ms": last.get("inference_ms"),
                "frame_age_ms": last.get("frame_age_upper_ms"),
                "probs": self.last_probs if self.last_event else None, "actions": list(self.policy.ACTIONS),
                "picture": self.picture_meta, "w": SIZE[0], "h": SIZE[1],
                "model_label": m["label"], "model_sha256": m["sha256"], "model_kind": m["kind"],
                "model_why": m["why"], "model_job": m["job"], "model_data_sha256": m["data_sha256"],
                "model_labels": m["labels"], "model_review_seq": m["review_seq"], "model_operation": m["operation"],
                "judged_sha256": (self.judged_ident or {}).get("sha256") if self.last_event else None,
                "confidence_threshold": self.confidence,
                "stalls": self.stalls, "recoveries": self.recoveries, "wall": round(self.wall(), 3)}

    def run(self, seconds):
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        started, beat, previous, last_key = self.mono_ns(), None, None, None
        self.started_wall = self.wall()
        self.models.refresh(force=True)
        self.event(dict(self.model_fields(), status="started"))
        why = "seconds"
        while (self.mono_ns() - started) / 1e9 < seconds:
            if not self.watched():
                why = "unwatched"
                break
            if self.models.refresh():
                self.switched()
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
                   "by_raw_top1": self.by_raw, "by_filter": self.by_filter, "switches": self.switches,
                   **self.model_fields()}
        self.event(summary)
        write_atomic(self.dir / SUMMARY, json.dumps(summary, sort_keys=True).encode())
        return summary


def run(host, url, out_dir, seconds, predict=None, model_sha=None, allowed=D.ALLOWED_OUT, store=None, load=None,
        **clocks):
    donkey_shadow, donkey_replay, policy = D.load_host(host)
    out = D.check_out(out_dir, allowed)
    if predict is None:
        predict, model_sha = D.diagnostic_model(donkey_replay)
    models = Models(store, out, (predict, model_sha), donkey_shadow.verify_bundle,
                    load or keras_loader(donkey_replay, len(policy.ACTIONS)),
                    mono=(lambda: clocks["mono_ns"]() / 1e9) if "mono_ns" in clocks else time.monotonic)
    counts = {}
    console = D.guarded_console(donkey_shadow, url, counts)
    worker = Worker(out, console, predict, model_sha, policy=policy, confidence=donkey_replay.CONFIDENCE,
                    fresh_ns=donkey_shadow.FRESH_NS, digest=policy.digest, models=models, **clocks)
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


def approved(root, verdict=None):
    """Home's reading of the queue's newest review for the live view: {seq, job, operation, model_sha256, why}.
    why is None only when that review names a job (approve, or roll back to an earlier approval) with shadow
    evidence, its model sha is in the queue, its bundle is staged and the Deck's own check passes now
    (tinyrover_pipeline.verdict). Raises sqlite3.Error / OSError while the queue cannot be read."""
    import contextlib
    import sqlite3
    row = review_row(root)
    if row is None or row[1] is None:
        return {"seq": row and row[0], "job": None, "operation": row and row[2], "model_sha256": None,
                "why": "no_approved"}
    seq, job, operation, evidence = row
    found = {"seq": seq, "job": job, "operation": operation, "model_sha256": None, "why": None}
    path = Path(root) / "state" / "training.sqlite"
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        sha = db.execute("SELECT sha256 FROM visual_artifacts WHERE job=? AND name='donkey.keras'", (job,)).fetchone()
    if not evidence:
        return dict(found, why="no_shadow_evidence")
    if not sha:
        return dict(found, why="bundle_invalid")
    found["model_sha256"] = sha[0]
    if not (Path(root) / "state" / "shadow-ready" / job).is_dir():
        return dict(found, why="bundle_missing")
    if verdict is None:
        import tinyrover_pipeline
        verdict = tinyrover_pipeline.verdict
    if not verdict(root, job).get("ok"):
        return dict(found, why="deck_check_failed")
    return found


def publish(root, folder, verdict=None):
    """Write POINTER for the worker when it changed; the last one stays while the queue cannot be read."""
    try:
        found = approved(root, verdict)
    except Exception:  # noqa: BLE001 - the queue is writing, or its tables are not there yet
        return None
    folder = Path(folder)
    data = json.dumps(found, sort_keys=True).encode()
    try:
        if (folder / POINTER).read_bytes() == data:
            return found
    except OSError:
        pass
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_atomic(folder / POINTER, data)
    return found


_REFUSED = None     # (word, reason) of the last refusal printed; None after a start


def refusal_token(text, limit=40):
    """A journal-safe word: [a-z0-9_] only, at most `limit` characters."""
    word = "".join(c if c in "abcdefghijklmnopqrstuvwxyz0123456789_" else "_" for c in str(text).lower())
    return word[:limit] or "none"


class Starter:
    """Starts the worker from the Learn page, through the shadow diagnostic's gates and unit options."""

    def __init__(self, learner, folder=None):
        self.learner, self.folder = learner, Path(folder or live_dir())

    def __call__(self):
        """None once the unit was started, else the reason (a learn_why_* word where there is one). A refusal is
        printed as DECKAI_TINYROVER_LIVE refused (Deck 2026-12-25: the page said why, the journal nothing), once
        per reason in a row: the page retries every learn_panel.LIVE_RESTART s."""
        global _REFUSED
        word, why = self.check()
        if word is None:
            _REFUSED = None
            return self.start(*why)
        if (word, why) != _REFUSED:
            _REFUSED = word, why
            print(f"DECKAI_TINYROVER_LIVE refused word={word} why={refusal_token(why)}", flush=True)
        return word

    def check(self):
        """(None, (launch, root, runner)) when the worker may start, else (learn_why_* word, the gate's own reason)."""
        import tinyrover_shadow_order as O
        if O.RUNNING.locked():
            return "diag_running", "diag_running"
        launch = self.learner.S._READY.get("launch")
        if launch is None:
            return "busy", "no_sync_yet"
        root = self.learner.store()
        runner = O.ShadowDiag(self.learner.home, launch[0], launch[1], lambda text: print(text, flush=True),
                              run=self.learner.run, get=self.learner.get, root=root)
        why = runner.reason()
        if why == "talk_active":
            return "talk", why
        if why in ("drive_not_off", "remote_drive_unproven"):
            return "diag_unsafe", why
        if why in ("console_unavailable", "no_console_token") or (why or "").startswith("camera_"):
            return "link", why
        if why:
            return "gate", why
        return None, (launch, root, runner)

    def start(self, launch, root, runner):
        import tinyrover_shadow_order as O
        python, host = O.S.runtime(root, O.T.read_json(O.T.state_file(root, "env.json")))
        work = root / "tmp" / "live"
        work.mkdir(mode=0o700, parents=True, exist_ok=True)
        import zipfile
        with zipfile.ZipFile(launch[0]) as app:
            for name, member in (("tinyrover_shadow_diag.py", O.FOLDER + "tinyrover_shadow_diag.py"),
                                 ("tinyrover_live.py", "tinyrover_live.py")):     # this module is the worker too
                with open(work / name, "wb") as out:
                    out.write(app.read(member))
                os.chmod(work / name, 0o600)
        touch(self.folder)
        publish(root, self.folder)
        runner.unit(UNIT, MAX_SECONDS + 60, [python, "-B", "-s", "-E", work / "tinyrover_live.py", "--host", host,
                                             "--console", runner.console, "--out-dir", self.folder,
                                             "--seconds", MAX_SECONDS, "--store", root], wait=False)
        print("DECKAI_TINYROVER_LIVE started", flush=True)
        return None


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--host", required=True, help="the prepared TinyRover host/ directory (donkey_shadow.py)")
    p.add_argument("--console", default="http://127.0.0.1:8787")
    p.add_argument("--out-dir", required=True)
    p.add_argument("--seconds", type=int, default=MAX_SECONDS)
    p.add_argument("--store", help="the TinyRover store (state/training.sqlite, state/shadow-ready/): the approved "
                                   "model when there is one; without it the diagnostic weights only")
    a = p.parse_args()
    if not 1 <= a.seconds <= MAX_SECONDS:
        p.error(f"--seconds must be 1..{MAX_SECONDS}")
    s = run(a.host, a.console, a.out_dir, a.seconds, store=a.store)
    print(json.dumps({k: s[k] for k in ("ended", "seconds", "predictions", "stalls", "recoveries",
                                        "action_commands_sent")}, sort_keys=True))
    return 0 if s["action_commands_sent"] == 0 else 3


if __name__ == "__main__":
    sys.exit(main())
