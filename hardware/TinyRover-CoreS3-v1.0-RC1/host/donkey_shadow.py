"""Read-only Donkey Car shadow client for the Steam Deck."""

import argparse
from importlib.metadata import version
import json
from pathlib import Path
import platform
import re
import time
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener
from urllib.error import URLError
from uuid import uuid4

import numpy as np

from donkey_replay import CONFIDENCE, preprocess
from policy import ACTIONS, NoRedirect, canon, digest

FRESH_NS = 280_000_000
STALL_NS = 1_000_000_000


class Console:
    def __init__(self, url):
        origin = urlsplit(url)
        if (origin.scheme != "http" or origin.hostname not in ("127.0.0.1", "localhost")
                or origin.username or origin.password or origin.path not in ("", "/")
                or origin.query or origin.fragment):
            raise ValueError("use the station's loopback console via a local SSH tunnel")
        self.url = url.rstrip("/")
        self.opener = build_opener(ProxyHandler({}), NoRedirect())
        self.token = None

    def get(self, path):
        headers = {"Host": "127.0.0.1:8787"}
        if self.token is not None:
            headers["X-Station"] = self.token
        return self.opener.open(Request(self.url + path, headers=headers, method="GET"), timeout=1)

    def state(self):
        if self.token is None:
            with self.get("/") as response:
                token = re.search(rb"'X-Station':'([0-9a-f]{32})'", response.read(100_000))
            if token is None:
                raise ValueError("station console token not found")
            self.token = token[1].decode("ascii")
        try:
            with self.get("/state") as response:
                return json.loads(response.read(150_000))
        except URLError:
            self.token = None
            raise

    def image(self):
        with self.get("/image") as response:
            return int(response.headers["X-Frame"]), response.read(65_000)


def verify_bundle(bundle):
    receipt = json.loads((bundle / "receipt.json").read_bytes())
    names = ("manifest.json", "report.json", "donkey.keras")
    if receipt.get("published") is not False or set(receipt.get("artifacts", ())) != set(names):
        raise ValueError("expected an exported offline candidate receipt")
    for name in names:
        if digest((bundle / name).read_bytes()) != receipt["artifacts"][name]:
            raise ValueError(f"candidate checksum mismatch: {name}")
    manifest = json.loads((bundle / "manifest.json").read_bytes())
    report = json.loads((bundle / "report.json").read_bytes())
    if (receipt.get("decision") != "improved" or manifest["actions"] != ACTIONS
            or receipt["job"] != receipt["artifacts"]["manifest.json"]
            or report["manifest_sha256"] != receipt["job"] or report["status"] != "improved"
            or not report["by_route"].get("old") or not report["by_route"].get("new")):
        raise ValueError("candidate has no passing old/new route comparison")
    return dict(job=receipt["job"], data_sha256=digest(canon(manifest["records"])),
                manifest_sha256=receipt["artifacts"]["manifest.json"],
                model_sha256=receipt["artifacts"]["donkey.keras"],
                offline_report_sha256=receipt["artifacts"]["report.json"])


def load_bundle(bundle):
    from tensorflow import keras

    provenance = verify_bundle(bundle)
    model = keras.models.load_model(bundle / "donkey.keras", compile=False, safe_mode=True)
    return provenance, model


def review_evidence(path, provenance):
    raw = path.read_bytes()
    events = [json.loads(line) for line in raw.splitlines() if line.strip()]
    if len(events) < 3 or any(not isinstance(event, dict) for event in events):
        raise ValueError("shadow evidence has no completed run with predictions")
    start, summary = events[0], events[-1]
    run = start.get("run")
    if (start.get("status") != "started" or summary.get("status") != "summary"
            or not isinstance(run, str) or not re.fullmatch(r"[0-9a-f]{32}", run)
            or any(start.get(key) != value for key, value in provenance.items())
            or any(event.get("run") != run or event.get("job") != provenance["job"] for event in events)
            or not start.get("runtime")):
        raise ValueError("shadow evidence does not match the candidate or run")
    statuses = [event.get("status") for event in events[1:-1]]
    if ("started" in statuses or "summary" in statuses or not statuses.count("prediction")
            or summary.get("predictions") != statuses.count("prediction")
            or summary.get("stalls") != statuses.count("stream_stalled")
            or summary.get("recoveries") != statuses.count("stream_recovered")
            or summary.get("stalls") != summary.get("recoveries")
            or summary.get("stream_stalled_at_end") is not False):
        raise ValueError("shadow run did not finish with consistent live predictions")
    return dict(log_sha256=digest(raw), run=run, runtime=start["runtime"], summary=summary)


def observe(console, model, previous):
    request_at = time.monotonic_ns()
    state = console.state()
    frame = state["frame"]
    if frame.get("type") != "frame":
        return previous, {"status": "no_frame"}
    key = (frame["epoch"], frame["session"], frame["seq"])
    if key == previous:
        return previous, None
    age = frame.get("age_upper_ns", FRESH_NS)
    if frame.get("fresh") != "fresh" or not 0 <= age < FRESH_NS:
        return key, {"status": "stale_frame", "seq": key[2]}
    seq, jpeg = console.image()
    current = console.state()["frame"]
    if seq != key[2] or (current.get("epoch"), current.get("session")) != key[:2]:
        return previous, None
    if digest(jpeg) != frame.get("sha256"):
        return key, {"status": "frame_hash_mismatch", "seq": key[2]}
    input_ready = time.monotonic_ns()
    if age + input_ready - request_at >= FRESH_NS:
        return key, {"status": "stale_frame", "seq": key[2]}
    probabilities = np.asarray(model({"img_in": preprocess(jpeg)[None]}, training=False))[0]
    if (probabilities.shape != (len(ACTIONS),) or not np.isfinite(probabilities).all()
            or not np.isclose(probabilities.sum(), 1)):
        raise ValueError("invalid CNN action probabilities")
    finished = time.monotonic_ns()
    confidence = float(probabilities.max())
    action = ACTIONS[int(probabilities.argmax())] if confidence >= CONFIDENCE else "STOP"
    if age + finished - request_at >= FRESH_NS:
        return key, {"status": "stale_frame", "seq": key[2]}
    return key, dict(status="prediction", epoch=key[0], session=key[1], seq=key[2],
                     action=action, confidence=confidence,
                     source_age_upper_ms=round(age / 1e6, 1),
                     frame_age_upper_ms=round((age + finished - request_at) / 1e6, 1),
                     inference_ms=round((finished - input_ready) / 1e6, 1),
                     client_ms=round((finished - request_at) / 1e6, 1))


class ShadowMetrics:
    def __init__(self, started):
        self.started = self.last_prediction = started
        self.stalls = self.recoveries = self.longest_silence = 0
        self.stalled = False
        self.inference_ms = []
        self.frame_age_upper_ms = []

    def record(self, event, now):
        silence = now - self.last_prediction
        transitions = []
        if silence >= STALL_NS:
            self.longest_silence = max(self.longest_silence, silence)
            if not self.stalled:
                transitions.append(dict(status="stream_stalled", silence_ms=round(silence / 1e6, 1)))
                self.stalled = True
                self.stalls += 1
        if event and event["status"] == "prediction":
            if self.stalled:
                transitions.append(dict(status="stream_recovered", silence_ms=round(silence / 1e6, 1),
                                        epoch=event["epoch"], session=event["session"], seq=event["seq"]))
                self.stalled = False
                self.recoveries += 1
            self.last_prediction = now
            self.inference_ms.append(event["inference_ms"])
            self.frame_age_upper_ms.append(event["frame_age_upper_ms"])
        return transitions

    def summary(self, now):
        def p95(samples):
            return round(float(np.percentile(samples, 95)), 1) if samples else None

        return dict(status="summary", duration_ms=round((now - self.started) / 1e6, 1),
                    predictions=len(self.inference_ms), stalls=self.stalls, recoveries=self.recoveries,
                    stream_stalled_at_end=self.stalled,
                    longest_stall_ms=round(self.longest_silence / 1e6, 1),
                    inference_p95_ms=p95(self.inference_ms),
                    frame_age_upper_p95_ms=p95(self.frame_age_upper_ms))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--console", default="http://127.0.0.1:8787")
    parser.add_argument("--seconds", type=int, default=120)
    args = parser.parse_args()
    if not 1 <= args.seconds <= 3600:
        parser.error("--seconds must be between 1 and 3600")
    provenance, model = load_bundle(args.bundle)
    job = provenance["job"]
    console = Console(args.console)
    run = uuid4().hex
    print(json.dumps(dict(status="started", run=run, **provenance, requested_seconds=args.seconds,
                          runtime=dict(system=platform.system(), machine=platform.machine(),
                                       python=platform.python_version(),
                                       tensorflow=version("tensorflow"), keras=version("keras")))),
          flush=True)
    previous = None
    last_status = None
    deadline = time.monotonic() + args.seconds
    metrics = ShadowMetrics(time.monotonic_ns())
    while time.monotonic() < deadline:
        try:
            previous, event = observe(console, model, previous)
        except (OSError, URLError):
            event = {"status": "console_unavailable"}
        for transition in metrics.record(event, time.monotonic_ns()):
            print(json.dumps(dict(job=job, run=run, **transition)), flush=True)
        if event and (event["status"] == "prediction" or event["status"] != last_status):
            print(json.dumps(dict(job=job, run=run, **event)), flush=True)
            last_status = event["status"]
        time.sleep(0.05)
    now = time.monotonic_ns()
    for transition in metrics.record(None, now):
        print(json.dumps(dict(job=job, run=run, **transition)), flush=True)
    print(json.dumps(dict(job=job, run=run, **metrics.summary(now))), flush=True)


if __name__ == "__main__":
    main()
