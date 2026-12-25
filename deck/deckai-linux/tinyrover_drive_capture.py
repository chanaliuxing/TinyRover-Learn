"""Human driving as training data: samples aligned to verified CoreS3 frames, labelled with what the car applied.

Owner requirement 3 (via Codex, 2026-12-24); spec docs/tinyrover-manual-drive.md. Only the manual-drive build's
station (--manual-hold) writes the rows read here, into its ordinary bench rounds:

- `drive_hold` {serial, gesture, arm, action, source}: every HOLD the station sent for a human gesture;
- `ack` {serial, id, rx_us, result}: the CoreS3's answer; `accepted` means Gate.holdWeb began the hold (beginHold);
- `drive_end` / `drive_refused`: why a gesture ended or was refused at the Deck;
- `frame` / `state` rows: the CoreS3's own telemetry, with `id` (Gate.number), `active`, `start`, `end` (ms),
  `why`, `mode`, `arm` and, for frames, `capture_us` (esp_timer, the same clock as msNow() = us / 1000).

A hold counts only when it is a human hold the CoreS3 accepted in WEB_BENCH, its start and end are on the CoreS3's
clock (the `start` and `end` of its rows with that id; `active` says what the car did when the row was SENT, not
when its picture was taken, so it is never used to label a picture), it ended normally (no link loss or fault word on
the CoreS3's first STOP row of that id; released, changed direction, cancel, blur, exit or Talk at the Deck) and no
Deck check refused it. A picture is labelled by its own capture time:

- the hold's action when start < capture < end (a picture taken before the press but delivered during the hold is
  not the hold's: it is dropped), the frame's id is the hold's (Gate.beginHold zeroes action_seq, so action_seq is
  never used) and its arm and mode are the hold's;
- STOP when end < capture <= end + STOP_WINDOW_MS and no later hold had begun when it was sent (same id). A picture
  taken before the end but delivered after it is dropped.

All comparisons are on the CoreS3 clock in ms, modulo 2**32 (msNow() wraps after 49.7 days). Pictures that are not
fresh, follow a gap, or show impact, tilt or a stale IMU are dropped, then at most one every STEP_US per segment.

The samples go to their own store, `state/drive/<round>/` (label class `human_drive`, never mixed into bench clips
or the tapped-direction clips): run.json (split train, group drive), events.jsonl (the round's frame rows only),
labels.json, the labelled pictures as hard links, drive.json (what was made and why the rest was dropped) and DONE
last. tinyrover_pipeline.intake adds these rounds to the training view beside the tapped clips.
"""
import contextlib
import json
import os
from pathlib import Path
import shutil
import stat

import tinyrover_service as T

LABEL_CLASS = "human_drive"
GROUP = "drive"
SCHEMA = 1
STOP_WINDOW_MS = 1000
STEP_US = 300_000                   # = tinyrover_learn.STEP_US: neighbouring frames are near copies
START_SLACK_MS = 50                 # the ack's rx time and the gate's start must agree this well
CAP = 1000 * 1_000_000              # the store's own limit; past it nothing new is made (and the page says so)
MAX_EVENTS = 64 << 20
MOVES = ("F", "B", "L", "R", "FL", "FR", "BL", "BR")
# Gate.why is the gate's latest word when a row is SENT: after REL + STOP the next heartbeat already says "ready", so a
# good end cannot be proven from it. A row that names a fault or a lost link still refuses the hold.
S3_END_BAD = ("link_timeout", "disconnect", "touch_timeout", "impact", "tilt", "imu_stale", "front_close", "rear_close",
              "front_unknown", "rear_unknown", "calibration_hold_lost", "calibration_range_lost", "send_fail")
DECK_END_OK = ("released", "changed", "button", "cancel", "blur", "exit", "talk", "opposite")
MASK = 0xFFFFFFFF


def after(a, b):
    """a - b on the CoreS3's wrapping ms clock, as a signed number."""
    return ((a - b + (1 << 31)) & MASK) - (1 << 31)


def capture_ms(frame):
    return (int(frame["capture_us"]) // 1000) & MASK


def store(root):
    return Path(root) / "state" / "drive"


def regular(path):
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def read_events(folder):
    path = Path(folder) / "events.jsonl"
    if not regular(path) or os.lstat(path).st_size > MAX_EVENTS:
        raise ValueError("events")
    return [json.loads(row) for row in path.read_bytes().splitlines() if row.strip()]


# ---------------------------------------------------------------- holds and labels

def holds(events):
    """([confirmed hold], {why: count} of the others). A hold: gesture, arm, action, id, start, end (CoreS3 ms)."""
    sent = {e["serial"]: e for e in events if e.get("type") == "drive_hold"}
    refused = {e.get("gesture") for e in events if e.get("type") == "drive_refused" and e.get("gesture")}
    ended = {}
    for e in events:
        if e.get("type") == "drive_end":
            ended.setdefault(e.get("gesture"), e.get("why"))
    found, why = {}, {}
    for i, e in enumerate(events):
        if e.get("type") != "ack" or e.get("result") != "accepted" or e.get("serial") not in sent:
            continue
        row = sent[e["serial"]]
        gesture = row.get("gesture")
        if gesture in found:
            continue
        if row.get("source") != "human":
            why["not_human"] = why.get("not_human", 0) + 1
            continue
        found[gesture] = (i, row, e)
    out = []
    for gesture, (i, row, ack) in found.items():
        reason = None
        number = ack.get("id")
        rows = [e for e in events[i + 1:] if e.get("type") in ("frame", "state") and e.get("id") == number]
        moving = next((e for e in rows if e.get("active") == row["action"]), None)
        end = next((e for e in rows if e.get("active") == "STOP"), None)
        if row.get("action") not in MOVES:
            reason = "bad_action"
        elif gesture in refused:
            reason = "refused"
        elif ended.get(gesture) not in DECK_END_OK:
            reason = "deck_end_" + str(ended.get(gesture) or "missing")[:16]
        elif moving is None or moving.get("mode") != "WEB_BENCH" or moving.get("arm") != row.get("arm"):
            reason = "not_applied"
        elif end is None:
            reason = "no_end"
        elif end.get("why") in S3_END_BAD or not isinstance(end.get("end"), int):
            reason = "s3_end_" + str(end.get("why"))[:16]
        elif abs(after(int(moving["start"]) & MASK, (int(ack["rx_us"]) // 1000) & MASK)) > START_SLACK_MS:
            reason = "clock_mismatch"
        if reason:
            why[reason] = why.get(reason, 0) + 1
            continue
        out.append({"gesture": gesture, "arm": row["arm"], "action": row["action"], "id": number,
                    "start": int(moving["start"]) & MASK, "end": int(end["end"]) & MASK})
    return out, why


def usable(frame):
    return (frame.get("fresh") == "fresh" and not frame.get("gap") and frame.get("imu_ok") and not frame.get("hit")
            and not frame.get("tilt") and isinstance(frame.get("sha256"), str)
            and isinstance(frame.get("seq"), int) and isinstance(frame.get("capture_us"), int))


def label(events):
    """({seq: action}, {why: count}) for one round: the confirmed holds' pictures and the STOP after each."""
    confirmed, why = holds(events)
    frames = [e for e in events if e.get("type") == "frame"]
    labels = {}

    def drop(reason):
        why[reason] = why.get(reason, 0) + 1

    for hold in confirmed:
        moving, stopped = [], []
        for f in frames:
            if f.get("id") != hold["id"] or not isinstance(f.get("capture_us"), int):
                continue
            t = capture_ms(f)
            if after(t, hold["start"]) <= 0:
                drop("before_start")            # taken before the press (maybe delivered during the hold)
            elif after(t, hold["end"]) < 0:
                if f.get("mode") != "WEB_BENCH" or f.get("arm") != hold["arm"]:
                    drop("mode_or_arm")
                elif usable(f):
                    moving.append(f)
                else:
                    drop("unusable")
            elif after(t, hold["end"]) == 0:
                drop("at_end")
            elif after(t, hold["end"]) <= STOP_WINDOW_MS:
                if f.get("active") != "STOP" or f.get("mode") not in ("WEB_BENCH", "LOCK"):
                    drop("not_stopped")
                elif usable(f):
                    stopped.append(f)
                else:
                    drop("unusable")
        for group, action in ((moving, hold["action"]), (stopped, "STOP")):
            last = None
            for f in sorted(group, key=lambda f: f["capture_us"]):
                if f["seq"] in labels:
                    if labels[f["seq"]] != action:
                        labels.pop(f["seq"])
                        drop("conflict")
                    continue
                if last is None or f["capture_us"] - last >= STEP_US:
                    labels[f["seq"]] = action
                    last = f["capture_us"]
    return labels, why


# ---------------------------------------------------------------- the store

def size(folder):
    total = 0
    for dirpath, _dirs, files in os.walk(folder):
        for name in files:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(dirpath, name)).st_size
    return total


def drive_round(folder):
    """True when a sealed round was written by a manual-hold station."""
    if not (regular(folder / "DONE") or regular(folder / "DISCONNECTED")):
        return False
    try:
        with open(folder / "events.jsonl", "rb") as f:
            return any(b'"type":"drive_hold"' in line for line in f)
    except OSError:
        return False


def make(root, name, link=os.link):
    """Build state/drive/<name> from captures/<name>. Returns the drive.json record, or None when nothing counts."""
    source = Path(root) / "captures" / name
    run = T.read_json(source / "run.json")
    if not isinstance(run, dict) or run.get("split") != "bench" or not isinstance(run.get("device"), dict):
        return None
    events = read_events(source)
    labels, why = label(events)
    frames = {e["seq"]: e for e in events if e.get("type") == "frame" and isinstance(e.get("seq"), int)}
    labels = {seq: a for seq, a in labels.items() if regular(source / f"{seq}.jpg")}
    record = {"schema": SCHEMA, "label_class": LABEL_CLASS, "source": name, "labels": len(labels),
              "labels_sha": T.sha256(T.canon({str(k): v for k, v in sorted(labels.items())})),
              "actions": {a: sum(v == a for v in labels.values()) for a in sorted(set(labels.values()))},
              "dropped": dict(sorted(why.items()))}
    target = store(root) / name
    scratch = store(root) / f".build-{name}"
    shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir(mode=0o700, parents=True)
    manifest = dict(run, split="train", group=GROUP, label_class=LABEL_CLASS, source_round=name)
    (scratch / "run.json").write_bytes(T.canon(manifest))
    if regular(source / "context.json"):
        shutil.copyfile(source / "context.json", scratch / "context.json")
    (scratch / "events.jsonl").write_bytes(b"".join(T.canon(f) + b"\n" for _s, f in sorted(frames.items())))
    for seq in labels:
        try:
            link(source / f"{seq}.jpg", scratch / f"{seq}.jpg")
        except OSError:
            shutil.copyfile(source / f"{seq}.jpg", scratch / f"{seq}.jpg")
    (scratch / "labels.json").write_bytes(T.canon({str(k): v for k, v in sorted(labels.items())}))
    (scratch / "drive.json").write_bytes(T.canon(record))
    (scratch / "DONE").touch()
    shutil.rmtree(target, ignore_errors=True)
    os.rename(scratch, target)
    return record



def intake(run_dir):
    """One sealed bench round through the human-drive intake (the e2e suite's TINYROVER_DRIVE_INTAKE hook): builds
    state/drive/<round> beside the bench data (never writing into the round or the tap record) and returns the
    labels it stored, {seq: action}."""
    run_dir = Path(run_dir)
    root = run_dir.parent.parent
    if make(root, run_dir.name) is None:
        return {}
    labels = T.read_json(store(root) / run_dir.name / "labels.json")
    return {int(k): v for k, v in (labels or {}).items()}

def collect(root, emit=None, link=os.link):
    """Bring the drive store up to date with the sealed manual-drive rounds. {name: record} of the new ones."""
    root, emit = Path(root), emit or (lambda text: print(text, flush=True))
    base = store(root)
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    for leftover in base.glob(".build-*"):
        shutil.rmtree(leftover, ignore_errors=True)
    made = {}
    try:
        entries = sorted(os.scandir(root / "captures"), key=lambda e: e.name)
    except FileNotFoundError:
        return made
    used = size(base)
    for entry in entries:
        name = entry.name
        if name.startswith(".") or not entry.is_dir(follow_symlinks=False) or regular(base / name / "DONE"):
            continue
        folder = root / "captures" / name
        if not drive_round(folder):
            continue
        if used >= CAP:
            emit(f"DECKAI_TINYROVER_DRIVE full={used // 1_000_000}MB cap={CAP // 1_000_000}MB")
            break
        try:
            record = make(root, name, link)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            emit(f"DECKAI_TINYROVER_DRIVE round={T.token(name, 48)} failed={T.token(type(exc).__name__)}")
            continue
        if record is not None:
            made[name] = record
            used = size(base)
            emit(f"DECKAI_TINYROVER_DRIVE round={T.token(name, 48)} labels={record['labels']} "
                 f"dropped={sum(record['dropped'].values())}"[:190])
    return made


def rounds(root):
    """{name: (folder, labels, {seq: sha256})} of store rounds whose labels are exactly what make() wrote."""
    out = {}
    base = store(root)
    try:
        entries = sorted(os.scandir(base), key=lambda e: e.name)
    except FileNotFoundError:
        return out
    for entry in entries:
        folder = base / entry.name
        if entry.name.startswith(".") or not entry.is_dir(follow_symlinks=False) or not regular(folder / "DONE"):
            continue
        record, run = T.read_json(folder / "drive.json"), T.read_json(folder / "run.json")
        labels = T.read_json(folder / "labels.json")
        if not (isinstance(record, dict) and isinstance(run, dict) and isinstance(labels, dict) and labels):
            continue
        if (record.get("label_class") != LABEL_CLASS or run.get("label_class") != LABEL_CLASS
                or run.get("split") != "train" or run.get("group") != GROUP
                or record.get("labels_sha") != T.sha256(T.canon(labels)) or record.get("labels") != len(labels)
                or any(a not in ("STOP", *MOVES) for a in labels.values())):
            continue
        try:
            frames = {e["seq"]: e for e in read_events(folder) if e.get("type") == "frame"}
        except (OSError, ValueError):
            continue
        if all(str(s).isdigit() and int(s) in frames and regular(folder / f"{int(s)}.jpg") for s in labels):
            out[entry.name] = (folder, labels, {s: frames[int(s)]["sha256"] for s in labels})
    return out
