"""End-to-end harness: the real pinned station.py (TinyRover-Learn fec654b + tinyrover/deck-native.patch) on loopback,
talking to tinyrover_fake_s3.FakeS3, driven through its loopback console. Test-only; never packaged.

The host tree comes from TINYROVER_HOST (a prepared host/ directory, as the VM tests use) or is prepared here from a
local TinyRover-Learn clone (TINYROVER_LEARN_REPO, read only: git archive of the pinned commit, then git apply of the
pinned patch into a temp dir). The station's argv is tinyrover_station.station_command's, the Deck's own, with two
substitutions only: the venv python -> this python, and --rover-bind <Wi-Fi IPv4> -> 127.0.0.1 (station_command
refuses loopback on purpose). Ports are the station's fixed 8765 and 8787, so tests run one station at a time.

DriveClient is the reference Deck drive at the station level: begin, hold every HOLD_EVERY s, release, exactly the
calls the station's /bench console takes. It is the protocol path the Drive UI must use; the UI's own stop triggers
are tested through the UI adapter (test_tinyrover_drive_e2e.UiAdapter).
"""
import contextlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid

HERE = Path(__file__).resolve().parent
PIN_COMMIT = json.loads((HERE / "tinyrover" / "source.json").read_text())["commit"]
PACKAGE = "hardware/TinyRover-CoreS3-v1.0-RC1"
CONSOLE = "http://127.0.0.1:8787"
HOLD_EVERY = 0.06          # the reference drive repeats its hold 16x a second (station needs < 0.3 s, S3 < 0.2 s)


def learn_repo():
    for cand in (os.environ.get("TINYROVER_LEARN_REPO"), "C:/tinyrover-deck-sync", "C:/trD-learn",
                 str(Path.home() / "TinyRover-Learn")):
        if cand and (Path(cand) / ".git").exists():
            return Path(cand)
    return None


def prepare_host(tmp, manual=False):
    """The pinned host/ directory: TINYROVER_HOST, or archive + patch from the local clone. None if neither.
    manual=True: the opt-in manual-drive build's host, tinyrover/manual-drive.patch stacked on deck-native.patch (as
    tinyrover_service.load_pins stacks them); TINYROVER_MANUAL_HOST overrides it."""
    if manual and os.environ.get("TINYROVER_MANUAL_HOST"):
        return Path(os.environ["TINYROVER_MANUAL_HOST"]).resolve()
    if os.environ.get("TINYROVER_HOST") and not manual:
        return Path(os.environ["TINYROVER_HOST"]).resolve()
    repo = learn_repo()
    if repo is None:
        return None
    out = Path(tmp) / "src"
    out.mkdir()
    tar = Path(tmp) / "src.tar"
    with open(tar, "wb") as f:
        subprocess.run(["git", "-C", str(repo), "archive", PIN_COMMIT, PACKAGE + "/host", PACKAGE + "/tests",
                        "candidate_store.py"], stdout=f, check=True)
    with tarfile.open(tar) as t:
        t.extractall(out, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
    subprocess.run(["git", "apply", "--include=" + PACKAGE + "/host/*", str(HERE / "tinyrover" / "deck-native.patch")],
                   cwd=out, check=True)
    if manual:
        subprocess.run(["git", "apply", "--include=" + PACKAGE + "/host/*",
                        str(HERE / "tinyrover" / "manual-drive.patch")], cwd=out, check=True)
    return out / PACKAGE / "host"


def deck_argv(root, host, *, manual=False, split="bench"):
    """tinyrover_station.station_command's argv after '--', made runnable on loopback (see the module text).
    manual=True stands for the separate opt-in manual build: the one difference is no --no-remote-drive."""
    import tinyrover_station as S
    real = S.runtime
    S.runtime = lambda r, e: (Path(sys.executable), host)
    import inspect
    env = {"env": "0" * 64, "snapshot": "0" * 12 + "-" + "0" * 12}
    own_manual = "manual" in inspect.signature(S.station_command).parameters
    try:
        argv = S.station_command(root, env, "192.0.2.10", **({"manual": manual} if own_manual else {}))
    finally:
        S.runtime = real
    argv = argv[argv.index("--") + 1:]
    argv[argv.index("--rover-bind") + 1] = "127.0.0.1"
    if manual and not own_manual:       # until the opt-in build has its own argv, the one difference
        argv.remove("--no-remote-drive")
    if split != "bench":
        argv[argv.index("--split") + 1] = split
    assert "--allow-drive" not in argv
    return argv


def port_free(port):
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


class Station:
    """The real station.py process. root: a fresh store-like dir (captures/, models/, state/, tmp/)."""

    def __init__(self, host, root, *, manual=False, split="bench", model=None):
        self.host, self.root = Path(host), Path(root)
        for d in ("captures", "models", "state", "state/keys", "tmp"):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        import tinyrover_station as S
        self.key_path = S.key_path(self.root)
        self.key_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.key_path.exists():
            self.key_path.write_text(uuid.uuid4().hex)
        self.key = self.key_path.read_text().strip().encode()
        if model is not None:
            self.install_model(model)
        self.argv = deck_argv(self.root, self.host, manual=manual, split=split)
        self.proc = None
        self.token = None

    def install_model(self, model):
        sys.path.insert(0, str(self.host))
        import policy
        b = policy.canon(model)
        rev = policy.digest(b)
        (self.root / "models" / (rev + ".json")).write_bytes(b)
        (self.root / "models" / "active.json").write_text(json.dumps({"current": rev}))
        self.rev = rev

    def start(self, timeout=30):
        for port in (8765, 8787):
            if not port_free(port):
                raise RuntimeError(f"port {port} busy: another station is running")
        env = dict(os.environ, HOME=str(self.root / "tmp"), TMPDIR=str(self.root / "tmp"), PYTHONUNBUFFERED="1")
        self.log = open(self.root / "tmp" / "station.log", "wb")
        self.proc = subprocess.Popen(self.argv, cwd=str(self.root / "state"), env=env, stdout=self.log,
                                     stderr=subprocess.STDOUT)
        end = time.time() + timeout
        tok = self.root / "state" / "ui-token"
        while time.time() < end:
            if self.proc.poll() is not None:
                raise RuntimeError("station exited: " + self.log_text()[-800:])
            if tok.exists() and not port_free(8787) and not port_free(8765):
                self.token = tok.read_text().strip()
                return self
            time.sleep(0.1)
        raise TimeoutError("station did not start")

    def log_text(self):
        with contextlib.suppress(OSError):
            return (self.root / "tmp" / "station.log").read_text(errors="replace")
        return ""

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if getattr(self, "log", None):
            self.log.close()
        end = time.time() + 10
        while time.time() < end and not (port_free(8765) and port_free(8787)):
            time.sleep(0.1)

    # ------------------------------------------------------------ the console (loopback, X-Station token)
    def call(self, method, path, timeout=2):
        req = urllib.request.Request(CONSOLE + path, method=method,
                                     headers={"Host": "127.0.0.1:8787", "X-Station": self.token})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def state(self):
        status, body = self.call("GET", "/state")
        return json.loads(body) if status == 200 else {}

    def image(self):
        return self.call("GET", "/image")

    def input(self, a, **q):
        from urllib.parse import urlencode
        return self.call("POST", "/input?" + urlencode(dict(a=a, **q)))[0]

    def bench(self, op, **q):
        """The Deck's /bench call. The manual build's station wants each begin/hold's creation time (t, monotonic ns,
        the station's own clock on the same host): added here as the Deck adds it."""
        from urllib.parse import urlencode
        if op in ("begin", "hold") and "t" not in q:
            q["t"] = time.monotonic_ns()
        return self.call("POST", "/bench?" + urlencode(dict(op=op, **q)))[0]

    def wait_live(self, timeout=8):
        end = time.time() + timeout
        while time.time() < end:
            s = self.state()
            f = s.get("frame") or {}
            if s.get("camera") == "live" and f.get("mode") == "WEB_BENCH":
                return s
            time.sleep(0.05)
        raise TimeoutError("no live WEB_BENCH frame: " + json.dumps(self.state())[:300])

    def runs(self):
        return sorted(p for p in (self.root / "captures").iterdir() if p.is_dir())

    def events(self, run=None):
        run = run or self.runs()[-1]
        rows = []
        for line in (run / "events.jsonl").read_text().splitlines():
            if line.strip():
                rows.append(json.loads(line))
        return rows


class DriveClient:
    """The reference Deck drive at the station level (see the module text). Records every console answer."""

    def __init__(self, station):
        self.st = station
        self.answers = []           # (t_ns, op, status)
        self._stop = threading.Event()
        self._thread = None
        self.token = None
        self.pressed_ns = self.released_ns = None

    # The manual build's station (tinyrover/manual-drive.patch) wants each begin/hold's own creation time (t,
    # CLOCK_MONOTONIC ns) and answers 409 with a word while the car is not ready for a new gesture yet: the new arm
    # after the last STOP is not reported, or the CoreS3's 200 ms cool-down after a release is still running.
    NOT_READY = (b"arm_changed", b"not_bench")    # never "cooling" / "busy": no delayed start (Codex rule 5)

    def _post(self, op, **q):
        from urllib.parse import urlencode
        if op != "release":
            q["t"] = time.monotonic_ns()
        status, body = self.st.call("POST", "/bench?" + urlencode(dict(op=op, token=self.token, **q)))
        self.answers.append((time.monotonic_ns(), op, status))
        self.last_body = body
        return status

    def press(self, action):
        s = self.st.state()
        f = s.get("frame") or {}
        self.where = dict(session=str(f.get("session")), arm=str(f.get("arm")))
        self.token = str(uuid.uuid4())
        self.pressed_ns = time.monotonic_ns()
        status = self._post("begin", a=action, **self.where)
        end = time.monotonic() + 0.6                # the Drive panel's own BEGIN_WINDOW, about
        while status == 409 and self.last_body in self.NOT_READY and time.monotonic() < end:
            time.sleep(0.02)
            f = self.st.state().get("frame") or {}
            self.where = dict(session=str(f.get("session")), arm=str(f.get("arm")))
            status = self._post("begin", a=action, **self.where)
        if status != 200:
            return status
        self._stop.clear()
        self._thread = threading.Thread(target=self._hold, daemon=True)
        self._thread.start()
        return status

    def _hold(self):
        while not self._stop.is_set():
            try:
                self._post("hold", **self.where)
            except OSError:                     # the station is gone (test teardown): the press ends
                return
            self._stop.wait(HOLD_EVERY)

    def gesture_seen(self, s3):
        """The gesture (HOLD seq) the S3 got for this press: the first HOLD after the press."""
        return next(c["seq"] for c in s3.ops("HOLD") if c["t_ns"] >= self.pressed_ns)

    def freeze(self):
        """The Deck stops sending holds without a release (a hung UI)."""
        self._stop.set()
        if self._thread:
            self._thread.join(2)

    def release(self):
        self.freeze()
        self.released_ns = time.monotonic_ns()
        return self._post("release")


def wait_for(pred, timeout, step=0.01):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(step)
    return pred()


# ---------------------------------------------------------------- the capture label oracle (requirement 3)
def wrap_diff(a, b):
    """a - b on the 32-bit millisecond clock, as a signed number (msNow wraps every ~49.7 days)."""
    d = (a - b) & 0xFFFFFFFF
    return d - (1 << 32) if d >= 1 << 31 else d


def oracle_labels(events, blocked=()):
    """What a correct human-drive intake must label, from the station's own events.jsonl of a bench round.

    A frame is a sample only if: type frame, mode WEB_BENCH, fresh == "fresh", gap 0, and
    - moving (active != STOP): its hold was ACKed "accepted" (an ack row with that id), and the frame was captured at
      or after the hold's start (capture_ms - start >= 0, wrap-aware). "active" is filled at SEND time, so a frame
      captured before the press and delivered during the hold is NOT a sample.
    - stopped (active == STOP): captured at or after the last hold ended (or no hold yet); a frame captured before
      the stop but sent after it is NOT a STOP sample.
    - not inside a blocked window (Deck-refused presses: (t0_capture_us, t1_capture_us) pairs).
    Returns {seq: label}. Model predictions and cmd rows never become labels.
    """
    accepted = {e["id"] for e in events if e.get("type") == "ack" and e.get("result") == "accepted"}
    out = {}
    for e in events:
        if e.get("type") != "frame" or e.get("mode") != "WEB_BENCH" or e.get("fresh") != "fresh" or e.get("gap"):
            continue
        cap = e["capture_us"]
        if any(a <= cap <= b for a, b in blocked):
            continue
        cms = (cap // 1000) & 0xFFFFFFFF
        if e["active"] != "STOP":
            if e["id"] in accepted and wrap_diff(cms, e["start"]) >= 0:
                out[e["seq"]] = e["active"]
        elif e["id"] == 0 or wrap_diff(cms, e["end"]) >= 0:
            out[e["seq"]] = "STOP"
    return out


def tmpdir():
    return tempfile.TemporaryDirectory(prefix="trv-e2e-")


def rmtree(path):
    shutil.rmtree(path, ignore_errors=True)
