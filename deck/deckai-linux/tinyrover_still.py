"""Read-only still telemetry of the TinyRover station, for the CAL prep (owner task 2026-12-22).

    <store>/env/<env>/bin/python -I -B tinyrover_still.py --host <store>/src/<snap>/<PACKAGE>/host \
        --out /run/user/<uid>/tinyrover-shadow/still-<n>.jsonl --seconds 20

Polls only GET / and /state of the loopback console (the same guarded console as tinyrover_shadow_diag) and writes
one line per new CoreS3 message, then a summary. Fields follow docs/Protocol.md: front/rear/sonar are
[mm, device ms of the read], invalid range -1; `ms` is the device uint32 ms of the message. A ToF range is valid
as Home's judge reads it (tinyrover_ready.distance): mm > 0 and read less than 220 ms before the message.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import time

import tinyrover_shadow_diag as D

TOF_FRESH_MS = 220          # tinyrover_ready.distance, front and rear
SONAR_FRESH_MS = 350


def sensor(m, name, fresh_ms):
    pair, ms = m.get(name), m.get("ms")
    if not isinstance(pair, list) or len(pair) != 2 or not all(type(v) is int for v in (*pair, ms)):
        return None
    age = (ms - pair[1]) & 0xFFFFFFFF
    return {"mm": pair[0], "read_ms": pair[1], "age_ms": age, "valid": pair[0] > 0 and age < fresh_ms}


def still_row(m, drive):
    imu = m.get("imu")
    return {"type": m.get("type"), "epoch": m.get("epoch"), "session": m.get("session"), "seq": m.get("seq"),
            "ms": m.get("ms"), "capture_us": m.get("capture_us"), "mode": m.get("mode"), "active": m.get("active"),
            "why": m.get("why"), "drive": drive,
            "imu_ok": m.get("imu_ok"), "imu_samples": len(imu) if isinstance(imu, list) else None,
            "imu_drop": m.get("imu_drop"),
            "imu_ready": bool(m.get("imu_ok")) and bool(imu) and not m.get("imu_drop"),
            "tilt": m.get("tilt"), "tilt_ms": m.get("tilt_ms"), "crash": m.get("hit"), "crash_ms": m.get("hit_ms"),
            "front": sensor(m, "front", TOF_FRESH_MS), "rear": sensor(m, "rear", TOF_FRESH_MS),
            "sonar": sensor(m, "sonar", SONAR_FRESH_MS)}


def tof_summary(rows, name, fresh_ms=TOF_FRESH_MS):
    """Valid readings, and why the others are not: the words of tinyrover_ready.distance_fault, counted per row.
    missing: no well-formed [mm, ms] pair; stale: read fresh_ms or more before the message; no_echo: fresh, mm <= 0
    (the firmware's -1: out of range or a bad range status)."""
    got = [r[name] for r in rows if r[name]]
    valid = [g for g in got if g["valid"]]
    stale = sum(g["age_ms"] >= fresh_ms for g in got)
    return {"rows": len(got), "valid": len(valid),
            "missing": len(rows) - len(got), "stale": stale, "no_echo": len(got) - len(valid) - stale,
            "last_mm": got[-1]["mm"] if got else None,
            "mm_min": min((g["mm"] for g in valid), default=None), "mm_max": max((g["mm"] for g in valid), default=None),
            "age_ms_max": max((g["age_ms"] for g in valid), default=None),
            "last_read_ms": got[-1]["read_ms"] if got else None}


def summarize(rows, counts):
    return {"status": "still_summary", "rows": len(rows),
            "active_all_stop": bool(rows) and all(r["active"] == "STOP" for r in rows),
            "active_seen": sorted({str(r["active"]) for r in rows}),
            "imu_ready": sum(r["imu_ready"] for r in rows), "imu_ok": sum(bool(r["imu_ok"]) for r in rows),
            "tilt": sum(bool(r["tilt"]) for r in rows), "crash": sum(bool(r["crash"]) for r in rows),
            "front": tof_summary(rows, "front"), "rear": tof_summary(rows, "rear"),
            "sessions": sorted({(str(r["epoch"]), str(r["session"])) for r in rows}),
            "seq_first": next((r["seq"] for r in rows if type(r["seq"]) is int), None),
            "seq_last": next((r["seq"] for r in reversed(rows) if type(r["seq"]) is int), None),
            "drive_seen": sorted({str(r["drive"]) for r in rows}), "requests": dict(counts),
            "action_commands_sent": sum(n for k, n in counts.items() if not k.startswith("GET ") and k != "refused")}


def run(host, url, out, seconds, allowed=D.ALLOWED_OUT, sleep=0.1):
    donkey_shadow, _replay, _policy = D.load_host(host)
    out = D.check_out(out, allowed)
    out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    counts, rows, seen = {}, [], set()
    console = D.guarded_console(donkey_shadow, url, counts)
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", buffering=1) as log:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                state = console.state()
            except (OSError, ValueError):
                time.sleep(sleep)
                continue
            m = state.get("frame") or {}
            key = (m.get("type"), m.get("epoch"), m.get("session"), m.get("seq"), m.get("ms"))
            if key not in seen:
                seen.add(key)
                row = dict(still_row(m, state.get("drive")), t_utc=D.utc(), source="station /state (loopback)")
                rows.append(row)
                log.write(json.dumps(row, ensure_ascii=False) + "\n")
            time.sleep(sleep)
        summary = dict(summarize(rows, counts), t_utc=D.utc())
        log.write(json.dumps(summary, ensure_ascii=False) + "\n")
    return summary


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--host", required=True)
    p.add_argument("--console", default="http://127.0.0.1:8787")
    p.add_argument("--out", required=True)
    p.add_argument("--seconds", type=int, default=20)
    a = p.parse_args()
    if not 1 <= a.seconds <= 300:
        p.error("--seconds must be 1..300")
    s = run(a.host, a.console, a.out, a.seconds)
    print(json.dumps(s, sort_keys=True))
    return 0 if s["action_commands_sent"] == 0 else 3


if __name__ == "__main__":
    sys.exit(main())
