"""Diagnostic TinyRover shadow run: the pinned donkey_shadow client with untrained diagnostic weights.

Owner task 2026-12-22. Run it on the Deck with the TinyRover env's python, from no unit and no install:

    <store>/env/<env>/bin/python -I -B tinyrover_shadow_diag.py --host <store>/src/<snap>/<PACKAGE>/host \
        --out /run/user/<uid>/tinyrover-shadow/<run>.jsonl --seconds 120

- Reads the station's loopback console only: GET /, /state and /image, through donkey_shadow.Console. Every request
  is counted. Any other method or path raises before it is sent, so action_commands_sent is 0 by construction.
- The model is donkey_replay.build_model() with SEED, never trained: "diagnostic weights - not a real-car model".
  Its output is not a driving decision. Below donkey_replay.CONFIDENCE the shown action is STOP, and the raw top-1 is
  kept as a diagnostic.
- Writes one JSON line per event to --out (SSD store or /run/user only) for donkey_shadow_view.py serve. No JPEG is
  written anywhere: the picture stays in memory, and only its sha256 is logged.
"""
import argparse
import hashlib
import json
import math
from datetime import datetime, timezone
import os
from pathlib import Path
import sys
import time
from uuid import uuid4

MODEL_LABEL = "diagnostic weights - not a real-car model"
ZH = {"STOP": "停止", "F": "前进", "B": "后退", "L": "左转", "R": "右转",
      "FL": "前进左转", "FR": "前进右转", "BL": "后退左转", "BR": "后退右转"}   # as donkey_shadow_view.py
READS = ("/", "/state", "/image")
ALLOWED_OUT = ("/var/lib/deckai/tinyrover/", "/run/user/")
FRAME_FIELDS = ("epoch", "session", "seq")


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def load_host(host):
    """The pinned host modules (donkey_shadow, donkey_replay, policy) from the prepared source tree."""
    host = str(Path(host).resolve(strict=True))
    if host not in sys.path:
        sys.path.insert(0, host)
    import donkey_replay
    import donkey_shadow
    import policy
    return donkey_shadow, donkey_replay, policy


def guarded_console(donkey_shadow, url, counts):
    """donkey_shadow.Console that can only GET /, /state and /image; every request is counted."""
    class Guarded(donkey_shadow.Console):
        def get(self, path):
            if path not in READS:
                counts["refused"] = counts.get("refused", 0) + 1
                raise PermissionError("read-only console: " + path)
            counts["GET " + path] = counts.get("GET " + path, 0) + 1
            return super().get(path)

    console = Guarded(url)
    opener = console.opener

    class Opener:      # the last word: only GET leaves this process
        def open(self, request, timeout=None):
            if request.get_method() != "GET" or request.selector not in READS:
                counts["refused"] = counts.get("refused", 0) + 1
                raise PermissionError("read-only console")
            return opener.open(request, timeout=timeout)
    console.opener = Opener()
    return console


def diagnostic_model(donkey_replay):
    """(predict(jpeg) -> 9 probabilities, sha256 of the weights). Untrained, seeded: diagnostic only."""
    import numpy as np
    from tensorflow import keras
    keras.utils.set_random_seed(donkey_replay.SEED)
    model = donkey_replay.build_model()
    sha = hashlib.sha256(b"".join(np.asarray(w).tobytes() for w in model.get_weights())).hexdigest()

    def predict(jpeg):
        return [float(p) for p in np.asarray(model({"img_in": donkey_replay.preprocess(jpeg)[None]},
                                                   training=False))[0]]
    return predict, sha


def observe(console, predict, previous, actions, confidence, fresh_ns, digest, clock=time.monotonic_ns):
    """donkey_shadow.observe, plus hash_ok, the raw top-1 and the fallback flag. (key, event or None)."""
    request_at = clock()
    state = console.state()
    frame = state["frame"]
    drive = state.get("drive")
    if frame.get("type") != "frame":
        return previous, {"status": "no_frame", "drive": drive}
    key = tuple(frame[k] for k in FRAME_FIELDS)
    if key == previous:
        return previous, None
    base = dict(zip(FRAME_FIELDS, key), active=frame.get("active"), drive=drive)
    age = frame.get("age_upper_ns", fresh_ns)
    if frame.get("fresh") != "fresh" or not 0 <= age < fresh_ns:
        return key, dict(base, status="stale_frame")
    seq, jpeg = console.image()
    current = console.state()["frame"]
    if seq != key[2] or (current.get("epoch"), current.get("session")) != key[:2]:
        return previous, None
    base.update(frame_sha256=frame.get("sha256"), hash_ok=digest(jpeg) == frame.get("sha256"))
    if not base["hash_ok"]:
        return key, dict(base, status="frame_hash_mismatch")
    ready = clock()
    if age + ready - request_at >= fresh_ns:
        return key, dict(base, status="stale_frame")
    probabilities = predict(jpeg)
    finished = clock()
    frame_age = age + finished - request_at
    if frame_age >= fresh_ns:
        return key, dict(base, status="stale_frame")
    if (len(probabilities) != len(actions) or any(not math.isfinite(p) or not 0 <= p <= 1 for p in probabilities)
            or abs(sum(probabilities) - 1) > 1e-3):
        raise ValueError("invalid CNN action probabilities")
    conf = max(probabilities)
    raw = actions[probabilities.index(conf)]
    fallback = conf < confidence
    action = "STOP" if fallback else raw
    return key, dict(base, status="prediction", action=action, action_zh=ZH[action], conf=round(conf, 4),
                     raw_top1=raw, raw_top1_zh=ZH[raw], fallback=fallback,
                     inference_ms=round((finished - ready) / 1e6, 1),
                     frame_age_upper_ms=round(frame_age / 1e6, 1))


def summarize(events, counts, actions):
    preds = [e for e in events if e["status"] == "prediction"]
    confs = sorted(e["conf"] for e in preds)
    seqs = [e["seq"] for e in preds]
    by = {a: sum(e["action"] == a for e in preds) for a in actions}
    raw = {a: sum(e["raw_top1"] == a for e in preds) for a in actions}
    return dict(status="summary", predictions=len(preds), by_action=by, by_raw_top1=raw,
                fallbacks=sum(e["fallback"] for e in preds),
                conf=dict(min=confs[0], p50=confs[len(confs) // 2], max=confs[-1]) if confs else None,
                hash_ok=sum(e.get("hash_ok") is True for e in events),
                hash_mismatch=sum(e["status"] == "frame_hash_mismatch" for e in events),
                stale=sum(e["status"] == "stale_frame" for e in events),
                sessions=sorted({(e["epoch"], e["session"]) for e in preds}),
                seq_first=seqs[0] if seqs else None, seq_last=seqs[-1] if seqs else None,
                drive_seen=sorted({str(e.get("drive")) for e in events}),
                active_seen=sorted({str(e.get("active")) for e in events if "active" in e}),
                requests=dict(counts),
                action_commands_sent=sum(n for k, n in counts.items() if not k.startswith("GET ") and k != "refused"))


def check_out(path, allowed=ALLOWED_OUT):
    resolved = str(Path(path).resolve())
    if allowed and not any(resolved.startswith(root) for root in allowed):
        raise ValueError("--out must be in the SSD store or /run/user")
    return Path(resolved)


def run(host, url, out, seconds, predict=None, model_sha=None, allowed=ALLOWED_OUT, sleep=0.05):
    donkey_shadow, donkey_replay, policy = load_host(host)
    out = check_out(out, allowed)
    out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if predict is None:
        predict, model_sha = diagnostic_model(donkey_replay)
    counts, events, run_id = {}, [], uuid4().hex
    console = guarded_console(donkey_shadow, url, counts)
    common = dict(run=run_id, model_label=MODEL_LABEL, model_sha256=model_sha)
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", buffering=1) as log:
        def write(event):
            stamp = utc()
            log.write(json.dumps(dict(event, t_utc=stamp, observed_utc=stamp, **common), ensure_ascii=False,
                                 allow_nan=False) + "\n")
        write(dict(status="started", confidence_threshold=donkey_replay.CONFIDENCE, requested_seconds=seconds))
        previous, last_status = None, None
        metrics = donkey_shadow.ShadowMetrics(time.monotonic_ns())
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                previous, event = observe(console, predict, previous, policy.ACTIONS, donkey_replay.CONFIDENCE,
                                          donkey_shadow.FRESH_NS, policy.digest)
            except PermissionError:
                raise
            except (OSError, ValueError, KeyError):
                event = {"status": "console_unavailable"}
            for transition in metrics.record(event, time.monotonic_ns()):
                write(transition)
            if event and (event["status"] in ("prediction", "frame_hash_mismatch") or event["status"] != last_status):
                events.append(event)
                write(event)
                last_status = event["status"]
            time.sleep(sleep)
        summary = dict(summarize(events, counts, policy.ACTIONS),
                       **{k: v for k, v in metrics.summary(time.monotonic_ns()).items() if k != "status"})
        write(summary)
    return summary


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--host", required=True, help="the prepared TinyRover host/ directory (donkey_shadow.py)")
    p.add_argument("--console", default="http://127.0.0.1:8787")
    p.add_argument("--out", required=True)
    p.add_argument("--seconds", type=int, default=120)
    a = p.parse_args()
    if not 1 <= a.seconds <= 600:
        p.error("--seconds must be 1..600")
    s = run(a.host, a.console, a.out, a.seconds)
    print(json.dumps({k: s[k] for k in ("predictions", "fallbacks", "hash_mismatch", "requests",
                                        "action_commands_sent")}, sort_keys=True))
    return 0 if s["action_commands_sent"] == 0 else 3


if __name__ == "__main__":
    sys.exit(main())
