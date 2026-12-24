"""TinyRover training data from hand-pushed clips, and what happens to it: the logic behind learn_panel.

Spec: docs/tinyrover-deck-standalone.md section 19. The owner taps a direction, pushes the car by hand for PUSH
seconds, and that direction is the label (owner decision 2026-12-21, evaluation routes too). The car's motor power
stays disconnected and the station keeps --no-remote-drive. This module can only ask the station for:
GET /state and /image, POST /input?a=FINISH (seal a round) and POST /review/<round>/labels. It has no other input.

- One clip is one sealed round: FINISH into the route, LEAD seconds to get ready, PUSH seconds, FINISH back to
  bench. Only a round the station sealed (DONE, the expected split, group, session and context) is labelled, and
  only frames inside the push that pass the pinned training rules (tinyrover_ready.judge).
- Progress is state/record.json in the SSD store, written before and after every label change, so leaving the page,
  a reboot, a dropped link or Talk costs at most the clip in progress. Undoing a clip empties its labels, which is
  how the pinned code excludes it. Nothing is deleted here: the record also names the rounds that gave nothing and
  the training places the owner chose to delete, and tinyrover_keep acts on it (accepted clips stay otherwise).
- hold(): the watcher waits until every route of the pass is complete (tinyrover_station.sync asks).
- Shadow: a bounded unit without network. The pinned donkey_shadow.py talks to a forwarder on the unit's own
  loopback; that reaches Home's relay through a Unix socket, which answers GET /, /state and /image only and never
  hands out the console token.
- Approve and roll back call the pinned queue. Both are records of a review; nothing here enables driving.
"""
from collections import Counter
import contextlib
import hashlib
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import queue
import re
import shutil
import socket
import socketserver
import sqlite3
import subprocess
import sys
import threading
import time

import tinyrover_ready as R
import tinyrover_service as T

ACTIONS = ("STOP", "F", "B", "L", "R", "FL", "FR", "BL", "BR")   # host/policy.py:10
FIRST_PASS = (("train", "train-a"), ("train", "train-b"),
              ("eval", "heldout-old"), ("eval", "heldout-new"))  # the seeded plan, tinyrover_station.ROUTES
LEAD, PUSH = 2.0, 3.0
STEP_US = 300_000       # neighbouring frames are near copies: at most about three labels a second
MIN_USABLE = 3          # nine actions on two routes: 54 labels a split, the queue needs 12
GRACE = 30              # after the last clip: time to undo it before training may start
SHADOW_SECONDS = 120
SHADOW_GROUP = "shadow"     # the bench round of a shadow test, so that its own run.json says what it is
SHADOW_UNIT = "deckai-tinyrover-shadow.service"   # the prefix makes Talk stop it, like the other units
CONTEXT = {"profile": "rover01_mount01", "task": "indoor_short_step", "purpose": "demo"}
ROUND = re.compile(r"[0-9]+-[a-fA-F0-9]{16}-[0-9]+")   # host/review.py:13
JOB = re.compile(r"[0-9a-f]{64}")
DECISIONS = ("improved", "tie_only", "no_improvement")
REFUSED = ("invalid_input", "need_demonstrations", "need_holdout_routes", "route_plan_mismatch")


STATION = threading.Lock()      # one user of the station's FINISH at a time: the page's commands or tinyrover_keep
CLEANING = threading.Event()    # tinyrover_keep is deleting: the watcher must not start


class Repeat(Exception):
    """args[0]: why this clip (or tap) gave nothing, as a learn_why_* word."""


def digest(value):
    return hashlib.sha256(value).hexdigest()


# ---------------------------------------------------------------- the plan and its progress

def slots(number):
    """The routes of a pass. Later passes only add training routes; the evaluation routes stay the same."""
    return FIRST_PASS if number == 1 else (("train", f"train-{number}a"), ("train", f"train-{number}b"))


def record_path(root):
    return Path(root) / "state" / "record.json"


def valid(book):
    try:
        clips = book["clips"]
        return (book["schema"] == 1 and type(book["pass"]) is int and book["pass"] >= 1
                and type(book["jobs_before"]) is int and isinstance(clips, list)
                and (book["device"] is None or isinstance(book["device"], str))
                and book["open"] in (None, *range(len(slots(book["pass"]))))
                and (book["finished"] is None or type(book["finished"]) is int)
                and (book["trying"] is None or isinstance(book["trying"]["split"], str)
                     and isinstance(book["trying"]["group"], str) and type(book["trying"]["since"]) is int)
                and all(ROUND.fullmatch(e["episode"]) and (e["kind"] == "shadow" and JOB.fullmatch(e["job"])
                        or e["kind"] == "repeat" and isinstance(e["split"], str) and isinstance(e["group"], str))
                        for e in book["extra"])
                and all(ROUND.fullmatch(c["episode"]) and c["action"] in ACTIONS and type(c["pass"]) is int
                        and type(c["slot"]) is int and type(c["n"]) is int and isinstance(c["sha"], str)
                        and c["state"] in ("saving", "saved", "undoing", "undone", "discard") for c in clips))
    except (KeyError, TypeError, ValueError):
        return False


def load(root):
    """The progress, None before the first Start. Stop when the file is there but unreadable: never start over it."""
    path = record_path(root)
    if not os.path.lexists(path):
        return None
    book = T.read_json(path, limit=16 << 20)
    if not valid(book):
        raise T.Stop("record_state_invalid")
    return book


def done(book, slot):
    return {c["action"] for c in book["clips"]
            if c["pass"] == book["pass"] and c["slot"] == slot and c["state"] == "saved"}


def current(book):
    """The first route of this pass with an action missing, or None when all are complete. A pass that was complete
    stays so when the owner deletes one of its places later."""
    if book["finished"] is not None:
        return None
    return next((i for i in range(len(slots(book["pass"]))) if len(done(book, i)) < len(ACTIONS)), None)


def hold(root, now=time.time):
    """Why the watcher must wait, or None. Without a record there is nothing to wait for."""
    if CLEANING.is_set():
        return "cleaning"
    try:
        book = load(root)
    except T.Stop as exc:
        return exc.args[0]
    if book is None:
        import tinyrover_pipeline
        return tinyrover_pipeline.intake(root)     # no taps yet: an empty view, nothing to train on
    if current(book) is not None or book["finished"] is None:
        return "recording"
    if any(c["state"] == "discard" for c in book["clips"]):
        return "deleting"
    if 0 <= now() - book["finished"] < GRACE:
        return "recording_undo"
    import tinyrover_pipeline
    return tinyrover_pipeline.intake(root)     # the watcher reads only what the owner's taps labelled, once each


# ---------------------------------------------------------------- one clip

def kind_of(action):
    return R.FORWARD if action[0] == "F" else R.BACK if action[0] == "B" else R.TURNS


def blocked(action, frame):
    """Why the action could not be labelled on this telemetry: distance or attitude, or None. Not `fresh`: /state
    lets a frame age while it waits to be read, so only the sealed recording decides that."""
    if action == "STOP":
        return None
    return R.move_fault(frame, kind_of(action)) or R.hazard(dict(frame, fresh="fresh", imu_drop=0, why=None))


def judge(events, action, low, high):
    """(seqs to label, why the others do not count) for the push frames low < seq <= high of a sealed recording.

    tinyrover_ready's reading of the pinned host/train.py examples(), plus: no button pressed on the car's screen."""
    frames = [e for e in events if e.get("type") == "frame"]
    why, picked, last = Counter(), [], None
    for i, frame in enumerate(frames):
        if not low < frame["seq"] <= high:
            continue
        stop, move = R.judge(frames, i) or ("frame_gap", "frame_gap")     # None: the recording ends too early
        reason = stop if action == "STOP" else R.move_fault(frame, kind_of(action)) or move
        if not reason and any(z.get("active") != "STOP" for z in frames[i:i + 22]
                              if z["capture_us"] - frame["capture_us"] <= 1_000_000):
            reason = "car_button"
        if reason:
            why[reason] += 1
        elif last is None or frame["capture_us"] - last >= STEP_US:
            picked.append(frame["seq"])
            last = frame["capture_us"]
    return picked, why


def sealed_round(root, name, split, group, identity, context):
    """(events, device) of a round the station sealed for exactly this route, session and context, else Repeat."""
    folder = Path(root) / "captures" / str(name)
    if not ROUND.fullmatch(str(name)) or folder.is_symlink() or not (folder / "DONE").is_file():
        raise Repeat("seal")
    try:
        manifest = json.loads((folder / "run.json").read_bytes())
        events = [json.loads(row) for row in (folder / "events.jsonl").read_bytes().splitlines()]
        device = manifest["device"]
    except (OSError, ValueError, KeyError):
        raise Repeat("seal") from None
    if (manifest.get("split"), manifest.get("group")) != (split, group) \
            or (device.get("epoch"), device.get("session")) != identity \
            or any((e.get("epoch"), e.get("session")) != identity for e in events if e.get("type") == "frame") \
            or not any(e.get("type") == "capture_end" for e in events):
        raise Repeat("seal")
    if T.read_json(folder / "context.json") != context:
        raise Repeat("context")
    name = str(device.get("device", ""))
    if not name or name == "SIM" or name.startswith("FIXTURE"):
        raise Repeat("not_real")
    return events, name


# ---------------------------------------------------------------- the station's console

REQUESTS = re.compile(r"/input\?a=FINISH&next_split=(bench|train|eval)&next_group=[a-z0-9-]{1,48}"
                      r"|/review/" + ROUND.pattern + "/labels")


def console_post(path, ui_token, body=b"", timeout=5):
    """(status, body) of a POST to the station's loopback console. Only the two requests named above exist here."""
    from urllib.error import HTTPError
    from urllib.request import Request
    import tinyrover_station as S
    if not REQUESTS.fullmatch(path):
        raise ValueError("not a recording request")
    request = Request(S.CONSOLE + path, data=body, method="POST",
                      headers={"X-Station": ui_token, "Content-Type": "application/json"})
    try:
        with S.console_open(request, timeout) as response:
            return response.status, response.read(65_536)
    except HTTPError as exc:
        return exc.code, exc.read(4096)


# ---------------------------------------------------------------- shadow: Home's relay and the unit

class RelayHandler(BaseHTTPRequestHandler):
    """GET /, /state and /image of the station, for a client that must not have its token or its POSTs."""
    timeout = 5
    wbufsize = -1       # headers and body leave in one write: two would wait for each other's acknowledgement

    def do_GET(self):
        import tinyrover_station as S
        try:
            if self.path == "/":        # donkey_shadow.Console reads a token from this page; this one opens nothing
                headers, body = {}, b"'X-Station':'" + b"0" * 32 + b"'"
            elif self.path in ("/state", "/image"):
                headers, body = self.server.get(self.path, S.read_ui_token(self.server.root) or "", 1)
            else:
                return self.send_error(403)
        except OSError:
            return self.send_error(502)
        self.send_response(200)
        self.send_header("X-Frame", next((v for k, v in headers.items() if k.lower() == "x-frame"), "0"))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def serve(base, address, handler, name):
    class Server(socketserver.ThreadingMixIn, base):
        daemon_threads = True

        def handle_error(self, *_args):     # a client that hung up
            pass
    server = Server(address, handler)
    threading.Thread(target=server.serve_forever, daemon=True, name=name).start()
    return server


def relay(root, get, address=None):
    """Home's side: state/shadow.sock (the tests use a loopback TCP address)."""
    base = socketserver.TCPServer
    if address is None:
        base, address = socketserver.UnixStreamServer, str(Path(root) / "state" / "shadow.sock")
        with contextlib.suppress(FileNotFoundError):
            os.unlink(address)
    server = serve(base, address, RelayHandler, "tinyrover-shadow-relay")
    server.root, server.get = Path(root), get
    if isinstance(address, str):
        os.chmod(address, 0o600)
    return server


def forwarder(connect):
    """The unit's side: 127.0.0.1:<port> on its own loopback, each request passed on through `connect()`."""
    class Pass(socketserver.BaseRequestHandler):
        def handle(self):
            with contextlib.suppress(OSError), connect() as out:
                self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self.request.settimeout(5)
                out.settimeout(5)
                head = b""
                while b"\r\n\r\n" not in head and len(head) < 8192:
                    data = self.request.recv(4096)
                    if not data:
                        return
                    head += data
                out.sendall(head)
                while data := out.recv(65_536):
                    self.request.sendall(data)
    return serve(socketserver.TCPServer, ("127.0.0.1", 0), Pass, "tinyrover-shadow-forward")


def shadow_command(launcher, release, root, python):
    """Like the watcher's unit: this signed app, no network, bounded. The time limit ends it even if Home is gone."""
    return ["/usr/bin/systemd-run", "--user", "--quiet", "--collect", "--unit", SHADOW_UNIT,
            "-p", "Type=exec", "-p", "UMask=0077", "-p", "NoNewPrivileges=yes", "-p", "KillMode=control-group",
            "-p", "TimeoutStopSec=10", "-p", "PrivateNetwork=yes", "-p", "Nice=5", "-p", "CPUQuota=200%",
            "-p", "MemoryMax=3G", "-p", f"RuntimeMaxSec={SHADOW_SECONDS + 180}",
            "--", python, "-I", "-B", str(Path(launcher).resolve(strict=True)), "--tinyrover", "shadow", release,
            str(root)]


def shadow_log(root, request):
    """The log file of a request (state/shadow.json), after checking its shape."""
    if not isinstance(request, dict) or not JOB.fullmatch(str(request.get("job"))) \
            or type(request.get("at")) is not int:
        raise T.Stop("shadow_request_invalid")
    return Path(root) / "logs" / f"shadow-{request['job'][:12]}-{request['at']}.jsonl"


def tool_env(home, root):
    return dict(T.pip_env(home), HOME=str(root / "tmp"), TMPDIR=str(root / "tmp"), PYTHONDONTWRITEBYTECODE="1", **T.TF_ENV)


def home_socket(root):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(2)
    s.connect(str(root / "state" / "shadow.sock"))
    return s


def run_shadow(home, root, isolated=None, connect=None, run=subprocess.run):
    """In the unit, after run_op verified the release: the gate again, isolation, then the pinned shadow client."""
    import tinyrover_station as S
    env = T.read_json(root / "state" / "env.json")
    if not isinstance(env, dict) or not isinstance(env.get("env_id"), str):
        raise T.Stop("not_provisioned")
    reason = S.station_gate(root, T.run_key(env["env_id"], str(env.get("snapshot"))))
    if reason:
        raise T.Stop(reason)
    if not (isolated or T.isolated)():
        raise T.Stop("network_isolation_unavailable")
    request = T.read_json(root / "state" / "shadow.json")
    log = shadow_log(root, request)
    bundle = root / "state" / "shadow-ready" / request["job"]
    if not bundle.is_dir():
        raise T.Stop("shadow_bundle_missing")
    python, host = S.runtime(root, env)
    server = forwarder(connect or (lambda: home_socket(root)))
    try:
        with open(log, "xb") as out:
            result = run([str(python), "-B", "-s", "-E", str(host / "donkey_shadow.py"), str(bundle), "--console",
                          f"http://127.0.0.1:{server.server_address[1]}", "--seconds", str(SHADOW_SECONDS)],
                         stdin=subprocess.DEVNULL, stdout=out, cwd=str(root / "tmp"), env=tool_env(home, root))
    finally:
        server.shutdown()
        server.server_close()
    return result.returncode


def shadow_summary(path, job):
    """{predictions, p95, age, clean} of a finished run, or None. The queue checks the same log again on approval."""
    try:
        rows = [json.loads(x) for x in Path(path).read_bytes().splitlines() if x.strip()]
        last = rows[-1]
        if rows[0].get("status") != "started" or last.get("status") != "summary" or last.get("job") != job:
            return None
        return {"predictions": last["predictions"], "p95": last["inference_p95_ms"],
                "age": last["frame_age_upper_p95_ms"],
                "clean": bool(last["predictions"]) and last["stalls"] == last["recoveries"]
                and not last["stream_stalled_at_end"]}
    except (OSError, ValueError, KeyError, IndexError, AttributeError):
        return None


# ---------------------------------------------------------------- what the queue says (read only)

def ledger(root):
    """{finished, last, review} from the queue's own database; None before the watcher made it."""
    path = Path(root) / "state" / "training.sqlite"
    if not path.is_file():
        return None
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        rows = [(job, json.loads(receipt)) for job, receipt in db.execute(
            "SELECT id, receipt FROM visual_jobs WHERE receipt IS NOT NULL ORDER BY seq")]
        jobs = [(job, r["decision"]) for job, r in rows if r.get("decision") in DECISIONS]
        out = {"finished": len(jobs), "last": None, "review": None}
        if jobs:
            job, decision = jobs[-1]
            report = json.loads(db.execute(
                "SELECT body FROM visual_artifacts WHERE job=? AND name='report.json'", (job,)).fetchone()[0])
            out["last"] = {"job": job, "decision": decision, "missed": report["results"]["donkey_cnn"]["missed_stop"]}
            for role in ("old", "new"):
                table = report["by_route"][role]
                out["last"][role] = {"now": table["donkey_cnn"]["correct"], "n": table["donkey_cnn"]["n"],
                                     "best": max(v["correct"] for k, v in table.items() if k != "donkey_cnn")}
        row = db.execute("SELECT job FROM visual_shadow_reviews ORDER BY seq DESC LIMIT 1").fetchone()
        out["review"] = row[0] if row else None
        return out


def space(root):
    """What tinyrover_keep measured last: {"use": {class: [rounds, bytes]}, "passes": n|None}; {} before its first pass."""
    found = T.read_json(Path(root) / "state" / "keep.json")
    return found if isinstance(found, dict) and isinstance(found.get("use"), dict) else {}


def forget(root):
    """Take the clips of a deleted place out of the record once their folders are gone (tinyrover_keep, in STATION)."""
    book = load(root)
    captures = Path(root) / "captures"
    gone = [c for c in book["clips"] if c["state"] == "discard" and not os.path.lexists(captures / c["episode"])
            and not os.path.lexists(captures / ".trash" / c["episode"])]
    if gone:
        book["clips"] = [c for c in book["clips"] if c not in gone]
        T.private_write(record_path(root), book)


def model_rounds(root):
    """The rounds the current model was trained on: the approved one's, else the newest that passed. Empty: no model."""
    path = Path(root) / "state" / "training.sqlite"
    if not path.is_file():
        return set()
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        row = db.execute("SELECT job FROM visual_shadow_reviews ORDER BY seq DESC LIMIT 1").fetchone()
        found = row and row[0] and db.execute("SELECT manifest FROM visual_jobs WHERE id=?", (row[0],)).fetchone()
        if not found:
            found = next((m for m in db.execute("SELECT manifest, receipt FROM visual_jobs WHERE receipt IS NOT NULL "
                                                "ORDER BY seq DESC") if json.loads(m[1]).get("decision") == "improved"), None)
        return {r["episode"] for r in json.loads(found[0])["records"]} if found else set()


def full(root):
    """True when the clips that are kept for ever have reached their limit: no new ones then."""
    from tinyrover_keep import CAPS
    return (space(root).get("use", {}).get("accepted") or [0, 0])[1] >= CAPS["accepted"]


# ---------------------------------------------------------------- the worker behind the page

class Learner:
    """One thread does everything slow; `view` is replaced as a whole, so the screen only ever reads."""

    def __init__(self, home, *, store=None, get=None, post=console_post, run=subprocess.run, now=time.time,
                 mono=time.monotonic, sleep=time.sleep, talking=None, threads=True):
        import tinyrover_station as S
        self.S, self.home = S, Path(home)
        self.store = store or (lambda: T.store(self.home))
        self.get, self.post, self.run = get or S.console_get, post, run
        self.now, self.mono, self.sleep, self.talking, self.threads = now, mono, sleep, talking, threads
        self.jobs, self.thread, self.open, self.lock = queue.Queue(), None, False, threading.Lock()
        self.view = {"phase": "loading"}
        self.clip = None        # {action, stage: ready|push|save, until} while a clip runs
        self.busy = None        # the command that is waiting or running
        self.last = None        # (ok, action, word) of the last command
        self.ledger, self.ledger_at = None, 0.0
        self.relay, self.summary = None, (None, None)
        self.sizes, self.want_places = {}, False       # the list of places is made only while it is on screen

    # ---- thread

    def enter(self):
        self.open = True
        self.wake()

    def leave(self):
        self.open = False       # a clip that is running still finishes and is saved

    def wake(self):
        with self.lock:
            if self.threads and (self.thread is None or not self.thread.is_alive()):
                self.thread = threading.Thread(target=self.loop, daemon=True, name="tinyrover-learn")
                self.thread.start()

    def ask(self, name, *args):
        """Queue one command from a local tap; False while another one waits or runs."""
        if self.busy:
            return False
        self.busy = name
        self.jobs.put((name, args))
        self.wake()
        return True

    def loop(self):
        while True:
            try:
                name, args = self.jobs.get(timeout=0.5)
            except queue.Empty:
                with self.lock:
                    if not self.open and self.relay is None and self.jobs.empty():
                        self.thread = None
                        return
            else:
                self.command(name, *args)
            self.refresh()

    def command(self, name, *args):
        action = args[0] if name == "record" else None
        try:
            with STATION:
                said = (True, action, getattr(self, "do_" + name)(*args))
        except (Repeat, T.Stop) as exc:
            said = (False, action, exc.args[0])
        except Exception as exc:  # noqa: BLE001 - one category word on screen, the page goes on
            said = (False, action, "failed")
            print(f"DECKAI_TINYROVER_LEARN failed={T.token(name, 16)}:{T.token(type(exc).__name__)}", flush=True)
        self.last, self.busy, self.clip, self.ledger_at = said, None, None, 0.0
        print(f"DECKAI_TINYROVER_LEARN op={T.token(name, 16)} action={action or 'none'} ok={int(said[0])} "
              f"said={T.token(said[2], 40)}", flush=True)

    # ---- the station

    def state(self):
        """The station's /state; Repeat("talk") or Repeat("link") when it does not answer."""
        ui = self.S.read_ui_token(self.store())
        try:
            if ui is None:
                raise OSError("no console token")
            return json.loads(self.get("/state", ui)[1])
        except (OSError, ValueError):
            pass
        talking = self.talking
        if talking is None:
            from lan_api import talk_active as talking
        raise Repeat("talk" if talking() else "link")

    def ask_station(self, path, body=b""):
        ui = self.S.read_ui_token(self.store())
        try:
            if ui is None:
                raise OSError("no console token")
            return self.post(path, ui, body)
        except OSError:
            raise Repeat("link") from None

    @staticmethod
    def identity(state):
        frame = state.get("frame") or {}
        return frame.get("epoch"), frame.get("session")

    def switch(self, split, group, wait=8.0):
        """FINISH the running round and open the next as split/group; the name of the round the station sealed."""
        before = self.state()
        if not before.get("capture"):
            raise Repeat("link")
        target, old = {"split": split, "group": group}, before.get("completed_capture")
        status, _body = self.ask_station(f"/input?a=FINISH&next_split={split}&next_group={group}")
        if status != 200:
            raise Repeat("link" if status == 409 else "seal")
        end = self.mono() + wait
        while self.mono() < end:
            self.sleep(0.1)
            state = self.state()
            if not state.get("capture"):
                raise Repeat("link")
            if state.get("completed_capture") not in (None, old) and state["capture"] == target \
                    and not state.get("finishing"):
                return state["completed_capture"]
        raise Repeat("seal")

    def context(self, root):
        """The one capture context, once the running station was started with it; Repeat("context_wait") before."""
        path = root / "state" / "capture-context.json"
        context, station = T.read_json(path), T.read_json(root / "state" / "station.json") or {}
        if not isinstance(context, dict) or context.get("purpose") not in ("demo", "correction") \
                or not all(isinstance(context.get(k), str) and context[k] for k in ("profile", "task")):
            raise Repeat("context")
        if str(path) not in (station.get("argv") or []):
            raise Repeat("context_wait")    # it is read at a station start only; the next sync restarts the station
        return context

    # ---- progress

    def save(self, root, book):
        T.private_write(record_path(root), book)

    def settle(self, root, book):
        """Decide every half-made label change from what the station really has on disk."""
        for clip in [c for c in book["clips"] if c["state"] in ("saving", "undoing")]:
            labels = T.read_json(root / "captures" / clip["episode"] / "labels.json") or {}
            if clip["state"] == "undoing":
                clip["state"] = "saved" if labels else "undone"
            elif digest(T.canon(labels)) == clip["sha"]:
                clip["state"] = "saved"
            else:
                book["clips"].remove(clip)
        self.spare(root, book)
        self.close_route(book)
        self.save(root, book)
        return book

    def spare(self, root, book):
        """Name the rounds that an unfinished or refused clip left in its route, so that they can be told from
        accepted ones. Only rounds made since that clip began, by their own run.json."""
        trying, book["trying"] = book["trying"], None
        if not trying:
            return
        named = {c["episode"] for c in book["clips"]} | {e["episode"] for e in book["extra"]}
        for start, _connection, path in R.runs(root):
            name = os.path.basename(path)
            if start * 1e9 < trying["since"]:
                break
            run = T.read_json(Path(path) / "run.json") or {}
            if name not in named and (run.get("split"), run.get("group")) == (trying["split"], trying["group"]):
                book["extra"].append({"kind": "repeat", "episode": name, "split": run["split"], "group": run["group"]})

    def close_route(self, book):
        """A complete route closes; a complete pass gets its finish time, and loses it when a clip is undone."""
        slot = current(book)
        if book["open"] != slot:
            book["open"] = None
        book["finished"] = None if slot is not None else book["finished"] or int(self.now())

    def hold_watcher(self):
        """record.json keeps the sync from starting it; one that still runs is stopped before any label is written."""
        if self.S.is_active(self.S.unit_props(self.S.WATCH_UNIT, self.run)):
            self.S.stop_watcher(self.run, "label", timeout=40)
            if self.S.is_active(self.S.unit_props(self.S.WATCH_UNIT, self.run)):
                raise Repeat("busy")

    def undoable(self, book):
        """The newest saved clip of this pass, until training may have started."""
        if book is None or (book["finished"] is not None and not 0 <= self.now() - book["finished"] < GRACE):
            return None
        return next((c for c in reversed(book["clips"]) if c["state"] == "saved" and c["pass"] == book["pass"]), None)

    def post_labels(self, name, before, after):
        status, _body = self.ask_station(f"/review/{name}/labels",
                                         T.canon({"revision": digest(T.canon(before)), "labels": after}))
        if status != 200:
            raise Repeat("seal")

    # ---- commands

    def do_begin(self):
        """Start the next route. The very first time this also writes the capture context, once."""
        root = self.store()
        path = root / "state" / "capture-context.json"
        if not os.path.lexists(path):
            T.private_write(path, CONTEXT)
        book = load(root)
        if book is None:
            book = {"schema": 1, "pass": 1, "jobs_before": (ledger(root) or {"finished": 0})["finished"],
                    "open": None, "finished": None, "device": None, "clips": [], "extra": [], "trying": None}
        book["open"] = current(book)
        if book["open"] is None:
            raise Repeat("busy")
        if full(root):
            raise Repeat("full")
        self.save(root, book)
        self.hold_watcher()
        return "begun"

    def do_again(self):
        """Another pass with two more training routes, after a result."""
        root = self.store()
        book, found = load(root), ledger(root)
        if book is None or hold(root, self.now) or not found or found["finished"] <= book["jobs_before"]:
            raise Repeat("busy")
        book.update({"pass": book["pass"] + 1, "jobs_before": found["finished"], "finished": None, "open": None})
        self.save(root, book)
        self.hold_watcher()
        return "again"

    def do_record(self, action):
        root = self.store()
        book = load(root)
        slot = None if book is None else book["open"]
        if action not in ACTIONS or slot is None or slot != current(book):
            raise Repeat("busy")
        if full(root):
            raise Repeat("full")
        split, group = slots(book["pass"])[slot]
        target = {"split": split, "group": group}
        begun = self.mono()
        self.clip = {"action": action, "stage": "ready", "until": begun + LEAD}
        context, state = self.context(root), self.state()
        while state.get("capture") and state.get("camera") != "live" and self.mono() < begun + LEAD:
            self.sleep(0.1)         # a round that has just begun has no frame yet
            state = self.state()
        if not state.get("capture") or state.get("camera") != "live":
            raise Repeat("link")
        for _ in range(5):          # one missed reading is not a reason yet
            reason = blocked(action, state["frame"])
            if reason is None:
                break
            self.sleep(0.1)
            state = self.state()
        else:
            raise Repeat(reason)
        self.hold_watcher()
        book["trying"] = {"split": split, "group": group, "since": int(self.now() * 1e9) - 10**9}
        self.save(root, book)
        try:
            return self.clip_round(root, book, slot, action, target, begun, context, state)
        except Repeat:
            self.settle(root, load(root))       # names what this clip left behind
            raise

    def clip_round(self, root, book, slot, action, target, begun, context, state):
        split, group = target["split"], target["group"]
        try:
            if state["capture"] != target:
                self.switch(split, group)
            while self.mono() < begun + LEAD:
                self.sleep(0.05)
            state = self.state()
            while not state.get("seq") and self.mono() < begun + LEAD + 2:   # the new round's first frame
                self.sleep(0.05)
                state = self.state()
            identity, low = self.identity(state), state.get("seq")
            self.steady(state, target, identity)
            end = self.mono() + PUSH
            self.clip = {"action": action, "stage": "push", "until": end}
            while self.mono() < end:
                self.sleep(0.1)
                state = self.state()
                self.steady(state, target, identity)
            high = state["seq"]
            self.clip = {"action": action, "stage": "save", "until": end}
            name = self.switch("bench", "bench")
        except Repeat:
            with contextlib.suppress(Repeat):   # still linked: leave the route; this round stays unlabelled
                if (self.state().get("capture") or {}).get("split") not in (None, "bench"):
                    self.switch("bench", "bench")
            raise
        events, device = sealed_round(root, name, split, group, identity, context)
        if book["device"] not in (None, device):
            raise Repeat("other_car")
        picked, why = judge(events, action, low, high)
        if len(picked) < MIN_USABLE:
            raise Repeat(why.most_common(1)[0][0] if why else "frame_gap")
        labels = {str(seq): action for seq in picked}
        clip = {"episode": name, "pass": book["pass"], "slot": slot, "action": action, "n": len(labels),
                "sha": digest(T.canon(labels)), "state": "saving"}
        book["clips"].append(clip)
        book["device"] = device
        self.save(root, book)
        return self.change(root, book, clip, {}, labels, "saved")

    def steady(self, state, target, identity):
        """The same round of the same car session is still being recorded."""
        if state.get("capture") != target or None in identity or self.identity(state) != identity \
                or not state.get("seq"):
            raise Repeat("link")

    def change(self, root, book, clip, before, after, wanted):
        """Post labels for a clip already noted as saving/undoing; what is on disk afterwards decides."""
        failed = None
        try:
            self.post_labels(clip["episode"], before, after)
        except Repeat as exc:
            failed = exc
        self.settle(root, book)
        if clip["state"] != wanted:
            raise failed or Repeat("seal")
        return wanted

    def do_undo(self):
        """Take the last clip back: its labels are emptied, the recording stays."""
        root = self.store()
        book = load(root)
        clip = self.undoable(book)
        if clip is None:
            raise Repeat("busy")
        self.hold_watcher()
        labels = T.read_json(root / "captures" / clip["episode"] / "labels.json") or {}
        clip["state"], book["finished"] = "undoing", None
        self.save(root, book)
        self.change(root, book, clip, labels, {}, "undone")
        if current(book) == clip["slot"] and book["open"] is None:
            book["open"] = clip["slot"]
            self.save(root, book)
        return "undone"

    def places(self, root, book):
        """[{pass, slot, kind, at, clips, size, used, going}] of every place with a kept clip, the oldest first."""
        out, used = {}, model_rounds(root)
        for clip in book["clips"] if book else ():
            if clip["state"] not in ("saved", "discard"):
                continue
            name = clip["episode"]
            if name not in self.sizes:
                with contextlib.suppress(OSError):
                    self.sizes[name] = round(R.run_size(root / "captures" / name)[0])
            place = out.setdefault((clip["pass"], clip["slot"]), {
                "pass": clip["pass"], "slot": clip["slot"], "kind": slots(clip["pass"])[clip["slot"]][0],
                "at": int(name.split("-")[0]) // 10**9, "clips": 0, "size": 0, "used": False, "going": False})
            place["clips"] += 1
            place["size"] += self.sizes.get(name, 0)
            place["used"] = place["used"] or name in used
            place["going"] = place["going"] or clip["state"] == "discard"
        return sorted(out.values(), key=lambda p: p["at"])

    def do_delete(self, place):
        """The owner's own choice, after two taps: one training place. The only evaluation set can never go."""
        from tinyrover_keep import references, soon, Busy
        root = self.store()
        book = load(root)
        number, slot = place
        if book is None or not 1 <= number <= book["pass"] or not 0 <= slot < len(slots(number)):
            raise Repeat("busy")
        if slots(number)[slot][0] != "train":
            raise Repeat("exam_stays")
        try:
            waits = references(root)[2]
        except Busy:
            raise Repeat("busy") from None
        if waits:
            raise Repeat("in_training")
        if number == book["pass"] and book["finished"] is None:
            raise Repeat("unfinished")      # this pass is still being recorded: undo is the way back
        clips = [c for c in book["clips"] if (c["pass"], c["slot"]) == (number, slot) and c["state"] == "saved"]
        if not clips:
            raise Repeat("busy")
        others = {(c["pass"], c["slot"]) for c in book["clips"] if c["state"] == "saved"
                  and slots(c["pass"])[c["slot"]][0] == "train"} - {(number, slot)}
        if len(others) < 2:
            raise Repeat("two_stay")        # the queue trains on at least two: with fewer it would wait for ever
        for clip in clips:
            clip["state"] = "discard"
        self.save(root, book)       # from here on tinyrover_keep finishes it, also after a restart
        self.hold_watcher()
        soon()
        return "deleting"

    def ready_job(self, root, found):
        """The newest result, when it passed the queue's evaluation and the Deck's own check, and is staged."""
        import tinyrover_pipeline
        last = found and found["last"]
        return last["job"] if last and last["decision"] == "improved" \
            and (root / "state" / "shadow-ready" / last["job"]).is_dir() \
            and tinyrover_pipeline.verdict(root, last["job"])["ok"] else None

    def do_shadow(self):
        root = self.store()
        job, launch = self.ready_job(root, ledger(root)), self.S._READY.get("launch")
        if job is None or launch is None or self.S.is_active(self.S.unit_props(SHADOW_UNIT, self.run)):
            raise Repeat("busy")
        if self.state().get("camera") != "live":
            raise Repeat("link")
        reason = self.S.runtime_gate(self.home, root)
        if reason:
            raise Repeat("talk" if reason == "talk_active" else "gate")
        self.stop_relay()
        T.private_write(root / "state" / "shadow.json", {"job": job, "at": int(self.now())})
        self.switch("bench", SHADOW_GROUP)
        self.relay = relay(root, self.get)
        try:
            self.run(shadow_command(*launch, root, sys.executable), check=True, timeout=30, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            self.end_shadow(root, None)
            raise Repeat("failed") from None
        return "shadow"

    def end_shadow(self, root, job):
        """After the unit ended: stop answering, go back to the ordinary bench round and note which round this was."""
        self.stop_relay()
        with contextlib.suppress(Repeat):
            if self.state().get("capture") == {"split": "bench", "group": SHADOW_GROUP}:
                name = self.switch("bench", "bench")
                book = load(root)
                if job and book is not None:
                    book["extra"].append({"kind": "shadow", "episode": name, "job": job})
                    self.save(root, book)

    def stop_relay(self):
        server, self.relay = self.relay, None
        if server is not None:
            server.shutdown()
            server.server_close()

    def ask_queue(self, root, *args):
        """The pinned queue command that records a review. It never changes what may drive the car."""
        python, host = self.S.runtime(root, T.read_json(root / "state" / "env.json"))
        self.run([str(python), "-B", "-s", "-E", str(host / "donkey_queue.py"), "--db",
                  str(root / "state" / "training.sqlite"), *map(str, args)], check=True, timeout=120,
                 cwd=str(root / "state"), env=tool_env(self.home, root), stdin=subprocess.DEVNULL,
                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def do_approve(self, job):
        root = self.store()
        if job is None or job != self.ready_job(root, ledger(root)) or self.shadow_view(root, job)["state"] != "clean":
            raise Repeat("busy")
        self.ask_queue(root, "approve-shadow", root / "state" / "shadow-ready" / job, "--log",
                       shadow_log(root, T.read_json(root / "state" / "shadow.json")))
        if ledger(root)["review"] != job:
            raise Repeat("failed")
        return "approved"

    def do_diag(self):
        """The owner's tap: the still read and the diagnostic shadow run again (tinyrover_shadow_order), through the
        same gates as the signed order. Read only: GET /, /state and /image; no receipt, the logs are the record."""
        try:
            import tinyrover_shadow_order as O
        except ImportError:
            raise Repeat("busy") from None
        if O.RUNNING.locked():
            raise Repeat("diag_running")
        launch = self.S._READY.get("launch")
        if launch is None:
            raise Repeat("busy")
        runner = O.ShadowDiag(self.home, launch[0], launch[1], lambda text: print(text, flush=True), run=self.run,
                              get=self.get, root=self.store())
        why = runner.reason()
        if why == "talk_active":
            raise Repeat("talk")
        if why in ("drive_not_off", "remote_drive_unproven"):
            raise Repeat("diag_unsafe")
        if why in ("console_unavailable", "no_console_token") or (why or "").startswith("camera_"):
            raise Repeat("link")
        if why:
            raise Repeat("gate")
        if not O.start_rerun(runner):
            raise Repeat("diag_running")
        return "diag_started"

    def do_rollback(self, job):
        root = self.store()
        if job is None or (ledger(root) or {}).get("review") != job:
            raise Repeat("busy")
        self.ask_queue(root, "rollback-shadow")
        if ledger(root)["review"] == job:
            raise Repeat("failed")
        return "rolled_back"

    # ---- what the page shows

    def shadow_view(self, root, job):
        """{state: none|running|clean|unclean, ...} of the newest shadow run of this job."""
        request = T.read_json(root / "state" / "shadow.json")
        if job is None or not isinstance(request, dict) or request.get("job") != job:
            return {"state": "none"}
        if self.S.is_active(self.S.unit_props(SHADOW_UNIT, self.run)):
            return {"state": "running", "left": max(0, SHADOW_SECONDS + 30 - (int(self.now()) - request["at"]))}
        path = shadow_log(root, request)
        stamp = (str(path), path.stat().st_size if path.is_file() else None)
        if self.summary[0] != stamp:
            self.summary = (stamp, shadow_summary(path, job))
        found = self.summary[1]
        return dict(found or {}, state="clean" if found and found["clean"] else "unclean")

    def refresh(self):
        try:
            with STATION:
                self.view = self.look()
        except T.Stop as exc:
            self.view = {"phase": "unavailable", "why": exc.args[0]}
        except Exception as exc:  # noqa: BLE001 - the page says so and tries again
            self.view = {"phase": "unavailable", "why": T.token(type(exc).__name__)}

    def look(self):
        root = self.store()
        book = load(root)
        if book is not None and (book["trying"] or any(c["state"] in ("saving", "undoing") for c in book["clips"])):
            self.settle(root, book)     # Home stopped in the middle of a label change
        if self.mono() >= self.ledger_at:
            with contextlib.suppress(sqlite3.Error):    # the queue is writing: keep the last answer
                self.ledger = ledger(root)
                self.ledger_at = self.mono() + 3
        found = self.ledger
        view = {"space": space(root), "free": shutil.disk_usage(root).free, "undo": self.undoable(book) is not None,
                "review": found and found["review"]}
        if self.want_places:
            with contextlib.suppress(sqlite3.Error):
                view["places"] = self.places(root, book)
        slot = 0 if book is None else current(book)
        if slot is not None:
            number = 1 if book is None else book["pass"]
            view.update(phase="record", number=number, slot=slot, slots=len(slots(number)), kind=slots(number)[slot][0],
                        open=book is not None and book["open"] == slot,
                        done=sorted(done(book, slot)) if book else [])
            if view["open"]:
                view.update(self.link(root))
        elif found and found["finished"] > book["jobs_before"]:
            job = self.ready_job(root, found)
            view.update(phase="result", last=found["last"], ready=job, shadow=self.shadow_view(root, job))
            if self.relay is not None and view["shadow"]["state"] != "running":
                self.end_shadow(root, job)
        else:
            view.update(phase="training", why=self.training(root, book))
        return view

    def link(self, root):
        """{link: ok|<why>, blocked: {action: why}} for the direction buttons."""
        try:
            self.context(root)
            state = self.state()
            if not state.get("capture") or state.get("camera") != "live" or "front" not in state["frame"]:
                raise Repeat("link")
        except Repeat as exc:
            space = exc.args[0] == "link" and self.S._READY.get("reason") == "not_enough_space"
            return {"link": "space" if space else exc.args[0], "blocked": {}}
        return {"link": "ok", "blocked": {a: why for a in ACTIONS if (why := blocked(a, state["frame"]))}}

    def training(self, root, book):
        """undo|power|talk|waiting|refused|running while there is no result yet."""
        reason = hold(root, self.now) or self.S._READY.get("watch")
        if reason:
            return {"recording_undo": "undo", "external_power_required": "power",
                    "talk_active": "talk"}.get(reason, "waiting")
        if self.now() - book["finished"] < GRACE + 120:     # the watcher starts, then looks every ten seconds
            return "running"
        try:
            text = self.run(["/usr/bin/journalctl", "--user", "-u", self.S.WATCH_UNIT, "-n", "5", "-o", "cat",
                             "--no-pager"], capture_output=True, text=True, timeout=4, stdin=subprocess.DEVNULL).stdout
            said = [json.loads(x) for x in str(text).splitlines() if x.startswith("{")]
        except (OSError, ValueError, subprocess.SubprocessError):
            said = []
        return "refused" if said and said[-1].get("status") in REFUSED else "running"
