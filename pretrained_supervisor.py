"""Bounded offline pending-job supervision, with no model publication."""
import argparse
from dataclasses import asdict, dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import stat
import sys
import time

from pretrained_queue import HASHES, Queue, TEMPORARY_FAILURE, canonical, storage_boundary
from trainer_lifecycle import StopRequested, TrainerDeadline, check_stop

MIB = 1024 * 1024

@dataclass(frozen=True)
class Volume:
    device: int
    free_bytes: int

def probe(directory):
    # Open the exact directory once so stat and statvfs identify the same mount.
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        info = os.fstatvfs(fd)
        return Volume(os.fstat(fd).st_dev, info.f_bavail * info.f_frsize)
    finally:
        os.close(fd)

def preflight(database, scratch, scratch_bytes, ledger_bytes, separate):
    values, reasons = {}, []
    for name, path in (("scratch", scratch), ("ledger", database.parent)):
        try:
            values[name] = probe(path)
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            reasons.append(f"{name}_unavailable")
    if "ledger" in values:
        # Never inspect the parent of a path that SQLite opens elsewhere.
        # Refuse symlinked or non-regular ledger files, including dangling links.
        if not stat.S_ISREG(database.lstat().st_mode):
            raise ValueError("the queued ledger must be an existing regular file")
        if database.stat().st_dev != values["ledger"].device:
            raise ValueError("the ledger file must be on the probed filesystem")
    if len(values) == 2:
        a, b = values["scratch"], values["ledger"]
        if a.device == b.device:
            if separate:
                reasons.append("scratch_mount_missing")
            elif min(a.free_bytes, b.free_bytes) < scratch_bytes + ledger_bytes:
                reasons.append("shared_capacity")
        else:
            if a.free_bytes < scratch_bytes:
                reasons.append("scratch_capacity")
            if b.free_bytes < ledger_bytes:
                reasons.append("ledger_capacity")
    return reasons, {name:asdict(value) for name,value in values.items()}

class BaseUnavailable(Exception):
    def __init__(self, boundary, name):
        self.boundary, self.name = boundary, name
        super().__init__(f"{boundary}: {name}")


def verify_pinned_base(base):
    """Fail before launching the trainer; Encoder still verifies bytes it reads."""
    for name, expected in HASHES.items():
        try:
            with (base / name).open("rb") as file:
                info = os.fstat(file.fileno())
                if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 30_000_000:
                    raise BaseUnavailable("pinned_model_invalid", name)
                digest = hashlib.file_digest(file, "sha256").hexdigest()
        except (FileNotFoundError, NotADirectoryError, PermissionError, IsADirectoryError):
            raise BaseUnavailable("pinned_model_unavailable", name) from None
        if digest != expected:
            raise BaseUnavailable("pinned_model_invalid", name)


def work_once(database, base, scratch, *, trainer_seconds=1200, stop_signal=None):
    q = Queue(database)
    try:
        return q.work(base, scratch=str(scratch), verify_base=verify_pinned_base,
                      trainer_seconds=trainer_seconds,stop_signal=stop_signal)
    finally:
        q.close()

def run(database, base, scratch, *, scratch_bytes=32*MIB, ledger_bytes=32*MIB,
        separate=False, initial=2.0, maximum=60.0, max_checks=16,
        event=None, attempt=None, max_interruptions=2, trainer_seconds=1200, stop_signal=None):
    """Retry one pending job; SQLite, not this loop, owns the completion receipt."""
    if (min(scratch_bytes, ledger_bytes, max_checks) < 1
        or not all(math.isfinite(v) for v in (initial, maximum))
        or not 0 <= max_interruptions <= 10
        or not math.isfinite(trainer_seconds) or not 0.05 <= trainer_seconds <= 86400
        or not 0.05 <= initial <= maximum <= 3600):
        raise ValueError("invalid storage budget or retry bounds")
    database, base = Path(database).absolute(), Path(base).absolute()
    # Preserve the configured path when unavailable; do not consult TEMP/TMPDIR.
    scratch = Path(scratch).absolute()
    event = event or (lambda data: print(json.dumps(data, sort_keys=True), file=sys.stderr, flush=True))
    if attempt is None:
        attempt = lambda database,base,scratch: work_once(database,base,scratch,
            trainer_seconds=trainer_seconds,stop_signal=stop_signal)
    delay, interruptions = initial, 0
    for index in range(1, max_checks + 1):
        check_stop(stop_signal)
        reasons, volumes = preflight(database, scratch, scratch_bytes, ledger_bytes, separate)
        detail = {}
        if not reasons:
            event({"event":"attempt", "check":index, "volumes":volumes})
            try:
                receipt = attempt(database, base, scratch)
            except TrainerDeadline:
                event({"event":"trainer_deadline","check":index,"timeout_seconds":trainer_seconds})
                return TEMPORARY_FAILURE, None
            except Exception as exc:
                boundary = storage_boundary(exc)
                if isinstance(exc, BaseUnavailable):
                    boundary = exc.boundary
                    detail["file"] = exc.name
                elif isinstance(exc, subprocess.CalledProcessError) and exc.returncode in (
                        -signal.SIGTERM, -signal.SIGKILL):
                    interruptions += 1
                    boundary = "trainer_interrupted"
                    detail["signal"] = -exc.returncode
                    detail["interruptions"] = interruptions
                    if interruptions > max_interruptions:
                        event({"event":"retry_exhausted","check":index,"reasons":[boundary],
                               "volumes":volumes,"delay_seconds":0,**detail})
                        return TEMPORARY_FAILURE, None
                if boundary is None and isinstance(exc, sqlite3.Error):
                    if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_BUSY:
                        boundary = "ledger_busy"
                if boundary is None and isinstance(exc, (FileNotFoundError, NotADirectoryError)):
                    # An unplug between probe and work should not select /tmp.
                    # Do not swallow missing model or bad manifest errors.
                    if not scratch.is_dir() or not database.parent.is_dir():
                        boundary = "configured_volume_unavailable"
                if boundary is None:
                    raise
                reasons = [boundary]
            else:
                return 0, receipt
        final = index == max_checks
        event({"event":"retry_exhausted" if final else "waiting", "check":index,
               "reasons":reasons, "volumes":volumes, "delay_seconds":0 if final else delay, **detail})
        if not final:
            if stop_signal is None:
                time.sleep(delay)
            else:
                until = time.monotonic()+delay
                while time.monotonic()<until:
                    check_stop(stop_signal)
                    time.sleep(max(0,min(0.05,until-time.monotonic())))
            delay = min(delay * 2, maximum)
    return TEMPORARY_FAILURE, None

def main():
    p = argparse.ArgumentParser(description=__doc__)
    for arg in ("database","base","scratch"):
        p.add_argument(arg, type=Path)
    p.add_argument("--scratch-min-bytes",type=int,default=32*MIB)
    p.add_argument("--ledger-min-bytes",type=int,default=32*MIB)
    p.add_argument("--initial-seconds",type=float,default=2.0)
    p.add_argument("--max-seconds",type=float,default=60.0)
    p.add_argument("--max-checks",type=int,default=16)
    p.add_argument("--max-interruptions",type=int,default=2)
    p.add_argument("--separate-filesystems",action="store_true")
    p.add_argument("--trainer-seconds",type=float,default=1200)
    a = p.parse_args()
    stopping = 0
    def stop(signum, frame):
        nonlocal stopping
        if not stopping:
            stopping = signum
    previous = {sig:signal.signal(sig,stop) for sig in (signal.SIGTERM,signal.SIGINT)}
    try:
        code, receipt = run(a.database, a.base, a.scratch, scratch_bytes=a.scratch_min_bytes,
                            ledger_bytes=a.ledger_min_bytes, separate=a.separate_filesystems,
                            initial=a.initial_seconds, maximum=a.max_seconds,
                            max_checks=a.max_checks,max_interruptions=a.max_interruptions,
                            trainer_seconds=a.trainer_seconds,stop_signal=lambda:stopping)
    except StopRequested as exc:
        print(json.dumps({"event":"supervisor_stopped","signal":int(exc.signum)}),file=sys.stderr,flush=True)
        return 128+exc.signum
    finally:
        for sig,handler in previous.items():
            signal.signal(sig,handler)
    if code == 0:
        print(canonical(receipt),end="")
    return code

if __name__ == "__main__":
    sys.exit(main())
