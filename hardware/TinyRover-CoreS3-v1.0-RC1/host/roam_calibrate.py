"""Offline six-action calibration from supervised single-action v2 receipts.

No sockets, flashing, inferred ground truth or edits to source recordings. Gyro
integration reuses SelfCheck. A stopped output does not prove a stationary car.
"""
import argparse
import csv
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import statistics
from types import SimpleNamespace

from drive_labels import after
from self_check import SelfCheck
from turn_check import LEFT
from roam_labels import ACTIONS, collect_legs

FIELDS = ("receipt", "device", "action", "power_ms", "detected_start_ms", "turn_ms",
          "gyro_deg", "front_min_mm", "rear_min_mm", "stop", "surface", "battery",
          "video_ref", "measured_start_ms", "travel_mm", "peak_mm_s", "coast_ms",
          "coast_mm", "recenter_ms", "yaw_left_deg", "edge_mm", "delay_ms", "review")


def range_report(rows, sensor, distance, tolerance):
    """Compare one stationary block of observations with a ruler, not with a guessed distance."""
    lo, hi, ok = (40,4000,0) if sensor == "front" else (30,2000,11)
    if not lo <= distance <= hi or not 0 < tolerance < distance:
        raise ValueError("invalid reference or tolerance")
    readings, scope = {}, None
    for r in rows:
        if r.get("type") not in ("state", "frame"):
            continue
        identity = r["epoch"],r["session"]
        if scope is None:
            scope = identity
        if scope != identity or r.get("mode") not in ("LOCK","WEB_BENCH") or r.get("active") != "STOP":
            raise ValueError("one stationary session only")
        mm, stamp = r[sensor]
        if not all(type(n) is int for n in (mm,stamp,r["ms"])):
            raise ValueError("bad measurement")
        valid = r.get(sensor+"_status") == ok and lo <= mm <= hi and 0 <= after(r["ms"],stamp) < 220
        sample = mm if valid else None
        if stamp in readings and readings[stamp] != sample:
            sample = None
        readings[stamp] = sample
    values = [v for v in readings.values() if v is not None]
    errors = [abs(v-distance) for v in values]
    return dict(sensor=sensor, reference_mm=distance, samples=len(readings), valid=len(values),
                median_mm=statistics.median(values) if values else None,
                max_error_mm=max(errors, default=None),
                within_tolerance=len(values) >= 30 and len(values)==len(readings)
                and max(errors) <= tolerance)


def inspect_one(folder):
    meta = json.loads((folder / "run.json").read_bytes())
    receipt = json.loads((folder / "summary.json").read_bytes())
    raw = (folder / "telemetry.jsonl").read_bytes()
    action = meta["context"]["action"]
    if (not (folder / "DONE").is_file() or meta["field"] or action not in ACTIONS
            or not re.fullmatch(r"Rover-[0-9A-F]{4}", meta["device"]) or meta["roam_v"] != 2
            or receipt["state"] != "saved" or receipt["issues"] or not receipt["stop_seen"]
            or sha256(raw).hexdigest() != receipt["telemetry_sha256"]
            or sha256((folder / "run.json").read_bytes()).hexdigest() != receipt["meta_sha256"]):
        raise ValueError("need intact real diagnostic receipts")
    at = receipt["at"]
    rows = [json.loads(line) for line in raw.splitlines()]
    active = [r for r in rows if (r.get("roam") or {}).get("run") == meta["run_id"]]
    issues = set()
    legs = collect_legs(active, at, meta["budget_ms"], issues)
    if (issues or len(legs) != 2 or legs[0]["kind"] or not legs[1]["kind"]
            or legs[1]["action"] != action or not legs[1]["flags"] & 1
            or receipt["why"] != "test_complete" or not any(
                r.get("mode") == "ROAM" and r.get("jpeg_ok") and r.get("vbus") == 0
                and r.get("active") == action for r in active)):
        raise ValueError("incomplete action or missing evidence")
    start, end = legs[0]["on"], legs[1]["end"]
    imu = {after(t, at): v for r in rows for t, *v in r.get("imu", []) if len(v) == 6}
    check = SimpleNamespace(imu=imu)
    yaw = ""
    if start >= 400 and all(SelfCheck.missing(check, a, b)[1] == 0
                            for a, b in ((start-400, start), (start, end))):
        bias = SelfCheck.yaw(check, start-400, start) / 400
        yaw = round(SelfCheck.yaw(check, start, end) - bias*(end-start), 2)
    return dict(receipt=receipt["telemetry_sha256"], action=action, device=meta["device"],
                power_ms=receipt["powered_ms"], detected_start_ms=legs[0]["rolled"],
                turn_ms=legs[1]["turn"], gyro_deg=yaw, stop=receipt["why"],
                front_min_mm=receipt["min_front_mm"], rear_min_mm=receipt["min_rear_mm"],
                surface=meta["context"].get("surface", ""), battery=meta["context"].get("battery", ""))


def num(row, key, lo, hi):
    value = float(row[key])
    if not lo <= value <= hi:
        raise ValueError("check " + key)
    return value


def profile(rows):
    """Upper envelope, never an average. Reject missing trials and impossible settings."""
    ids, devices = set(), set()
    count = dict.fromkeys(ACTIONS, 0)
    stop = dict(F=600, B=550)
    # Stay inside the weakest tested turn/straight bounds in each direction.
    speed_cap = dict(F=1000, B=1000)
    time_cap = dict(F=3000, B=3000)
    coast, start = 1800, 1500
    for r in rows:
        a = r["action"]
        if (a not in count or r["review"] != "verified" or r["stop"] != "test_complete"
                or not re.fullmatch(r"[0-9a-f]{64}", r["receipt"]) or r["receipt"] in ids
                or not re.fullmatch(r"Rover-[0-9A-F]{4}", r["device"])
                or not all(r[k].strip() for k in ("surface", "battery", "video_ref"))):
            raise ValueError("require unique, supervised and reviewed action evidence")
        ids.add(r["receipt"])
        count[a] += 1
        devices.add(r["device"])
        turn = num(r, "turn_ms", 0, 1200)
        yaw = num(r, "yaw_left_deg", -90, 90)
        if a in LEFT:
            num(r, "recenter_ms", 0, 1300)
            if turn != 600 or yaw * LEFT[a] < 2:
                raise ValueError("turn polarity, duration or return unverified")
        elif turn or abs(yaw) > 15:
            raise ValueError("straight travel not verified")
        power = num(r, "power_ms", 600, 3000)
        speed = num(r, "peak_mm_s", 1, 3000)
        glide = num(r, "coast_ms", 0, 5000)
        dist = num(r, "coast_mm", 0, 4000)
        onset = num(r, "measured_start_ms", 0, power)
        detected = num(r, "detected_start_ms", 1, power)
        travel = num(r, "travel_mm", 60, 10000)
        if (dist >= travel or dist > speed*glide/1000 + 10
                or travel-dist > speed*(power-onset)/1000 + 10):
            raise ValueError("inconsistent distance/speed/time")
        num(r, "front_min_mm", 351, 4000)
        num(r, "rear_min_mm", 301, 2000)
        delay = num(r, "delay_ms", 250, 2000)  # include sensor age and relay release
        edge = num(r, "edge_mm", 0, 1000)
        axis = a[0]
        speed_cap[axis] = min(speed_cap[axis], math.floor(speed))
        time_cap[axis] = min(time_cap[axis], math.floor(power))
        base = max(400 if axis == "F" else 350, edge+120)
        stop[axis] = max(stop[axis], math.ceil(base + 1.15*(speed*delay/1000+dist)))
        coast = max(coast, math.ceil(glide*1.15+100))
        start = max(start, math.ceil(max(onset,detected)+100))
    if len(devices) != 1 or min(count.values()) < 5:
        raise ValueError("require five independent trials for every action on one car")
    if min(speed_cap.values()) < 300:
        raise ValueError("below controller speed range")
    if stop["F"] > 3500 or stop["B"] > 1800 or coast > 5000 or start > 1800:
        raise ValueError("outside controller envelope; do not clamp to pass")
    return dict(device=devices.pop(), trials=count, steerMs=600, frontMm=stop["F"],
                rearMm=stop["B"], coastMs=coast, startupMs=start, holdMs=3000,
                forwardLimit=speed_cap["F"], reverseLimit=speed_cap["B"],
                forwardHold=time_cap["F"], reverseHold=time_cap["B"])


def generate(path, root, out, approved=False):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    data = profile(rows)
    # Rebind editable measurements to unedited receipt fields. No imported paths.
    receipts = {}
    for folder in root.iterdir():
        if folder.is_dir() and not folder.is_symlink() and (folder/"DONE").is_file():
            try:
                original = inspect_one(folder)
            except (OSError, ValueError, KeyError, TypeError):
                continue
            receipts[original["receipt"]] = original
    for r in rows:
        original = receipts.get(r["receipt"])
        if not original or any(str(v) != r[k] for k,v in original.items()
                               if k not in ("surface", "battery")):
            raise ValueError("receipt mismatch")
    data["source_sha256"] = sha256(path.read_bytes()).hexdigest()
    code = int(data["source_sha256"][:8], 16) or 1
    data["profile"] = code
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    (out/"profile.json").write_text(json.dumps(data, indent=2)+"\n")
    if approved:
        lines = ["#pragma once", "// Generated locally. Revalidate after chassis or surface changes.",
                 "#define TR_ROAM_PROFILE %uU" % code,
                 '#define TR_ROAM_DEVICE "' + data["device"] + '"',
                 "inline void loadRoamProfile(Roam::Settings& s) {"]
        lines += ["  s.%s = %d;" % (k,data[k]) for k in (
            "steerMs","frontMm","rearMm","coastMs","startupMs","holdMs",
            "forwardLimit","reverseLimit","forwardHold","reverseHold")]
        (out/"RoamLocal.h").write_text("\n".join(lines+["}", ""]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("ranges")
    check.add_argument("events", type=Path)
    check.add_argument("--sensor", choices=("front","rear"), required=True)
    check.add_argument("--reference-mm", type=int, required=True)
    check.add_argument("--tolerance-mm", type=int, required=True)
    draft = sub.add_parser("draft")
    draft.add_argument("root", type=Path)
    draft.add_argument("--csv", type=Path, required=True)
    build = sub.add_parser("profile")
    build.add_argument("root", type=Path)
    build.add_argument("--csv", type=Path, required=True)
    build.add_argument("--out", type=Path, required=True)
    build.add_argument("--reviewed", action="store_true")
    args = parser.parse_args()
    if args.command == "ranges":
        with args.events.open() as stream:
            result = range_report(map(json.loads, stream), args.sensor,
                                  args.reference_mm, args.tolerance_mm)
        print(json.dumps(result, indent=2))
        if not result["within_tolerance"]:
            raise SystemExit(1)
        return
    if args.command == "profile":
        return generate(args.csv, args.root, args.out, args.reviewed)
    with args.csv.open("x", encoding="utf-8-sig", newline="") as out:
        writer = csv.DictWriter(out, FIELDS)
        writer.writeheader()
        for folder in sorted(args.root.iterdir()):
            if not folder.is_dir() or folder.is_symlink():
                continue
            try:
                writer.writerow(inspect_one(folder))
            except (OSError, KeyError, TypeError, ValueError) as error:
                print("Excluded", folder.name, str(error))


if __name__ == "__main__":
    main()
