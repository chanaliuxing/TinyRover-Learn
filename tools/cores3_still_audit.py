"""Offline audit of a Deck still-diag JSONL file. Never authorizes a pulse.

Run python3 tools/cores3_still_audit.py still-diag-....jsonl
A pass describes only the recorded interval. Recheck actual clearance, stationary
IMU and live firmware interlocks before CAL. No hardware or network access.
"""
from datetime import datetime
import json
from pathlib import Path
import sys


def u32(v):
    return type(v) is int and 0 <= v < 2**32


def audit(records):
    rows, end = records[:-1], records[-1]
    if not rows or end.get("status") != "still_summary" or end.get("rows") != len(rows):
        raise ValueError("incomplete")
    reasons = set()
    requests = end["requests"]
    if (end["action_commands_sent"] != 0 or not requests.get("GET /state")
            or set(requests) - {"GET /", "GET /state"}):
        reasons.add("requests")
    first = rows[0]
    if not first["epoch"] or not u32(first["session"]):
        reasons.add("identity")
    times = []
    window = []
    stable = False
    imu_ready = 0
    last_camera = None
    counts = {s: dict(valid=0, invalid=0, stale=0, updates=0) for s in ("front", "rear")}
    frames = []
    prev = None
    for r in rows:
        t = datetime.fromisoformat(r["t_utc"])
        if t.tzinfo is None:
            raise ValueError("missing timezone")
        times.append(t)
        if (r["epoch"], r["session"]) != (first["epoch"], first["session"]):
            reasons.add("session_changed")
        if r["active"] != "STOP" or r["drive"] is not False:
            reasons.add("output")
        if r["imu_ok"] != 1 or r["tilt"] != 0 or r["crash"] != 0:
            reasons.add("imu")
        if r.get("imu_ready") is True and u32(r["imu_samples"]) and r["imu_samples"] and r["imu_drop"] == 0:
            imu_ready += 1
        else:
            reasons.add("imu_samples")
        if (t - (last_camera or times[0])).total_seconds() > 1:
            reasons.add("camera_gap")
        if r["type"] not in ("frame", "state") or not u32(r["seq"]) or not u32(r["ms"]):
            reasons.add("frame")
        if r["type"] == "frame":
            if not r["seq"] or (frames and r["seq"] <= frames[-1]):
                reasons.add("frame_order")
            frames.append(r["seq"])
            last_camera = t
        if prev and not (0 < (r["ms"]-prev["ms"]) % 2**32 <= 1000
                         and 0 < (t-times[-2]).total_seconds() <= 1):
            reasons.add("stream_gap")
        fresh_pair = True
        for side, c in counts.items():
            p = r[side]
            if not u32(p["read_ms"]) or type(p["mm"]) is not int:
                raise ValueError("invalid sample")
            age = (r["ms"] - p["read_ms"]) % 2**32
            if age >= 220:
                c["stale"] += 1
                reasons.add(side + "_stale")
            elif not (40 <= p["mm"] <= 4000 if side == "front" else 30 <= p["mm"] <= 2000):
                c["invalid"] += 1
                reasons.add(side + "_invalid")
            else:
                c["valid"] += 1
                if p["mm"] < (350 if side == "front" else 300):
                    reasons.add(side + "_close")
            if prev and (p["read_ms"] - prev[side]["read_ms"]) % 2**32 > 2**31:
                reasons.add(side + "_clock")
            if prev and prev[side]["read_ms"] != p["read_ms"]:
                c["updates"] += 1
            elif prev:
                fresh_pair = False
        sonar = r.get("sonar")
        if sonar and (r["ms"] - sonar["read_ms"]) % 2**32 < 350 and 0 < sonar["mm"] < 350:
            reasons.add("sonar_close")
        if fresh_pair:
            window = (window + [r])[-5:]
            if len(window) == 5 and all(max(a[s]["mm"] for a in window) -
                                        min(a[s]["mm"] for a in window) <= 8 for s in counts):
                stable = True
        prev = r
    if len(frames) < 3:
        reasons.add("few_frames")
    if not stable:
        reasons.add("no_stable_pair_window")
    if (times[-1]-times[0]).total_seconds() < 20 or (rows[-1]["ms"]-first["ms"]) % 2**32 < 20000:
        reasons.add("short")
    return dict(recorded_window="HOLD" if reasons else "PASS", reasons=sorted(reasons),
                utc=[times[0].isoformat(), times[-1].isoformat()], session=first["session"],
                epoch=first["epoch"], seq=frames[:1]+frames[-1:], rows=len(rows),
                imu_ready=imu_ready, action_commands_sent=end["action_commands_sent"], **counts)


if __name__ == "__main__":
    try:
        result = audit([json.loads(line) for line in Path(sys.argv[1]).read_text().splitlines()])
    except (OSError, TypeError, AttributeError, ValueError, KeyError, IndexError):
        sys.exit("HOLD: missing or malformed recording")
    print(json.dumps(result))
    sys.exit(0 if result["recorded_window"] == "PASS" else 1)
