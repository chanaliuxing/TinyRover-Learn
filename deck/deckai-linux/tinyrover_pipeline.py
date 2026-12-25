"""TinyRover training pipeline on the Deck: human-only intake, deduplication, the Deck's own evaluation check, and
the automatic shadow run. A person approves or rolls back; nothing here ever replaces a model.

Spec: docs/tinyrover-deck-standalone.md section 23. The pinned queue (`donkey_queue.py watch`) still finds new data,
trains old and new data mixed (first generation from scratch, later ones LoRA on the previous passing candidate),
compares, keeps the previous candidate on a tie or a failure and resumes after an interruption. This module only
decides *what the queue may see* and *what the page may offer*:

- intake(root): the watcher reads `state/intake/data`, never `captures/`. A round enters that view only when the
  Deck's own record of the owner's taps (`state/record.json`, written by tinyrover_learn) names it as a saved clip
  and its `labels.json` is exactly what that tap saved (same digest, count and direction) on the recorded route.
  Labels anywhere else (another writer of labels.json, station LABEL events, a model's own predictions, a car
  command) never count: such rounds are refused, and the view's copy carries only the tap's labels. Every frame is
  used at most once, by its JPEG sha256 across all rounds; evaluation rounds are taken first, so a training copy of
  an exam frame is dropped and the exam stays clean. Pictures are hard links (no extra space); each round is built
  in `.build-*` and renamed in, its DONE written last, so an interruption leaves nothing half visible and the next
  call finishes the job. Refused and duplicate counts: `state/intake/summary.json` and one DECKAI_TINYROVER_INTAKE
  line when they change.
- verdict(root, job): the Deck's own reading of a finished job's report, separate from the queue's `verdict` code:
  on the new routes the candidate beats each baseline (the rule, softmax and the previous candidate when there is
  one) with no direction worse and no missed stop; on every old route it is never worse than any of them; and every
  record it was trained and examined on is a human label in the current view. tinyrover_learn offers Try it and
  Approve only when this passes too.
- tick(home): every minute, a verified, staged candidate that has no shadow run yet gets one (tinyrover_learn's
  own read-only shadow: no network, GET only, `--no-remote-drive` unchanged). At most one attempt per job every
  ten minutes; it waits like the page does for Talk, the car's link and the gates.

Human driving (manual-drive build only, docs/tinyrover-manual-drive.md): tinyrover_drive_capture keeps its own store,
state/drive/, label class human_drive, each label the action the station applied to a CoreS3-confirmed hold, timed by
the picture's own capture time. survey() adds those rounds as training rounds of group `drive` (never evaluation),
after the tapped clips, with the same one-use-per-picture rule; nothing else of the tap intake changes.

Approval and roll back stay two local taps on the page (tinyrover_learn.do_approve / do_rollback); they record a
review in the queue and enable no driving. Training CPU is gated as before (tinyrover_station.watch_gate: external
power, Talk idle or parked, the real-temperature hard limit, space; unit Nice=19, CPUQuota=200%, MemoryMax=3G).
"""
import contextlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import threading
import time

import tinyrover_drive_capture as D
import tinyrover_learn as L
import tinyrover_service as T

SCHEMA = 1
LABEL_ROWS = ("label", "cmd", "ack")    # what train.examples() would also read as labels: never copied
COPIED = ("run.json", "context.json")
AUTO_EVERY = 60
AUTO_RETRY = 600
MAX_EVENTS = 64 << 20
_SHOWN = {}
_AUTO = {"at": 0.0, "tried": {}, "learner": None}
_LOCK = threading.Lock()


def _manual():
    try:
        import tinyrover_drive_build
    except ImportError:
        return False
    return tinyrover_drive_build.MANUAL_DRIVE is True


def intake_dir(root):
    return Path(root) / "state" / "intake"


def view(root):
    """The folder the watcher trains from."""
    return intake_dir(root) / "data"


def digest(value):
    return T.sha256(T.canon(value))


def regular(path):
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def read_events(folder):
    path = folder / "events.jsonl"
    if not regular(path) or os.lstat(path).st_size > MAX_EVENTS:
        raise ValueError("events")
    return [json.loads(row) for row in path.read_bytes().splitlines() if row.strip()]


def labelled_elsewhere(folder, events):
    """True when the round carries labels the tap did not give: labels.json, or label/human-command rows."""
    labels = T.read_json(folder / "labels.json")
    return bool(labels) or any(e.get("type") == "label" or e.get("type") == "cmd" and e.get("source") == "human"
                              for e in events)


# ---------------------------------------------------------------- intake

def survey(root, book):
    """({name: plan} of rounds that may be trained on, {name: why} of refused ones, duplicate labels dropped)."""
    captures = Path(root) / "captures"
    saved = {}
    if book is not None:
        for clip in book["clips"]:
            if clip["state"] == "saved":
                saved[clip["episode"]] = clip
    candidates, refused = [], {}
    try:
        entries = sorted(os.scandir(captures), key=lambda e: e.name)
    except FileNotFoundError:
        entries = []
    for entry in entries:
        name = entry.name
        if name.startswith(".") or not entry.is_dir(follow_symlinks=False):
            continue
        folder = captures / name
        if not regular(folder / "DONE"):
            continue
        key = (str(folder), stamp(folder), T.canon(saved.get(name)), book and book["device"])
        found = _ROUNDS.get(str(folder))
        if found is None or found[0] != key:
            found = (key, look_round(folder, saved.get(name), book))
            _ROUNDS[str(folder)] = found
        result = found[1]
        if result is None:
            continue
        if isinstance(result, str):
            refused[name] = result
        else:
            candidates.append((0 if result[0] == "eval" else 1, name, folder, *result))
    for name, (folder, labels, shas) in (D.rounds(root) if _manual() else {}).items():   # human driving, train only
        candidates.append((2, "drive-" + name, folder, "train", D.GROUP, labels, shas))
    seen, plans, dropped = set(), {}, 0
    for _order, name, folder, split, group, labels, shas in sorted(candidates, key=lambda c: (c[0], c[1])):
        kept = {}
        for seq, action in sorted(labels.items(), key=lambda kv: int(kv[0])):
            sha = shas[seq]
            if sha in seen:
                dropped += 1
                continue
            seen.add(sha)
            kept[seq] = action
        if not kept:
            refused[name] = "duplicate"
            continue
        plans[name] = {"folder": folder, "labels": kept, "split": split, "group": group}
    return plans, refused, dropped


_ROUNDS = {}    # {folder: (what it was read from, look_round's answer)}: events are read again only when they change


def stamp(folder):
    out = []
    for name in ("run.json", "labels.json", "events.jsonl", "DONE"):
        try:
            info = os.lstat(folder / name)
            out.append((name, info.st_size, info.st_mtime_ns, info.st_ino))
        except OSError:
            out.append((name, None))
    return tuple(out)


def look_round(folder, clip, book):
    """None (not training data), a refusal word, or (split, group, labels, {seq: frame sha256})."""
    run = T.read_json(folder / "run.json")
    split = run.get("split") if isinstance(run, dict) else None
    if split not in ("train", "eval"):
        return None                     # bench, shadow tests and unreadable rounds are never training data
    try:
        events = read_events(folder)
    except (OSError, ValueError):
        return "unreadable"
    if clip is None:
        return "not_human" if labelled_elsewhere(folder, events) else "unlabelled"
    why = check_clip(folder, run, events, clip, book)
    if why:
        return why
    frames = {e["seq"]: e for e in events if e.get("type") == "frame" and isinstance(e.get("seq"), int)}
    labels = T.read_json(folder / "labels.json")
    return split, run.get("group"), labels, {seq: frames[int(seq)]["sha256"] for seq in labels}


def check_clip(folder, run, events, clip, book):
    """None when the round holds exactly what the owner's tap saved, on its route, from the recorded car."""
    labels = T.read_json(folder / "labels.json")
    if not isinstance(labels, dict) or not labels or digest(labels) != clip["sha"] or len(labels) != clip["n"] \
            or any(action != clip["action"] for action in labels.values()):
        return "labels_changed"
    try:
        split, group = L.slots(clip["pass"])[clip["slot"]]
    except IndexError:
        return "route_mismatch"
    if (run.get("split"), run.get("group")) != (split, group):
        return "route_mismatch"
    if book["device"] is not None and (run.get("device") or {}).get("device") != book["device"]:
        return "other_car"
    frames = {e["seq"]: e for e in events if e.get("type") == "frame" and isinstance(e.get("seq"), int)}
    for seq in labels:
        frame = frames.get(int(seq)) if str(seq).isdigit() else None
        if frame is None or not isinstance(frame.get("sha256"), str) or not regular(folder / f"{int(seq)}.jpg"):
            return "frame_missing"
    return None


def marker(plan):
    """What a built round was made from: its labels and the source files' size and time (no hashing every pass)."""
    folder, sources = plan["folder"], []
    for name in (*COPIED, "events.jsonl", "DONE"):
        with contextlib.suppress(OSError):
            info = os.lstat(folder / name)
            sources.append([name, info.st_size, info.st_mtime_ns])
    return digest({"labels": plan["labels"], "sources": sources, "schema": SCHEMA})


def build_round(plan, target, link=os.link):
    """One round of the view, in a scratch folder renamed into place; DONE last."""
    folder = plan["folder"]
    scratch = target.parent / f".build-{target.name}"
    shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir(mode=0o700)
    for name in COPIED:
        if regular(folder / name):
            shutil.copyfile(folder / name, scratch / name)
    rows = [e for e in read_events(folder) if e.get("type") not in LABEL_ROWS]
    (scratch / "events.jsonl").write_bytes(b"".join(json.dumps(r, sort_keys=True).encode() + b"\n" for r in rows))
    for row in rows:
        if row.get("type") == "frame" and isinstance(row.get("seq"), int):
            source = folder / f"{row['seq']}.jpg"
            if regular(source):
                try:
                    link(source, scratch / source.name)
                except OSError:
                    shutil.copyfile(source, scratch / source.name)
    (scratch / "labels.json").write_bytes(T.canon(plan["labels"]))
    (scratch / ".intake").write_text(marker(plan))
    (scratch / "DONE").touch()
    old = target.parent / f".old-{target.name}"
    if os.path.lexists(target):
        shutil.rmtree(old, ignore_errors=True)
        os.rename(target, old)
    os.rename(scratch, target)
    shutil.rmtree(old, ignore_errors=True)


def intake(root, emit=None, link=os.link):
    """Bring the view up to date. None when the watcher may train from it, else why it must wait."""
    root, emit = Path(root), emit or (lambda text: print(text, flush=True))
    try:
        book = L.load(root)
    except T.Stop as exc:
        return exc.args[0]
    base, data = intake_dir(root), view(root)
    try:
        data.mkdir(mode=0o700, parents=True, exist_ok=True)
        for leftover in [*data.glob(".build-*"), *data.glob(".old-*")]:
            shutil.rmtree(leftover, ignore_errors=True)
        if _manual():
            D.collect(root, emit, link)
        plans, refused, dropped = survey(root, book)
        for entry in os.scandir(data):
            if not entry.name.startswith(".") and entry.name not in plans:
                if entry.is_dir(follow_symlinks=False):
                    shutil.rmtree(entry.path)
                else:
                    os.unlink(entry.path)
        built = 0
        for name, plan in plans.items():
            target = data / name
            if regular(target / "DONE") and (target / ".intake").is_file() \
                    and (target / ".intake").read_text() == marker(plan):
                continue
            build_round(plan, target, link)
            built += 1
    except (OSError, ValueError, KeyError, TypeError) as exc:
        emit(f"DECKAI_TINYROVER_INTAKE failed={T.token(type(exc).__name__)}")
        return "intake_failed"
    counts = {"train": sum(p["split"] == "train" for p in plans.values()),
              "eval": sum(p["split"] == "eval" for p in plans.values())}
    labels = {s: sum(len(p["labels"]) for p in plans.values() if p["split"] == s) for s in ("train", "eval")}
    whys = {}
    for why in refused.values():
        whys[why] = whys.get(why, 0) + 1
    summary = {"schema": SCHEMA, "rounds": counts, "labels": labels, "duplicates": dropped, "refused": refused,
               "fingerprint": digest(sorted((n, p["labels"]) for n, p in plans.items()))}
    before = T.read_json(base / "summary.json") or {}
    if {k: v for k, v in before.items() if k != "at"} != summary:
        T.private_write(base / "summary.json", dict(summary, at=int(time.time())))
    text = (f"DECKAI_TINYROVER_INTAKE rounds={counts['train']}/{counts['eval']} labels={labels['train']}/"
            f"{labels['eval']} duplicates={dropped} refused=" +
            (",".join(f"{k}:{v}" for k, v in sorted(whys.items())) or "none") + f" built={built}")
    key = text.rsplit(" built=", 1)[0]
    if _SHOWN.get(str(root)) != key:
        _SHOWN[str(root)] = key
        emit(text[:190])
    return None


def human_set(root):
    """{(episode, seq, action, sha256)} of every label in the view."""
    out = set()
    data = view(root)
    with contextlib.suppress(FileNotFoundError):
        for entry in os.scandir(data):
            folder = data / entry.name
            if entry.name.startswith(".") or not regular(folder / "DONE"):
                continue
            labels = T.read_json(folder / "labels.json") or {}
            frames = {e["seq"]: e for e in read_events(folder) if e.get("type") == "frame"}
            out.update((entry.name, int(s), a, frames[int(s)]["sha256"]) for s, a in labels.items()
                       if int(s) in frames)
    return out


# ---------------------------------------------------------------- the Deck's own evaluation check

def judge_report(report, manifest):
    """None when the candidate is better on the new routes and nowhere worse on the old ones, else why not."""
    routes = manifest.get("routes") or {}
    by_route = report.get("by_route") or {}
    if not routes.get("old") or not routes.get("new") or set(by_route) != {"old", "new"}:
        return "no_route_plan"
    needed = {"donkey_cnn", "apriltag_rule", "softmax"} | ({"prior_donkey"} if manifest.get("reference") else set())
    if set(report.get("results") or {}) != needed:
        return "baselines_missing"
    if report["results"]["donkey_cnn"]["missed_stop"]:
        return "missed_stop"
    new = by_route["new"]
    if set(new) != needed:
        return "baselines_missing"
    cnn, others = new["donkey_cnn"], [v for k, v in new.items() if k != "donkey_cnn"]
    if not cnn["n"]:
        return "new_route_empty"
    if cnn["missed_stop"]:
        return "missed_stop"
    if any(cnn["correct"] <= other["correct"] for other in others):
        return "not_better_on_new"
    if any(cnn["by_action"][a] < other["by_action"][a] for other in others for a in L.ACTIONS):
        return "direction_worse_on_new"
    old = by_route["old"]
    if set(old) != needed:
        return "baselines_missing"
    for group in routes["old"]:
        mine = old["donkey_cnn"]["by_scene"].get(group, {}).get("correct")
        if mine is None:
            return "old_route_missing"
        if any(mine < v["by_scene"].get(group, {}).get("correct", 0) for k, v in old.items() if k != "donkey_cnn"):
            return "worse_on_old"
    return None


_VERDICTS = {}


def verdict(root, job):
    """{"ok": bool, "why": word} of the Deck's own check of a finished job; cached per job and view."""
    root = Path(root)
    summary = T.read_json(intake_dir(root) / "summary.json") or {}
    key = (str(root), job, summary.get("fingerprint"))
    if key in _VERDICTS:
        return _VERDICTS[key]
    result = {"ok": False, "why": "missing"}
    path = root / "state" / "training.sqlite"
    try:
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            row = db.execute("SELECT manifest, receipt FROM visual_jobs WHERE id=?", (job,)).fetchone()
            art = dict((n, (s, b)) for n, s, b in db.execute(
                "SELECT name, sha256, body FROM visual_artifacts WHERE job=?", (job,)))
        if row and row[1]:
            receipt, manifest = json.loads(row[1]), json.loads(row[0])
            report = json.loads(art["report.json"][1]) if "report.json" in art else None
            if receipt.get("decision") != "improved":
                result = {"ok": False, "why": "queue_" + T.token(receipt.get("decision"), 24)}
            elif report is None or T.sha256(art["report.json"][1]) != art["report.json"][0] \
                    or receipt["artifacts"].get("report.json") != art["report.json"][0] \
                    or report.get("manifest_sha256") != job or T.sha256(row[0]) != job:
                result = {"ok": False, "why": "report_mismatch"}
            else:
                humans = human_set(root)
                foreign = [r for r in manifest["records"] if (r["episode"], r["seq"], r["y"], r["sha"]) not in humans]
                why = "not_human" if foreign else judge_report(report, manifest)
                result = {"ok": why is None, "why": why or "pass"}
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as exc:
        return {"ok": False, "why": "unreadable:" + T.token(type(exc).__name__, 24)}
    _VERDICTS[key] = result
    line = f"DECKAI_TINYROVER_VERDICT job={job[:12]} deck={'pass' if result['ok'] else 'fail:' + result['why']}"
    if _SHOWN.get(("verdict", job)) != line:
        _SHOWN[("verdict", job)] = line
        print(line, flush=True)
    return result


# ---------------------------------------------------------------- the shadow run, by itself

def tick(home, now=time.time, learner=None):
    """Start the read-only shadow run of a verified candidate that has none yet. Never approves anything."""
    if not _LOCK.acquire(blocking=False):
        return None
    try:
        if now() - _AUTO["at"] < AUTO_EVERY:
            return None
        _AUTO["at"] = now()
        root = T.store(home)
        if L.hold(root, now) or L.STATION.locked():
            return None
        learner = learner or _AUTO["learner"] or L.Learner(home)
        _AUTO["learner"] = learner
        if learner.busy or learner.relay is not None:
            return None
        job = learner.ready_job(root, L.ledger(root))
        if job is None or learner.shadow_view(root, job)["state"] != "none":
            return None
        if now() - _AUTO["tried"].get(job, -AUTO_RETRY) < AUTO_RETRY:
            return None
        _AUTO["tried"][job] = now()
        if learner.ask("shadow"):
            print(f"DECKAI_TINYROVER_PIPELINE shadow=auto job={job[:12]}", flush=True)
            return job
        return None
    except (T.Stop, OSError, sqlite3.Error, ValueError, KeyError, TypeError):
        return None
    finally:
        _LOCK.release()
