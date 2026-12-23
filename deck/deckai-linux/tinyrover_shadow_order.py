"""The still-telemetry read and the diagnostic shadow run: once per signed nonce, or again from the Learn page.

Owner approval 2026-12-22 (batch 6): it adds nothing to the one Home restart and the one SD write that the batch
install makes anyway. It never restarts the station, never moves the rover and never touches the CoreS3 firmware.

The signed member tinyrover-shadow-diag.json {"nonce": 8-32 hex, "boot": the 12 hex the STATION line shows}, put in
by build_tinyrover_overlay.py --shadow-diag NONCE BOOT, orders it once. Every stage-b package (batch 7 on) carries
this module and shadow-diag/{tinyrover_shadow_diag,tinyrover_still}.py, so the owner can run it again with a tap on
the Learn page (learn_panel "再跑一次影子诊断" -> tinyrover_learn.do_diag -> ShadowDiag.rerun), through the same gates.
The results are read back on that page (latest): nothing is served on the network (the 8788 viewer is gone).

tinyrover_overlay runs `loop` in its own thread after `--serve`:
1. Wait until the installer has kept this release (managed.json), then check the boot: another one is REFUSED.
2. Claim the nonce: <store>/state/stage-b/shadow-diag-<nonce>.json, O_EXCL. A file that is there ends it.
3. Up to 10 min for: the station's runtime gates (Talk idle, safe mode, heat, space), /state camera=live and
   drive=false, the station's own command line with --no-remote-drive. Otherwise GAVE_UP:<reason>.
4. Transient user units (systemd-run --user --wait), the TinyRover env's python, out to <store>/logs (mode 0600):
   tinyrover_still 30 s, then tinyrover_shadow_diag 120 s. Both GET only /, /state and /image.
Every result is short ASCII lines in Home's journal (no frames): STILL, STILL_TOF, STILL_BAD (only with a reading
that was not valid), SHADOW, SHADOW_ACT.
"""
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import threading
import time
import zipfile

import tinyrover_service as T
import tinyrover_station as S
from tinyrover_restart import check_order, sync_dir

MEMBER = "tinyrover-shadow-diag.json"
FOLDER = "shadow-diag/"
SCRIPTS = ("tinyrover_shadow_diag.py", "tinyrover_still.py")
DIAG_UNIT = T.UNIT_PREFIX + "diag.service"     # the prefix: Talk starting stops it, like the station
LABEL = "diagnostic weights - not a real-car model"
STILL_SECONDS, SHADOW_SECONDS = 30, 120
TAIL = 65536            # the page reads only this much of the end of a log
RUNNING = threading.Lock()      # one run at a time, signed or tapped
WAIT, POLL, SETTLE = 600, 10, 600
MAX_LINE = 190   # PacedLog adds ' logged=HH:MM:SSZ'


def order(launcher):
    """The order this signed package carries, or None."""
    with zipfile.ZipFile(launcher) as app:
        if MEMBER not in app.namelist():
            return None
        if app.getinfo(MEMBER).file_size > 256:
            raise ValueError("invalid shadow diagnostic order")
        return check_order(json.loads(app.read(MEMBER)))


def scripts(launcher):
    """{name: bytes} of the two carried scripts (inside the signed archive)."""
    with zipfile.ZipFile(launcher) as app:
        return {name: app.read(FOLDER + name) for name in SCRIPTS}


def counts(table):
    return ",".join(f"{k}:{v}" for k, v in table.items() if v) or "none"


def tof(t):
    """valid/mm_min/mm_max/age_ms_max, or only 0 when nothing was valid."""
    return f"{t['valid']}/{t['mm_min']}/{t['mm_max']}/{t['age_ms_max']}" if t["valid"] else "0"


BAD_WORDS = ("no_echo", "stale", "missing")     # tinyrover_still.tof_summary, the words of tinyrover_ready


def tof_bad(t):
    """reason:count,... of the readings that were not valid, or "none". Older summaries without the counts: none."""
    return counts({k: t.get(k, 0) for k in BAD_WORDS})


def still_lines(nonce, s):
    """The still read as up to three lines, each whole: no field is ever cut.
    STILL: identity, STOP and IMU. STILL_TOF: both ToF ranges. STILL_BAD (only when a reading was not valid): why,
    with counts. Bounds: run <= 14, numbers <= 10 digits, three fixed words per side, so each stays far under
    MAX_LINE; PacedLog adds ' logged=HH:MM:SSZ' and spaces them, and the remote reader sees a 384 B tail."""
    session = s["sessions"][-1][1] if s["sessions"] else "na"
    run = nonce[6:] if nonce.startswith("local-") else nonce[:8]     # a tap's run: its UTC time
    lines = [f"DECKAI_TINYROVER_STILL run={run} rows={s['rows']} active_all_stop={int(s['active_all_stop'])} "
             f"imu_ready={s['imu_ready']} tilt={s['tilt']} crash={s['crash']} session={session} "
             f"seq={s['seq_first']}-{s['seq_last']}",
             f"DECKAI_TINYROVER_STILL_TOF run={run} front_valid={tof(s['front'])} rear_valid={tof(s['rear'])}"]
    front, rear = tof_bad(s["front"]), tof_bad(s["rear"])
    if (front, rear) != ("none", "none"):
        lines.append(f"DECKAI_TINYROVER_STILL_BAD run={run} front_bad={front} rear_bad={rear}")
    return [line[:MAX_LINE] for line in lines]


def shadow_lines(s, sha):
    c = s["conf"] or {}
    conf = "/".join(str(c.get(k)) for k in ("min", "p50", "max")) if c else "na"
    run = str(s.get("run", ""))[:8]
    return [(f"DECKAI_TINYROVER_SHADOW run={run} preds={s['predictions']} hash_ok={s['hash_ok']} "
             f"mismatch={s['hash_mismatch']} stale={s['stale']} fallbacks={s['fallbacks']} conf={conf} "
             f"actions_sent={s['action_commands_sent']} model=diag sha={str(sha)[:12]}")[:MAX_LINE],
            (f"DECKAI_TINYROVER_SHADOW_ACT run={run} by_action={counts(s['by_action'])} "
             f"raw_top1={counts(s['by_raw_top1'])}")[:MAX_LINE]]


def last_row(path):
    rows = [json.loads(x) for x in Path(path).read_bytes().splitlines() if x.strip()]
    return rows[-1], rows[0]


class ShadowDiag:
    def __init__(self, home, launcher, release, log, *, run=subprocess.run, get=None, boot=S.boot_id, root=None,
                 runtime=None, sleep=time.sleep, mono=time.monotonic, now=time.time, console=S.CONSOLE):
        self.home, self.launcher, self.release, self.log = Path(home), launcher, release, log
        self.exec, self.get, self.boot, self.root = run, get or S.console_get, boot, root
        self.runtime, self.sleep, self.mono, self.now, self.console = runtime, sleep, mono, now, console
        self.path, self.receipt = None, {}

    def say(self, text):
        self.log(text[:MAX_LINE])

    def settled(self):
        state = T.read_json(self.home / ".deckai-managed/managed.json")
        return isinstance(state, dict) and state.get("current") == self.release and state.get("pending") is None

    def claim(self, nonce, boot):
        self.receipt = {"schema": 1, "nonce": nonce, "expected_boot": boot, "state": "claimed",
                        "release": self.release, "claimed_at": self.now()}
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except FileExistsError:
            return False
        with os.fdopen(fd, "w") as out:
            json.dump(self.receipt, out, sort_keys=True)
            out.flush()
            os.fsync(out.fileno())
        sync_dir(self.path.parent)
        return True

    def save(self, **fields):
        if self.path is None:       # a tapped run has no receipt: its logs are the record
            return
        self.receipt.update(fields)
        T.private_write(self.path, self.receipt)

    def reason(self):
        """Why it may not read now, else None: gates, camera, drive, the station's own --no-remote-drive."""
        gate = S.runtime_gate(self.home, self.root)
        if gate:
            return gate
        memo = T.read_json(self.root / "state" / "station.json") or {}
        if "--no-remote-drive" not in (memo.get("argv") or ()):
            return "remote_drive_unproven"
        ui = S.read_ui_token(self.root)
        if ui is None:
            return "no_console_token"
        try:
            state = json.loads(self.get("/state", ui)[1])
        except (OSError, ValueError):
            return "console_unavailable"
        if state.get("drive") is not False:
            return "drive_not_off"
        if state.get("camera") != "live":
            return "camera_" + str(state.get("camera"))[:12]
        return None

    def wait_ready(self):
        end, why = self.mono() + WAIT, "unknown"
        while True:
            why = self.reason()
            if why is None or self.mono() >= end:
                return why
            self.sleep(POLL)

    def unit(self, name, seconds, argv, wait=True):
        cmd = ["/usr/bin/systemd-run", "--user", "--quiet", "--collect", "--unit", name,
               *(("--wait",) if wait else ()),
               "-p", "Type=exec", "-p", "UMask=0077", "-p", "NoNewPrivileges=yes", "-p", "KillMode=control-group",
               "-p", "TimeoutStopSec=10", "-p", "Nice=5", "-p", "CPUQuota=200%", "-p", "MemoryMax=3G",
               "-p", f"RuntimeMaxSec={seconds}", f"--working-directory={self.root / 'tmp'}",
               *[x for k, v in dict(T.TF_ENV, HOME=str(self.root / "tmp"), TMPDIR=str(self.root / "tmp"),
                                    PYTHONDONTWRITEBYTECODE="1").items() for x in ("--setenv", f"{k}={v}")],
               "--", *map(str, argv)]
        return self.exec(cmd, timeout=seconds + 60 if wait else 30, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode

    def run(self):
        """None without an order; else the final word. Never raises: Home goes on whatever happens here."""
        try:
            found = order(self.launcher)
        except (OSError, ValueError, KeyError):
            self.say("DECKAI_TINYROVER_DIAG REFUSED:invalid_order")
            return "REFUSED:invalid_order"
        if found is None:
            return None
        nonce = found["nonce"]
        try:
            return self.steps(nonce, found["boot"])
        except Exception as exc:  # noqa: BLE001 - a report only
            word = "FAILED:" + type(exc).__name__
            if self.path is not None and self.receipt:
                try:
                    self.save(state=word)
                except OSError:
                    pass
            self.say(f"DECKAI_TINYROVER_DIAG nonce={nonce[:8]} {word}")
            return word

    def steps(self, nonce, boot):
        end = self.mono() + SETTLE
        while not self.settled():
            if self.mono() >= end:
                self.say(f"DECKAI_TINYROVER_DIAG nonce={nonce[:8]} REFUSED:not_settled")
                return "REFUSED:not_settled"
            self.sleep(POLL)
        if self.boot() != boot:
            self.say(f"DECKAI_TINYROVER_DIAG nonce={nonce[:8]} REFUSED:wrong_boot")
            return "REFUSED:wrong_boot"
        if self.root is None:
            self.root = T.store(self.home)
        self.path = self.root / "state" / "stage-b" / f"shadow-diag-{nonce}.json"
        if not self.claim(nonce, boot):
            return "DONE_BEFORE"
        why = self.wait_ready()
        if why:
            self.save(state="GAVE_UP:" + why)
            self.say(f"DECKAI_TINYROVER_DIAG nonce={nonce[:8]} GAVE_UP:{why} waited={WAIT}")
            return "GAVE_UP:" + why
        if not RUNNING.acquire(blocking=False):
            self.save(state="GAVE_UP:running")
            self.say(f"DECKAI_TINYROVER_DIAG nonce={nonce[:8]} GAVE_UP:running")
            return "GAVE_UP:running"
        try:
            return self.runs(nonce)
        finally:
            RUNNING.release()

    def rerun(self):
        """The owner's tap (tinyrover_learn.do_diag already checked reason()): the same two runs, no receipt.
        Never raises; the final word."""
        tag = "local-" + time.strftime("%Y%m%d%H%M%S", time.gmtime(self.now()))
        try:
            if self.root is None:
                self.root = T.store(self.home)
            why = self.reason()
            if why:
                self.say(f"DECKAI_TINYROVER_DIAG run={tag} GAVE_UP:{why}")
                return "GAVE_UP:" + why
            return self.runs(tag)
        except Exception as exc:  # noqa: BLE001 - a report only
            self.say(f"DECKAI_TINYROVER_DIAG run={tag} FAILED:{type(exc).__name__}")
            return "FAILED:" + type(exc).__name__

    def runs(self, nonce):
        python, host = self.runtime or S.runtime(self.root, T.read_json(self.root / "state" / "env.json"))
        work = self.root / "tmp" / f"diag-{nonce}"
        work.mkdir(mode=0o700, parents=True, exist_ok=True)
        for name, data in scripts(self.launcher).items():
            target = work / name
            with open(target, "wb") as out:
                out.write(data)
            os.chmod(target, 0o600)
        logs = self.root / "logs"
        still, shadow = logs / f"still-diag-{nonce}.jsonl", logs / f"shadow-diag-{nonce}.jsonl"
        self.save(state="still", still=str(still), shadow=str(shadow))
        self.unit(DIAG_UNIT, STILL_SECONDS + 60, [python, "-B", "-s", "-E", work / "tinyrover_still.py",
                                                  "--host", host, "--console", self.console, "--out", still,
                                                  "--seconds", STILL_SECONDS])
        summary, _first = last_row(still)
        for text in still_lines(nonce, summary):
            self.say(text)
        why = self.reason()
        if why:
            self.save(state="GAVE_UP:" + why)
            self.say(f"DECKAI_TINYROVER_DIAG nonce={nonce[:8]} GAVE_UP:{why} after=still")
            return "GAVE_UP:" + why
        self.save(state="shadow")
        self.unit(DIAG_UNIT, SHADOW_SECONDS + 240, [python, "-B", "-s", "-E", work / "tinyrover_shadow_diag.py",
                                                    "--host", host, "--console", self.console, "--out", shadow,
                                                    "--seconds", SHADOW_SECONDS])
        summary, first = last_row(shadow)
        for text in shadow_lines(summary, first.get("model_sha256")):
            self.say(text)
        self.save(state="PASS")
        return "PASS"


def start_rerun(runner):
    """The tap: one daemon thread, or False while a run goes on."""
    if not RUNNING.acquire(blocking=False):
        return False

    def go():
        try:
            runner.rerun()
        finally:
            RUNNING.release()
    threading.Thread(target=go, daemon=True, name="tinyrover-diag").start()
    return True


def tail_rows(path, limit=TAIL):
    """The JSON rows in the last `limit` bytes of a log (the first, cut, line dropped)."""
    with open(path, "rb") as stream:
        size = stream.seek(0, os.SEEK_END)
        stream.seek(max(0, size - limit))
        data = stream.read(limit)
    lines = data.split(b"\n")[1 if size > limit else 0:]
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def newest(logs, pattern):
    try:
        found = [(p.stat().st_mtime, p) for p in Path(logs).glob(pattern) if p.is_file()]
    except OSError:
        return None
    return max(found)[1] if found else None


RECENT = 64     # the predictions of the tail handed to the page (it keeps every one it has seen), oldest first
EVENTS = ("prediction", "stale_frame", "frame_hash_mismatch", "no_frame", "console_unavailable")
KEEP = ("seq", "session", "action", "raw_top1", "conf", "fallback", "hash_ok", "t_utc")


class Follow:
    """Every prediction of one run log, read forward from a byte offset. Each read takes only what was appended since
    the last one, at most CHUNK bytes, so a page opened (or reopened) on a finished run gets the whole run in a few
    bounded reads and a live page only the new rows. Rows keep only KEEP: no pictures, nothing else."""
    CHUNK = 1 << 20

    def __init__(self):
        self.path, self.offset, self.rest = None, 0, b""

    def read(self, path):
        """The predictions appended to `path` since the last read, in log order ([] if none, or on an error)."""
        path = Path(path)
        if path != self.path:
            self.path, self.offset, self.rest = path, 0, b""
        try:
            with open(path, "rb") as stream:
                size = stream.seek(0, os.SEEK_END)
                if size < self.offset:          # not the file read before: start again
                    self.offset, self.rest = 0, b""
                stream.seek(self.offset)
                data = stream.read(self.CHUNK)
        except OSError:
            return []
        self.offset += len(data)
        lines = (self.rest + data).split(b"\n")
        self.rest = lines.pop()
        if len(self.rest) > self.CHUNK:     # a row without an end never grows without bound
            self.rest = b""
        out = []
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("status") == "prediction":
                out.append({k: row.get(k) for k in KEEP})
        return out


def utc_seconds(stamp):
    """The epoch seconds of a log row's t_utc, or None."""
    try:
        return datetime.fromisoformat(str(stamp)).timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def latest(root, now=time.time):
    """What the Learn page shows: {shadow: {log, last, recent, event, summary, label, at, age, last_age}, still, running};
    read only, file tails only. `recent` are the tail's predictions, oldest first, each with its own t_utc. `event` is
    the status of the newest frame event (a stale frame or a cut console is not a prediction). `last_age` is the seconds
    since the newest prediction's own t_utc, `age` since the log last grew (any row, an error row too): the page calls
    the data expired from the summary, the event and last_age, never from the file time alone."""
    out = {"shadow": None, "still": None, "running": RUNNING.locked()}
    logs = Path(root) / "logs"
    path = newest(logs, "shadow-diag-*.jsonl")
    if path is not None:
        rows = tail_rows(path)
        preds = [r for r in rows if r.get("status") == "prediction"]
        summary = rows[-1] if rows and rows[-1].get("status") == "summary" else None
        mtime = path.stat().st_mtime
        stamp = utc_seconds(preds[-1].get("t_utc")) if preds else None
        out["shadow"] = {"log": path.name, "last": preds[-1] if preds else None, "summary": summary,
                         "recent": [{k: p.get(k) for k in KEEP} for p in preds[-RECENT:]],
                         "last_age": None if stamp is None else now() - stamp,
                         "event": next((r["status"] for r in reversed(rows) if r.get("status") in EVENTS), None),
                         "label": next((r.get("model_label") for r in rows if r.get("model_label")), None),
                         "at": mtime, "age": now() - mtime}
    path = newest(logs, "still-diag-*.jsonl")
    if path is not None:
        rows = tail_rows(path)
        summary = rows[-1] if rows and rows[-1].get("status") == "still_summary" else None
        out["still"] = {"summary": summary, "at": path.stat().st_mtime}
    return out


def loop(home, launcher, release, log=print):
    return ShadowDiag(home, launcher, release, log).run()
