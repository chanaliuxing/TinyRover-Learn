#!/usr/bin/env python3
"""TinyRover training pipeline, two synthetic rounds on the builder VM: intake -> train -> check -> shadow -> review.

Spec: docs/tinyrover-deck-standalone.md section 23. Runs with the pinned TinyRover venv's Python (TensorFlow, Pillow,
numpy) and a pinned host tree (fec654b + deck-native.patch), on a test-only store under --work:

    <venv>/bin/python tools/tinyrover_pipeline_vm.py --work NEW_DIR --source PINNED_TREE --venv VENV

Nothing here touches a station, a CoreS3, a motor, a unit or the network: the pictures are synthetic stripes (the
upstream software loop's), the rounds are written in the station's sealed layout, and `state/record.json` is what
tinyrover_learn writes for the owner's taps. The pinned queue (`donkey_queue.py watch`) trains for real, from
tinyrover_pipeline's view; the pinned `donkey_shadow.py` reads a loopback fake console; approve and roll back are the
page's own Learner commands. Every step prints `PIPELINE step=<name> ok=<0|1> <facts>`; <work>/pipeline-summary.json
has them all. Exit 0 only when every step passed.

Kills (SIGKILL, no clean-up) at each stage: the intake in the middle of a round, the watcher's process group during
training, the shadow client before its summary, and the approve command at two moments.
"""
import argparse
import contextlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "deckai-linux"))
sys.path.insert(0, str(REPO))

import numpy as np                  # noqa: E402  (the pinned venv)
from PIL import Image               # noqa: E402

import tinyrover_learn as L         # noqa: E402
import tinyrover_pipeline as P      # noqa: E402
import tinyrover_service as T       # noqa: E402
import tinyrover_station as S       # noqa: E402

DEVICE = "SYNTHETIC-DECK-VM"        # not SIM / FIXTURE*: trainable; synthetic by name
EPOCH, SESSION = "5EED5EED5EED5EED", 11
FREQUENCIES = [(0, 1), (1, 0), (1, 1), (0, 2), (2, 0), (2, 1), (1, 2), (2, 2), (1, -1)]   # upstream make_route
WORLD = {"train-a": 1, "train-b": 2, "heldout-old": 3, "heldout-new": 4, "train-2a": 5, "train-2b": 6}
X, Y = np.meshgrid(np.arange(320), np.arange(240))
UI = "0123456789abcdef0123456789abcdef"
STEPS = []


class Fail(RuntimeError):
    pass


def say(step, ok, **facts):
    STEPS.append(dict(step=step, ok=bool(ok), **facts))
    text = " ".join(f"{k}={v}" for k, v in facts.items())
    print(f"PIPELINE step={step} ok={int(bool(ok))} {text}", flush=True)
    if not ok:
        raise Fail(step)


def picture(world, action_index, take, frame):
    kx, ky = FREQUENCIES[action_index]
    noise = np.random.default_rng(100_000 * world + 1000 * action_index + 10 * take + frame).normal(0, 3, X.shape)
    phase = .12 * take + .085 * world
    waves = np.sign(np.cos((kx * X + ky * Y) * np.pi / 12 + phase))
    out = io.BytesIO()
    Image.fromarray(np.clip(125 + 95 * waves + noise, 0, 255).astype(np.uint8)).save(out, "JPEG", quality=94)
    return out.getvalue()


class Store:
    def __init__(self, root, source, venv):
        self.root, self.source, self.venv = root, source, venv
        self.n = 0

    def make(self):
        for d in ("captures", "state/shadow-ready", "logs", "tmp", "models", "env", "src"):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        env, snap = "e" * 64, "f" * 12 + "-" + "f" * 12
        os.symlink(self.venv, self.root / "env" / env)                  # a venv finds its pyvenv.cfg through the link
        (self.root / "src" / snap / T.PACKAGE).parent.mkdir(parents=True)
        os.symlink(self.source / T.PACKAGE, self.root / "src" / snap / T.PACKAGE)
        T.private_write(self.root / "state/env.json", {"env_id": "d" * 64, "env": env, "snapshot": snap})
        T.private_write(self.root / "state/routes.json", S.ROUTES)
        T.private_write(self.root / "state/capture-context.json", L.CONTEXT)
        (self.root / "state/ui-token").write_text(UI)

    @property
    def host(self):
        return S.runtime(self.root, T.read_json(self.root / "state/env.json"))[1]

    @property
    def python(self):
        return S.runtime(self.root, T.read_json(self.root / "state/env.json"))[0]

    # ---- data in the station's layout

    def round(self, split, group, images, labelled, *, run_group=None, labels_file=None):
        """A sealed round; frames 100 ms apart. images[i] is frame i+1. Returns (name, {seq: frame sha})."""
        self.n += 1
        name = f"{1_800_000_000_000_000_000 + self.n * 1000}-{EPOCH}-{SESSION}"
        folder = self.root / "captures" / name
        folder.mkdir()
        rows = []
        for seq, jpeg in enumerate(images, 1):
            ms = 100 * seq
            (folder / f"{seq}.jpg").write_bytes(jpeg)
            rows.append(dict(type="frame", seq=seq, capture_us=1000 * ms, ms=ms, front=[800, ms], rear=[800, ms],
                             sonar=[-1, 0], imu_ok=1, imu=[[ms, 0, 0, 1, 0, 0, 0]], hit=0, tilt=0, fresh="fresh",
                             why="stop", active="STOP", epoch=EPOCH, session=SESSION, sha256=T.sha256(jpeg)))
        rows.append({"type": "capture_end"})
        (folder / "events.jsonl").write_bytes(b"".join(T.canon(r) + b"\n" for r in rows))
        (folder / "run.json").write_bytes(T.canon({"split": split, "group": run_group or group, "created": self.n,
                                                    "device": {"device": DEVICE, "epoch": EPOCH, "session": SESSION}}))
        (folder / "context.json").write_bytes(T.canon(L.CONTEXT))
        if labels_file is not None:
            (folder / "labels.json").write_bytes(T.canon(labels_file))
        (folder / "DONE").touch()
        return name

    def clip(self, book, number, slot, action, takes, *, images=None):
        """One tapped clip, as tinyrover_learn.clip_round leaves it: a round, its labels, its line in the record."""
        split, group = L.slots(number)[slot]
        index = L.ACTIONS.index(action)
        if images is None:
            images = [picture(WORLD[group], index, take, frame) for take in range(takes) for frame in range(3)]
            images += [picture(WORLD[group], index, takes, 10 + f) for f in range(9)]
        seqs = [1 + 3 * k for k in range(takes)]
        name = self.round(split, group, images, seqs)
        labels = {str(s): action for s in seqs}
        (self.root / "captures" / name / "labels.json").write_bytes(T.canon(labels))
        book["clips"].append({"episode": name, "pass": number, "slot": slot, "action": action, "n": len(labels),
                              "sha": T.sha256(T.canon(labels)), "state": "saved"})
        return name

    def book(self):
        return L.load(self.root)

    def save(self, book):
        T.private_write(L.record_path(self.root), book)

    # ---- the pinned queue

    def queue(self, *args):
        out = subprocess.run([str(self.python), "-B", str(self.host / "donkey_queue.py"), "--db",
                              str(self.root / "state/training.sqlite"), *map(str, args)], capture_output=True, text=True,
                             cwd=str(self.root / "state"), env=L.tool_env(self.root, self.root), timeout=300, check=True)
        return json.loads(out.stdout.strip().splitlines()[-1])

    def jobs(self):
        with contextlib.closing(sqlite3.connect(self.root / "state/training.sqlite")) as db:
            return [(j, json.loads(r) if r else None) for j, r in db.execute(
                "SELECT id, receipt FROM visual_jobs ORDER BY seq")]

    def watcher(self, log):
        argv = [str(self.python), "-B", str(self.host / "donkey_queue.py"), "--db", str(self.root / "state/training.sqlite"),
                "watch", "--data", str(P.view(self.root)), "--routes", str(self.root / "state/routes.json"),
                "--scratch", str(self.root / "state"), "--shadow-ready", str(self.root / "state/shadow-ready")]
        return subprocess.Popen(argv, cwd=str(self.root / "state"), env=L.tool_env(self.root, self.root),
                                stdin=subprocess.DEVNULL, stdout=open(log, "ab"), stderr=subprocess.STDOUT,
                                start_new_session=True)       # its own group: a kill takes the trainer too, like a unit

    def review(self):
        return self.queue("shadow-review-status")["job"]


def wait(test, seconds, what, proc=None):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        found = test()
        if found:
            return found
        if proc is not None and proc.poll() is not None:
            raise Fail(f"{what}: watcher ended rc={proc.returncode}")
        time.sleep(0.5)
    raise Fail(f"{what}: timeout")


def kill_group(proc):
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGKILL)
    proc.wait(timeout=30)


def stop_group(proc):
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=60)
    except subprocess.TimeoutExpired:
        kill_group(proc)


def tree(folder):
    return {str(p.relative_to(folder)): T.file_sha256(p) for p in sorted(folder.rglob("*")) if p.is_file()}


# ---------------------------------------------------------------- stages

def stage_intake(store, tag):
    """Kill the intake in the middle of a round; the next call finishes; the view equals a clean build."""
    data = P.view(store.root)
    shutil.rmtree(data, ignore_errors=True)
    code = ("import os, signal, sys; sys.path[:0] = sys.argv[1:3]; import tinyrover_pipeline as P; from pathlib import Path\n"
            "n = [0]\n"
            "def link(a, b):\n"
            "    n[0] += 1\n"
            "    if n[0] == int(sys.argv[4]): os.kill(os.getpid(), signal.SIGKILL)\n"
            "    os.link(a, b)\n"
            "P.intake(Path(sys.argv[3]), link=link)\n")
    killed = subprocess.run([sys.executable, "-c", code, str(REPO / "deckai-linux"), str(REPO), str(store.root), "40"],
                            capture_output=True, timeout=300)
    half = sorted(p.name for p in data.glob(".build-*"))
    visible_without_done = [p.name for p in data.iterdir() if not p.name.startswith(".") and not (p / "DONE").exists()]
    say(f"{tag}.intake_killed", killed.returncode == -signal.SIGKILL and len(half) == 1 and not visible_without_done,
        rc=killed.returncode, half=len(half), half_visible=len(visible_without_done))
    P._ROUNDS.clear()
    reason = P.intake(store.root)
    resumed = tree(data)
    shutil.rmtree(data)
    P._ROUNDS.clear()
    P.intake(store.root)
    summary = T.read_json(P.intake_dir(store.root) / "summary.json")
    refused = {}
    for why in summary["refused"].values():
        refused[why] = refused.get(why, 0) + 1
    say(f"{tag}.intake_resumed", reason is None and resumed == tree(data) and not list(data.glob(".build-*")),
        rounds=f"{summary['rounds']['train']}/{summary['rounds']['eval']}",
        labels=f"{summary['labels']['train']}/{summary['labels']['eval']}", files=len(resumed))
    return summary, refused


def stage_train(store, tag, expect_jobs):
    """Start the watcher, kill its group while it trains, start it again: the same job finishes once."""
    log = store.root / "logs" / f"watch-{tag}.log"
    before = {j for j, _r in store.jobs()} if (store.root / "state/training.sqlite").exists() else set()
    proc = store.watcher(log)
    scratch = store.root / "state"

    def training():
        pending = [(j, r) for j, r in store.jobs() if j not in before and r is None] \
            if (store.root / "state/training.sqlite").exists() else []
        return pending and list(scratch.glob("donkey-candidate-*"))
    wait(training, 600, f"{tag} training start", proc)
    time.sleep(3)
    kill_group(proc)
    pending = [j for j, r in store.jobs() if j not in before]
    say(f"{tag}.train_killed", len(pending) == 1 and dict(store.jobs())[pending[0]] is None, job=pending[0][:12])
    job = pending[0]
    proc = store.watcher(log)
    started = time.monotonic()
    receipt = wait(lambda: dict(store.jobs()).get(job), 1800, f"{tag} training", proc)
    if receipt["decision"] == "improved":
        wait(lambda: (store.root / "state/shadow-ready" / job).is_dir(), 120, f"{tag} staging", proc)
    stop_group(proc)
    new = [j for j, _r in store.jobs() if j not in before]
    say(f"{tag}.train_resumed", new == [job] and len(store.jobs()) == expect_jobs and receipt["status"] == "finished",
        job=job[:12], decision=receipt["decision"], seconds=round(time.monotonic() - started),
        leftovers=len(list(scratch.glob("donkey-candidate-*"))))
    return job, receipt["decision"]


def report_of(store, job):
    with contextlib.closing(sqlite3.connect(store.root / "state/training.sqlite")) as db:
        return json.loads(db.execute("SELECT body FROM visual_artifacts WHERE job=? AND name='report.json'",
                                     (job,)).fetchone()[0])


def scores(report):
    new, old = report["by_route"]["new"], report["by_route"]["old"]
    return ",".join(f"{k}:{new[k]['correct']}/{new[k]['n']}|{old[k]['correct']}/{old[k]['n']}" for k in sorted(new))


class Console(BaseHTTPRequestHandler):
    jpeg, started, alive = b"", 0.0, True

    def log_message(self, *_):
        pass

    def do_GET(self):
        cls = type(self)
        if self.path == "/":
            cls.started = cls.started or time.monotonic()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(f"'X-Station':'{UI}'".encode())
            return
        seq = int((time.monotonic() - cls.started) * 8) + 1
        if self.path == "/state":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"frame": dict(type="frame", epoch=EPOCH, session=SESSION, seq=seq, fresh="fresh",
                                                       age_upper_ns=1_000_000, sha256=T.sha256(cls.jpeg))}).encode())
        elif self.path == "/image":
            self.send_response(200)
            self.send_header("X-Frame", str(seq))
            self.end_headers()
            self.wfile.write(cls.jpeg)
        else:
            self.send_error(404)


def shadow(store, job, jpeg, kill_after=None):
    """The pinned shadow client against a loopback console, into the log the page reads (state/shadow.json)."""
    at = int(time.time() * 1000) % 10**9
    T.private_write(store.root / "state/shadow.json", {"job": job, "at": at})
    log = L.shadow_log(store.root, {"job": job, "at": at})
    Console.jpeg, Console.started = jpeg, 0.0
    with HTTPServer(("127.0.0.1", 0), Console) as server, log.open("wb") as out:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            proc = subprocess.Popen([str(store.python), "-B", str(store.host / "donkey_shadow.py"),
                                     str(store.root / "state/shadow-ready" / job), "--seconds", "6", "--console",
                                     f"http://127.0.0.1:{server.server_port}"], stdout=out, stderr=subprocess.DEVNULL,
                                    env=L.tool_env(store.root, store.root), cwd=str(store.root / "state"))
            if kill_after:
                time.sleep(kill_after)
                proc.kill()
            proc.wait(timeout=120)
        finally:
            server.shutdown()
            thread.join()
    return proc.returncode


def learner_command(store, name, job, kill_after=None):
    """The page's own Learner command in its own process (a Home that dies in the middle)."""
    code = ("import sys, json; sys.path[:0] = sys.argv[1:3]; import tinyrover_learn as L; from pathlib import Path\n"
            "root = Path(sys.argv[3]); page = L.Learner(root, store=lambda: root, threads=False)\n"
            "page.command(sys.argv[4], sys.argv[5]); print(json.dumps(page.last))\n")
    proc = subprocess.Popen([sys.executable, "-c", code, str(REPO / "deckai-linux"), str(REPO), str(store.root), name, job],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
    if kill_after is not None:
        time.sleep(kill_after)
        kill_group(proc)
        return None
    out, _ = proc.communicate(timeout=300)
    lines = [x for x in out.decode().splitlines() if x.startswith("[")]
    return json.loads(lines[-1]) if lines else None


def stage_review(store, tag, job, jpeg, previous):
    """Shadow (one killed run first), then approve (killed twice first) and roll back, all through the page."""
    page = L.Learner(store.root, store=lambda: store.root, threads=False)
    rc = shadow(store, job, jpeg, kill_after=2.0)
    state = page.shadow_view(store.root, job)["state"]
    refused = learner_command(store, "approve", job)
    say(f"{tag}.shadow_killed", rc == -signal.SIGKILL and state == "unclean" and refused == [False, None, "busy"]
        and store.review() == previous, state=state, approve=refused and refused[2])
    rc = shadow(store, job, jpeg)
    view = page.shadow_view(store.root, job)
    say(f"{tag}.shadow_clean", rc == 0 and view["state"] == "clean", predictions=view.get("predictions"),
        p95_ms=view.get("p95"), review=(store.review() or "none")[:12])
    seen = []
    for delay in (0.4, 1.2):
        learner_command(store, "approve", job, kill_after=delay)
        seen.append(store.review())
    said = learner_command(store, "approve", job)
    say(f"{tag}.approve_killed_then_done", all(s in (previous, job) for s in seen) and said == [True, None, "approved"]
        and store.review() == job, after_kills=",".join((s or "none")[:12] for s in seen), review=job[:12])
    said = learner_command(store, "rollback", job)
    back = store.review()
    say(f"{tag}.rollback", said == [True, None, "rolled_back"] and back == previous, review=(back or "none")[:12])
    said = learner_command(store, "approve", job)
    say(f"{tag}.approve_again", said == [True, None, "approved"] and store.review() == job, review=job[:12])


def untouched(store, tag):
    """Nothing the station could drive with: models/ empty, no approval file, no station argv with drive."""
    models = sorted(p.name for p in (store.root / "models").rglob("*"))
    approval = Path.home() / ".config/deckai/tinyrover/drive-approval.json"
    say(f"{tag}.no_replacement", not models and not approval.exists(), models=len(models))


def first_pass(store, takes):
    book = {"schema": 1, "pass": 1, "jobs_before": 0, "open": None, "finished": None, "device": None, "clips": [],
            "extra": [], "trying": None}
    for slot, (split, _group) in enumerate(L.slots(1)):
        for action in L.ACTIONS:
            store.clip(book, 1, slot, action, takes if split == "train" else 3)
    book.update(device=DEVICE, finished=int(time.time()) - L.GRACE - 5)
    store.save(book)
    return book


def second_pass(store, takes, *, wrong=False, extras=True):
    """Two more training places (what "Record 2 more places" starts), plus the cases the intake must refuse."""
    book = store.book()
    book.update(**{"pass": 2, "jobs_before": len(store.jobs()), "finished": None})
    names = {}
    for slot in range(2):
        for i, action in enumerate(L.ACTIONS):
            tapped = L.ACTIONS[(i + 3) % 9] if wrong else action        # wrong: the owner tapped other directions
            group = L.slots(2)[slot][1]
            images = [picture(WORLD[group], i, take, frame) for take in range(takes) for frame in range(3)]
            images += [picture(WORLD[group], i, takes, 10 + f) for f in range(9)]
            names[(slot, action)] = store.clip(book, 2, slot, tapped, takes, images=images)
    if extras:
        captures = store.root / "captures"
        # the same pictures recorded again: a copy of a first-pass training round, tapped again on this pass
        source = next(c for c in book["clips"] if c["pass"] == 1 and c["slot"] == 0 and c["action"] == "F")
        copy = [(captures / source["episode"] / f"{s}.jpg").read_bytes()
                for s in range(1, len(list((captures / source["episode"]).glob("*.jpg"))) + 1)]
        store.clip(book, 2, 0, "F", source["n"], images=copy)
        # an exam picture inside a new training round: that one label goes, the rest stays
        exam = next(c for c in book["clips"] if c["pass"] == 1 and c["slot"] == 3 and c["action"] == "L")
        leak = (captures / exam["episode"] / "1.jpg").read_bytes()
        index = L.ACTIONS.index("L")
        group = L.slots(2)[1][1]
        images = [leak] + [picture(WORLD[group], index, 50, f) for f in range(1, 6)]
        images += [picture(WORLD[group], index, 51, f) for f in range(9)]
        store.clip(book, 2, 1, "L", 2, images=images)
        # labels that no tap gave: a model's own predictions in labels.json, and a station LABEL event
        store.round("train", "train-2a", [picture(9, 1, k, 0) for k in range(12)], [1], labels_file={"1": "F", "4": "F"})
        store.round("train", "train-2b", [picture(9, 2, k, 0) for k in range(12)], [], labels_file=None)
        # a tapped clip whose labels were changed on disk afterwards
        altered = names[(0, "R")]
        path = captures / altered / "labels.json"
        path.write_bytes(T.canon({k: "B" for k in json.loads(path.read_bytes())}))
    book.update(finished=int(time.time()) - L.GRACE - 5)
    store.save(book)
    return book


def waits(store, tag):
    """The watcher waits while a place is incomplete and during the undo time; then the intake decides."""
    book = store.book()
    done = book["finished"]
    book["finished"] = None
    store.save(book)
    recording = L.hold(store.root)
    book["finished"] = int(time.time())
    store.save(book)
    undo = L.hold(store.root)
    book["finished"] = done
    store.save(book)
    say(f"{tag}.waits_while_recording", recording == "recording" and undo == "recording_undo"
        and L.hold(store.root) is None, recording=recording, undo=undo)


def heldout_jpeg(store):
    book = store.book()
    clip = next(c for c in book["clips"] if c["pass"] == 1 and c["slot"] == 3 and c["action"] == "STOP")
    return (store.root / "captures" / clip["episode"] / "1.jpg").read_bytes()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--work", type=Path, required=True)
    p.add_argument("--source", type=Path, required=True, help="pinned TinyRover tree (fec654b + deck-native.patch)")
    p.add_argument("--venv", type=Path, required=True, help="the pinned venv this Python runs from")
    p.add_argument("--takes1", type=int, default=2)
    p.add_argument("--takes2", type=int, default=12)
    a = p.parse_args(argv)
    if a.work.exists():
        sys.exit("refused: --work must be a new folder")
    a.work.mkdir(parents=True)
    os.environ.update(T.TF_ENV)
    store = Store(a.work / "store", a.source.resolve(), a.venv.resolve())
    status = 1
    try:
        store.make()
        # ---- round 1: the first four places
        first_pass(store, a.takes1)
        waits(store, "r1")
        summary, refused = stage_intake(store, "r1")
        say("r1.intake", refused == {} and summary["duplicates"] == 0,
            rounds=f"{summary['rounds']['train']}/{summary['rounds']['eval']}")
        job1, decision = stage_train(store, "r1", 1)
        report = report_of(store, job1)
        check = P.verdict(store.root, job1)
        say("r1.check", decision == "improved" and check["ok"] and report["training"] == "from_scratch",
            queue=decision, deck=check["why"], scores=scores(report))
        untouched(store, "r1")
        say("r1.waits_for_a_person", store.review() is None and (store.root / "state/shadow-ready" / job1).is_dir())
        fork = a.work / "store-worse"
        shutil.copytree(store.root, fork, symlinks=True)
        stage_review(store, "r1", job1, heldout_jpeg(store), None)

        # ---- round 2: two new places, mixed with the old data, plus what must be refused
        second_pass(store, a.takes2)
        waits(store, "r2")
        summary, refused = stage_intake(store, "r2")
        say("r2.intake_refused", refused == {"duplicate": 1, "not_human": 1, "unlabelled": 1, "labels_changed": 1}
            and summary["duplicates"] == a.takes1 + 1, refused=json.dumps(refused, sort_keys=True).replace(" ", ""),
            duplicate_labels=summary["duplicates"])
        job2, decision = stage_train(store, "r2", 2)
        report = report_of(store, job2)
        check = P.verdict(store.root, job2)
        manifest = json.loads(sqlite3.connect(store.root / "state/training.sqlite").execute(
            "SELECT manifest FROM visual_jobs WHERE id=?", (job2,)).fetchone()[0])
        groups = sorted({r["group"] for r in manifest["records"] if r["split"] == "train"})
        say("r2.mixed_old_and_new", groups == ["train-2a", "train-2b", "train-a", "train-b"]
            and manifest["reference"]["job"] == job1 and report["training"] == "lora_folded", groups=",".join(groups))
        say("r2.check", decision == "improved" and check["ok"] and "prior_donkey" in report["results"],
            queue=decision, deck=check["why"], scores=scores(report))
        page = L.Learner(store.root, store=lambda: store.root, threads=False)
        asked = []
        page.ask = lambda name, *args: asked.append(name) or True
        P._AUTO.update(at=0.0, tried={}, learner=None)
        with unittest_patch(T, "store", lambda home: store.root):
            started = P.tick(store.root, learner=page)
        say("r2.shadow_by_itself", started == job2 and asked == ["shadow"] and store.review() == job1,
            asked=",".join(asked), review=job1[:12])
        untouched(store, "r2")
        stage_review(store, "r2", job2, heldout_jpeg(store), job1)

        # ---- the worse candidate: round 1's store, a second pass with wrong taps
        worse = Store(fork, store.source, store.venv)
        worse.n = 10_000
        second_pass(worse, a.takes2, wrong=True, extras=False)
        P.intake(worse.root)
        approved = worse.queue("approve-shadow", worse.root / "state/shadow-ready" / job1, "--log",
                               next((store.root / "logs").glob(f"shadow-{job1[:12]}-*.jsonl")))["job"]
        job3, decision = stage_train(worse, "worse", 2)
        check = P.verdict(worse.root, job3)
        page = L.Learner(worse.root, store=lambda: worse.root, threads=False)
        offered = page.ready_job(worse.root, L.ledger(worse.root))
        say("worse.not_promoted", decision != "improved" and not check["ok"] and offered is None
            and not (worse.root / "state/shadow-ready" / job3).exists() and worse.review() == approved == job1,
            queue=decision, deck=check["why"], scores=scores(report_of(worse, job3)), review=job1[:12])
        status = 0
    except Fail as exc:
        print(f"PIPELINE result=FAIL at={exc}", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"PIPELINE result=FAIL error={type(exc).__name__}: {exc}", flush=True)
        raise
    finally:
        (a.work / "pipeline-summary.json").write_text(json.dumps({"steps": STEPS, "result": "PASS" if not status else "FAIL"},
                                                                 indent=1, sort_keys=True))
    if status == 0:
        print(f"PIPELINE result=PASS steps={len(STEPS)}", flush=True)
    return status


@contextlib.contextmanager
def unittest_patch(module, name, value):
    old = getattr(module, name)
    setattr(module, name, value)
    try:
        yield
    finally:
        setattr(module, name, old)


if __name__ == "__main__":
    sys.exit(main())
