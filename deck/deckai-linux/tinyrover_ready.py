"""Is the car's data good enough to train on? A read-only check for go/no-go on recording; short log lines only.

For SAMPLE seconds after Home has settled, and again every REPEAT, this reads the station's loopback GET /state,
then GET /image once. No POST, no command, no file written, no unit. It applies the pinned training rules
(TinyRover fec654b, host/policy.py `allowed` and `features`, host/train.py `examples`) to every frame it saw:
    a label frame: fresh; IMU present; F-type: front >= 350 mm and no sonar echo under 350 mm; B-type: rear >= 300 mm
                   (a ToF reading counts for 220 ms, a sonar one for 350 ms)
    then 800 ms of consecutive frames with gaps <= 400 ms; for a move every one of them fresh and without
    impact, tilt, IMU loss or a safety stop.
An action is `good` when at least GOOD of the judged frames could carry its label.

/state turns "fresh" into "expired" while a frame waits to be read; the training log keeps the word the frame got on
arrival, so that word is worked out again from ingress_ns (same monotonic clock). Frames that came between two
reads are known from seq; a window with one of them is not judged (`seen` says how many were read).
"""
from collections import Counter
from http.client import HTTPException
import json
import os
import re
import shutil
import statistics
import subprocess
import time

import tinyrover_station as S

FIRST, SAMPLE, POLL, REPEAT = 240, 60, 0.05, 1800   # the overlay's own evidence lines come first
SPACING = 12                    # seconds that a line stays the newest one of this check
GOOD, MIN_WINDOWS = 0.5, 50
TURNS, FORWARD, BACK = ("L", "R"), ("F", "FL", "FR"), ("B", "BL", "BR")
HAZARDS = ("impact", "tilt", "front_close", "rear_close", "link_timeout", "imu_stale", "front_unknown", "rear_unknown")
RUN = re.compile(r"(\d{16,20})-([0-9A-Fa-f]{16}-\d{1,10})")
DAY, MAX_RUNS, NEW_RUNS, TAIL = 86400, 20000, 300, 65536
PICTURE = ("import io, sys; from PIL import Image, ImageStat; "
           "s = ImageStat.Stat(Image.open(io.BytesIO(sys.stdin.buffer.read(65000))).convert('L')); "
           "print(round(s.mean[0]), round(s.stddev[0]))")


# ---------------------------------------------------------------- one frame

def reading(m, name):
    """(mm, age in ms) of a distance sensor, or None when the field is missing or malformed."""
    pair, ms = m.get(name), m.get("ms")
    if not isinstance(pair, list) or [type(v) for v in (*pair, ms)] != [int] * 3:
        return None
    return pair[0], (ms - pair[1]) & 0xFFFFFFFF


def distance(m, name):
    got = reading(m, name)
    return got[0] if got and got[0] > 0 and got[1] < (350 if name == "sonar" else 220) else None


def distance_fault(m, name, least):
    """None, or why this sensor blocks a move: silent (no recent answer at all), no_echo, close."""
    mm, got = distance(m, name), reading(m, name)
    if mm is None:
        return name + ("_silent" if got is None or got[1] >= 220 else "_no_echo")
    return name + "_close" if mm < least else None


def move_fault(m, kind):
    if kind is FORWARD:
        return distance_fault(m, "front", 350) or ("sonar_close" if (distance(m, "sonar") or 9999) < 350 else None)
    return distance_fault(m, "rear", 300) if kind is BACK else None


def arrival_fresh(m, asked):
    """The `fresh` word as the station logged it. `asked`: monotonic ns just before the read."""
    word, age, ingress = m.get("fresh"), m.get("age_upper_ns"), m.get("ingress_ns")
    if word == "expired" and type(age) is int and type(ingress) is int:
        return "fresh" if 0 <= age - max(0, asked - ingress) < S.FRESH_NS else word
    return word


def hazard(m):
    if m["fresh"] != "fresh":
        return "stale"
    if not m.get("imu_ok") or m.get("imu_drop", 0):
        return "imu_lost"
    if m.get("hit") or m.get("tilt"):
        return "impact" if m.get("hit") else "tilt"
    return "safety_stop" if m.get("why") in HAZARDS else None


def judge(frames, i):
    """(STOP fault, move fault) of frame i with the 800 ms after it, or None when the sample cannot tell.
    A None in `frames` is a lost connection."""
    m = last = frames[i]
    seen = [m]
    while last["capture_us"] - m["capture_us"] < 800_000:
        i += 1
        if i == len(frames):
            return None
        f = frames[i]
        if f is None or f["session"] != m["session"]:
            return "link_lost", "link_lost"
        if f["seq"] - last["seq"] - 1 > f.get("gap", 0):
            return None             # came and went between two reads
        if f.get("gap", 0) or not 0 < f["capture_us"] - last["capture_us"] <= 400_000 or len(seen) > 21:
            return "frame_gap", "frame_gap"
        seen.append(f)
        last = f
    own = "stale" if m["fresh"] != "fresh" else None
    if not own and (not m.get("imu_ok") or not m.get("imu") or None in [reading(m, k) for k in ("front", "rear", "sonar")]):
        own = "imu_lost" if not m.get("imu_ok") or not m.get("imu") else "field_missing"
    return own, own or next(filter(None, map(hazard, seen)), None)


# ---------------------------------------------------------------- reading the station

def sample(ui, get, sleep=time.sleep, mono=time.monotonic_ns, seconds=SAMPLE):
    """Every distinct message seen in `seconds`: {"messages", "frames", "split", "word", "seconds"}."""
    out = {"messages": [], "frames": [], "split": None, "word": "station_down", "seconds": seconds}
    end, last = mono() + seconds * 1_000_000_000, None
    while (asked := mono()) < end:
        try:
            state = json.loads(get("/state", ui)[1])
            m = state.get("frame") if isinstance(state, dict) else None
        except (OSError, HTTPException, ValueError):
            state = m = None
        if not isinstance(m, dict) or not m:
            if state is not None:
                if out["word"] != "up":
                    out["word"] = "car_offline"
                if out["frames"] and out["frames"][-1] is not None:
                    out["frames"].append(None)
            sleep(1)
            continue
        out["word"] = "up"
        capture = state.get("capture")
        out["split"] = capture.get("split") if isinstance(capture, dict) else None
        key = (m.get("session"), m.get("ms"), m.get("seq"))
        if key != last:
            last = key
            out["messages"].append(m)
            if m.get("type") == "frame" and type(m.get("seq")) is int and type(m.get("capture_us")) is int:
                gap = m.get("gap")
                out["frames"].append(dict(m, session=m.get("session"), fresh=arrival_fresh(m, asked),
                                          gap=gap if type(gap) is int else 0))
        sleep(POLL)
    return out


def picture(root, ui, get, run=subprocess.run):
    """Mean brightness and contrast of one picture, by the pinned environment's Pillow in a short, low-priority run."""
    try:
        jpeg = get("/image", ui)[1]
        if not jpeg:
            return "picture view=none"
        S.validate_jpeg(jpeg)
        python, _host = S.runtime(root, S.T.read_json(root / "state/env.json"))
        out = run(["/usr/bin/nice", "-n", "19", str(python), "-B", "-s", "-E", "-c", PICTURE], input=jpeg, timeout=20,
                  check=True, cwd=str(root / "tmp"), env={"HOME": str(root / "tmp"), "PATH": "/usr/bin:/bin"},
                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout
        mean, contrast = map(int, out.split())
    except (OSError, HTTPException, ValueError, subprocess.SubprocessError, S.T.Stop):
        return "picture view=not_measured"
    view = "dark" if mean < 40 else "bright" if mean > 225 else "blank" if contrast < 12 else "ok"
    return f"picture mean={mean}/255 contrast={contrast} kb={len(jpeg) / 1000:.1f} view={view}"


# ---------------------------------------------------------------- capture folders: reconnects and space

def runs(root):
    """[(start second, connection, path)] of the capture folders, newest first; names only."""
    found = []
    try:
        with os.scandir(root / "captures") as entries:
            for _n, entry in zip(range(MAX_RUNS), entries):
                name = RUN.fullmatch(entry.name)
                if name and entry.is_dir(follow_symlinks=False):
                    found.append((int(name[1]) / 1e9, name[2], entry.path))
    except OSError:
        pass
    return sorted(found, reverse=True)


def link(found, station, now):
    """The station makes one folder per connection, so new connections since the start are the drops."""
    started = (station or {}).get("started_at") or 0
    since = max(now - 3600, started)
    fresh = len({connection for at, connection, _path in found if since <= at <= now})
    drops = max(0, fresh - (since == started))
    minutes = max(1, (now - since) / 60)
    return f"link drops={drops} in_min={minutes:.0f} per_h={drops * 60 / minutes:.1f}"


def allocated(path):
    info = os.lstat(path)
    return info.st_blocks * 512 if hasattr(info, "st_blocks") else info.st_size


def run_size(path):
    """(bytes, frames, last write) from the event log's size, its first and last seq and three pictures: no folder
    walk. A round that follows a FINISH goes on counting, so its first picture is not 1.jpg."""
    log = os.path.join(path, "events.jsonl")
    end, frames, pictures = os.lstat(log).st_mtime, 0, []
    with open(log, "rb") as f:
        f.seek(max(0, os.fstat(f.fileno()).st_size - TAIL))
        tail = f.read(TAIL).splitlines()
    for text in reversed(tail):
        try:
            row = json.loads(text)
            if row.get("type") == "frame":
                frames = int(row["seq"])
                break
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    first = 1
    with open(log, "rb") as f:
        for text in f.read(TAIL).splitlines():
            try:
                row = json.loads(text)
                if row.get("type") == "frame":
                    first = min(frames, int(row["seq"])) if frames else 1
                    break
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
    last, frames = frames, frames and frames - first + 1
    for seq in {first, (first + last) // 2, last} if frames else ():
        try:
            pictures.append(allocated(os.path.join(path, f"{seq}.jpg")))
        except OSError:
            continue
    return allocated(log) + (frames * statistics.mean(pictures) if pictures else 0), frames, end


def disk(root, found, cache, now):
    """Finished runs are measured once per Home start, NEW_RUNS at most in one check."""
    total = day = frames = done = new = 0
    for start, _connection, path in found:
        size = cache.get(path)
        if size is None:
            if new == NEW_RUNS:
                break               # newest first: the last day is measured before the old ones
            new += 1
            try:
                size = run_size(path)
            except OSError:
                continue
            if now - size[2] > 600:
                cache[path] = size
        done += 1
        total, frames = total + size[0], frames + size[1]
        day += size[0] * min(1, max(0, size[2] - max(start, now - DAY)) / max(1, size[2] - start))
    hours = min(24, max(1, (now - found[-1][0]) / 3600)) if found else 24
    return (f"disk used~{total / 1e9:.1f}GB per_day~{day * 24 / hours / 1e9:.1f}GB pictures~{frames / 1000:.0f}k "
            f"runs={done}/{len(found)} free={shutil.disk_usage(root).free / 1e9:.0f}GB")


# ---------------------------------------------------------------- the lines

def percent(values):
    values = list(values)
    return f"{100 * sum(map(bool, values)) // len(values)}%" if values else "na"


def distances(messages):
    text = "dist"
    for name in ("front", "rear"):
        good = [mm for m in messages if (mm := distance(m, name)) is not None]
        near = f"min={min(good) / 1000:.1f}m med={statistics.median(good) / 1000:.1f}m" if good else "min=na med=na"
        faults = Counter(filter(None, (distance_fault(m, name, 0) for m in messages)))
        text += f" {name}_ok={percent(distance(m, name) is not None for m in messages)} {near}"
        if faults:
            text += " bad=" + faults.most_common(1)[0][0].partition("_")[2]
    return text


def verdict(seen, judged):
    """`judged`: [(frame, STOP fault, move fault)]. Fixed words only."""
    good, blocked = [], []
    for kind in (("STOP",), TURNS, FORWARD, BACK):
        if kind == ("STOP",):
            faults = [stop for _m, stop, _move in judged]
        else:       # the action's own sensor first: it stays the blocker when the stream gets better
            faults = [move_fault(m, kind) or move for m, _stop, move in judged]
        names = ",".join(kind)
        if seen["word"] != "up":
            blocked.append(f"{names}:{seen['word']}")
        elif len(judged) < MIN_WINDOWS:
            blocked.append(f"{names}:too_few_frames")
        elif faults.count(None) >= GOOD * len(faults):
            good.append(names)
        else:
            blocked.append(f"{names}:{Counter(filter(None, faults)).most_common(1)[0][0]}")
    split = seen["split"]
    run = "bench_not_trained" if split == "bench" else split if split in ("train", "eval") else "unknown"
    return f"verdict good={','.join(good) or 'none'} blocked={';'.join(blocked) or 'none'} run={run}"


def report(home, cache, get=S.console_get, run=subprocess.run, now=time.time, sampler=sample):
    try:
        root = S.T.store(home)
    except S.T.Stop:
        return numbered(["verdict good=none blocked=all:no_ssd run=unknown"])
    ui = S.read_ui_token(root)
    seen = sampler(ui, get) if ui else {"messages": [], "frames": [], "split": None, "word": "station_down"}
    messages, frames = seen["messages"], [f for f in seen["frames"] if f]
    judged = [(f, *pair) for i, f in enumerate(seen["frames"]) if f and (pair := judge(seen["frames"], i))]
    found = runs(root)
    links = link(found, S.T.read_json(root / "state/station.json"), now())
    lines = []
    if messages:
        came = sum(max(1, b["seq"] - a["seq"]) if a["session"] == b["session"] else 1
                   for a, b in zip(frames, frames[1:])) + 1
        lines = [distances(messages),
                 f"frames read={len(frames)} fps={came / seen['seconds']:.1f} fresh={percent(f['fresh'] == 'fresh' for f in frames)} "
                 f"windows={len(judged)} pass_move={percent(move is None for _f, _stop, move in judged)} "
                 f"pass_stop={percent(stop is None for _f, stop, _move in judged)} "
                 f"seen={100 * len(frames) // came}%",
                 f"{links} imu_ok={percent(m.get('imu_ok') for m in messages)} "
                 f"imu_drop={percent(m.get('imu_drop') for m in messages)} "
                 f"tilt={percent(m.get('tilt') for m in messages)} impact={percent(m.get('hit') for m in messages)}",
                 picture(root, ui, get, run)]
    else:
        lines = [f"{links} now={seen['word']}"]
    return numbered(lines + [disk(root, found, cache, now()), verdict(seen, judged)])


def numbered(lines):
    return [S.cut(f"DECKAI_TINYROVER_READY {n}/{len(lines)} {text}") for n, text in enumerate(lines, 1)]


def loop(home, log=None, sleep=time.sleep, rounds=None, **kw):
    log, cache = log or (lambda text: print(text, flush=True)), {}
    sleep(FIRST)
    while rounds is None or rounds > 0:
        try:
            lines = report(home, cache, **kw)
        except Exception as exc:  # noqa: BLE001 - Home keeps running whatever this check does
            lines = [f"DECKAI_TINYROVER_READY failed={type(exc).__name__}"[:200]]
        for text in lines:
            log(text)
            sleep(SPACING)
        rounds = None if rounds is None else rounds - 1
        sleep(REPEAT)
