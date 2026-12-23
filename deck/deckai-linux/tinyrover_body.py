"""TinyRover body model on the Deck: read-only records, joins, acceptance statistics and export.

Field contract: TinyRover-Learn a0cf130 hardware/TinyRover-CoreS3-v1.0-RC1/docs/Body-Model.md (BodyModel.h:
Sample {Rejected, NoStart, Moved}; pulse buckets 50/75/100/125/150/180 ms). The CoreS3 does not publish these
events yet, so every record today is synthetic (`synthetic_records`), except the owner's own tape/angle
measurements (`record_measurement`, source "real"). Synthetic and real results are never mixed.

This module only reads, checks, joins and exports. It adds no action, drive or calibration control.

    body_trial       calibration_id session trial action unit pulse_ms settle_ms measured result reject_reason source
    body_model       calibration_id vehicle_id mount_id rows[{action bucket_ms attempts successes estimate stddev}] source
    body_validation  calibration_id session trial action unit target measured error pass measured_by source
"""
import csv
import io
import json
import math
import os
from pathlib import Path
import random
import re

ACTIONS = ("F", "B", "L", "R", "FL", "FR", "BL", "BR")
BUCKETS = (50, 75, 100, 125, 150, 180)
RESULTS = ("moved", "no_start", "rejected")
SOURCES = ("synthetic", "real")
UNITS = {"F": "mm", "B": "mm", "L": "deg", "R": "deg", "FL": "deg", "FR": "deg", "BL": "deg", "BR": "deg"}
# Owner's initial acceptance targets (Body-Model.md): signed target, tolerance; >= 8 of the last 10.
TARGETS = {"F": (300.0, 40.0), "B": (-200.0, 40.0), "L": (45.0, 8.0), "R": (-45.0, 8.0)}
NEED, OF = 8, 10
TRUST_ATTEMPTS, TRUST_START = 5, 0.8
MEASURED_BY = ("tape", "angle_mark", "synthetic")
ID = r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}"
REASON = r"[a-z0-9_]{1,48}"


class Invalid(ValueError):
    pass


def number(value, *, allow_none=False):
    if value is None and allow_none:
        return True
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def whole(value, low=0, high=10 ** 9):
    return type(value) is int and low <= value <= high


def check(record):
    """Return the record if it follows the contract, else raise Invalid(<reason>)."""
    if not isinstance(record, dict):
        raise Invalid("not_an_object")
    kind = record.get("type")
    if record.get("source") not in SOURCES:
        raise Invalid("bad_source")
    if not isinstance(record.get("calibration_id"), str) or not re.fullmatch(ID, record["calibration_id"]):
        raise Invalid("bad_calibration_id")
    if kind == "body_trial":
        keys = {"type", "source", "calibration_id", "session", "trial", "action", "unit", "pulse_ms", "settle_ms",
                "measured", "result", "reject_reason"}
        if set(record) != keys:
            raise Invalid("trial_fields")
        if not (whole(record["session"]) and whole(record["trial"]) and record["action"] in ACTIONS
                and record["unit"] == UNITS.get(record["action"]) and whole(record["pulse_ms"], 1, 1000)
                and whole(record["settle_ms"], 0, 60000) and record["result"] in RESULTS):
            raise Invalid("trial_values")
        moved = record["result"] == "moved"
        if moved != number(record["measured"]) or (not moved and record["measured"] is not None):
            raise Invalid("trial_measured")
        rejected = record["result"] == "rejected"
        reason = record["reject_reason"]
        if rejected != (reason is not None) or (rejected and not (isinstance(reason, str) and re.fullmatch(REASON, reason))):
            raise Invalid("trial_reject_reason")
    elif kind == "body_model":
        if set(record) != {"type", "source", "calibration_id", "vehicle_id", "mount_id", "rows"}:
            raise Invalid("model_fields")
        if not all(isinstance(record[k], str) and re.fullmatch(ID, record[k]) for k in ("vehicle_id", "mount_id")):
            raise Invalid("model_ids")
        seen = set()
        for row in record["rows"] if isinstance(record["rows"], list) else [None]:
            if (not isinstance(row, dict) or set(row) != {"action", "bucket_ms", "attempts", "successes", "estimate", "stddev"}
                    or row["action"] not in ACTIONS or row["bucket_ms"] not in BUCKETS
                    or not whole(row["attempts"]) or not whole(row["successes"], 0, row["attempts"])
                    or not number(row["estimate"], allow_none=True) or not number(row["stddev"], allow_none=True)
                    or (row["stddev"] is not None and row["stddev"] < 0)
                    or (row["action"], row["bucket_ms"]) in seen):
                raise Invalid("model_rows")
            seen.add((row["action"], row["bucket_ms"]))
    elif kind == "body_validation":
        keys = {"type", "source", "calibration_id", "session", "trial", "action", "unit", "target", "measured",
                "error", "pass", "measured_by"}
        if set(record) != keys:
            raise Invalid("validation_fields")
        if not (whole(record["session"]) and whole(record["trial"]) and record["action"] in TARGETS
                and record["unit"] == UNITS[record["action"]] and number(record["target"])
                and number(record["measured"]) and number(record["error"]) and isinstance(record["pass"], bool)
                and record["measured_by"] in MEASURED_BY):
            raise Invalid("validation_values")
        if (record["source"] == "real") == (record["measured_by"] == "synthetic"):
            raise Invalid("validation_measured_by")
        if abs(record["error"] - (record["measured"] - record["target"])) > 1e-6:
            raise Invalid("validation_error_differs")
        if record["pass"] != within(record["action"], record["measured"]):
            raise Invalid("validation_pass_differs")
    else:
        raise Invalid("unknown_type")
    return record


def within(action, measured):
    target, tolerance = TARGETS[action]
    return abs(measured - target) <= tolerance


def read_jsonl(path, limit=64 << 20):
    """(valid records, [(line number, reason)]); a bad line is reported, never fatal."""
    data = Path(path).read_bytes()
    if len(data) > limit:
        raise Invalid("file_too_large")
    records, bad = [], []
    for number_, raw in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
        if not raw.strip():
            continue
        try:
            records.append(check(json.loads(raw)))
        except ValueError as exc:
            bad.append((number_, exc.args[0] if isinstance(exc, Invalid) else "bad_json"))
    return records, bad


def bucket(pulse_ms):
    return min(BUCKETS, key=lambda b: (abs(b - pulse_ms), b))


def join(records):
    """Group by (source, calibration_id); join trials and validations by (session, trial). Lists problems."""
    groups = {}
    for record in records:
        group = groups.setdefault((record["source"], record["calibration_id"]),
                                  {"trials": {}, "models": [], "validations": {}, "problems": []})
        key = (record["session"], record.get("trial")) if record["type"] != "body_model" else None
        if record["type"] == "body_trial":
            if key in group["trials"]:
                group["problems"].append(f"duplicate_trial:{key[0]}:{key[1]}")
            group["trials"][key] = record
        elif record["type"] == "body_validation":
            if key in group["validations"]:
                group["problems"].append(f"duplicate_validation:{key[0]}:{key[1]}")
            group["validations"][key] = record
        else:
            group["models"].append(record)
    for (_source, _cal), group in groups.items():
        if len(group["models"]) > 1:
            group["problems"].append("several_models")
        for key in group["validations"]:
            if key in group["trials"]:  # validation must use trials other than the calibration samples
                group["problems"].append(f"validation_reuses_calibration_trial:{key[0]}:{key[1]}")
        if group["models"]:
            counted = {}
            for trial in group["trials"].values():
                cell = counted.setdefault((trial["action"], bucket(trial["pulse_ms"])), [0, 0])
                if trial["result"] != "rejected":
                    cell[0] += 1
                    cell[1] += trial["result"] == "moved"
            for row in group["models"][0]["rows"]:
                if group["trials"] and counted.get((row["action"], row["bucket_ms"]), [0, 0]) != [row["attempts"], row["successes"]]:
                    group["problems"].append(f"model_counts_differ:{row['action']}:{row['bucket_ms']}")
    return groups


def trusted(row):
    return (row["attempts"] >= TRUST_ATTEMPTS and row["successes"] >= TRUST_START * row["attempts"]
            and row["estimate"] is not None)


def acceptance(records, *, steerable=True):
    """Per source, per calibration: each target's last ten validations; >= 8 within tolerance passes."""
    out = {source: {} for source in SOURCES}
    for (source, calibration), group in sorted(join(records).items()):
        items = {}
        ordered = sorted(group["validations"].values(), key=lambda r: (r["session"], r["trial"]))
        for action in TARGETS:
            if action in ("L", "R") and not steerable:
                items[action] = {"status": "not_steerable"}
                continue
            rows = [r for r in ordered if r["action"] == action][-OF:]
            hits = sum(r["pass"] for r in rows)
            target, tolerance = TARGETS[action]
            status = "pending" if len(rows) < OF else "pass" if hits >= NEED else "fail"
            items[action] = {"status": status, "hits": hits, "n": len(rows), "target": target,
                             "tolerance": tolerance, "unit": UNITS[action],
                             "mean_error": round(sum(r["error"] for r in rows) / len(rows), 2) if rows else None}
        model = group["models"][0] if group["models"] else None
        overall = ("invalid" if group["problems"] else
                   "pass" if all(i["status"] in ("pass", "not_steerable") for i in items.values()) else
                   "fail" if any(i["status"] == "fail" for i in items.values()) else "pending")
        out[source][calibration] = {
            "overall": overall, "items": items, "problems": group["problems"][:20],
            "trials": len(group["trials"]),
            "trial_results": {k: sum(t["result"] == k for t in group["trials"].values()) for k in RESULTS},
            "model": None if model is None else {
                "vehicle_id": model["vehicle_id"], "mount_id": model["mount_id"],
                "trusted_buckets": sorted([r["action"], r["bucket_ms"]] for r in model["rows"] if trusted(r)),
                "untrusted_buckets": sorted([r["action"], r["bucket_ms"]] for r in model["rows"] if not trusted(r))},
        }
    return out


def display(records, *, steerable=True):
    """Read-only view data for a later Home page: one short row per calibration, synthetic and real apart."""
    rows = []
    for source, calibrations in acceptance(records, steerable=steerable).items():
        for calibration, result in calibrations.items():
            rows.append({"source": source, "calibration_id": calibration, "overall": result["overall"],
                         "items": {a: (f"{i['hits']}/{i['n']}" if "hits" in i else i["status"])
                                   for a, i in result["items"].items()},
                         "label": "SYNTHETIC (software only)" if source == "synthetic" else "REAL (owner measured)"})
    return rows


# ---------------------------------------------------------------- export and the owner's measurements

TRIAL_COLUMNS = ("source", "calibration_id", "session", "trial", "action", "unit", "pulse_ms", "settle_ms",
                 "measured", "result", "reject_reason")
MODEL_COLUMNS = ("source", "calibration_id", "vehicle_id", "mount_id", "action", "bucket_ms", "attempts",
                 "successes", "estimate", "stddev", "trusted")
VALIDATION_COLUMNS = ("source", "calibration_id", "session", "trial", "action", "unit", "target", "measured",
                      "error", "pass", "measured_by")


def private_text(path, text):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as out:
        out.write(text)
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, path)


def csv_text(columns, rows):
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=columns, lineterminator="\n", extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: ("" if row.get(k) is None else row.get(k)) for k in columns})
    return out.getvalue()


def export(records, out_dir, *, steerable=True):
    """CSV per record type, all records as JSONL, and acceptance.json (synthetic and real separate)."""
    out_dir = Path(out_dir)
    out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    records = [check(r) for r in records]
    order = lambda r: (r["source"], r["calibration_id"], r.get("session", -1), r.get("trial", -1))  # noqa: E731
    trials = sorted((r for r in records if r["type"] == "body_trial"), key=order)
    validations = sorted((r for r in records if r["type"] == "body_validation"), key=order)
    models = [dict(row, source=m["source"], calibration_id=m["calibration_id"], vehicle_id=m["vehicle_id"],
                   mount_id=m["mount_id"], trusted=trusted(row))
              for m in sorted((r for r in records if r["type"] == "body_model"), key=order) for row in m["rows"]]
    private_text(out_dir / "body_trial.csv", csv_text(TRIAL_COLUMNS, trials))
    private_text(out_dir / "body_model.csv", csv_text(MODEL_COLUMNS, models))
    private_text(out_dir / "body_validation.csv", csv_text(VALIDATION_COLUMNS, validations))
    private_text(out_dir / "body_records.jsonl",
                 "".join(json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n" for r in sorted(records, key=order)))
    report = {"schema": 1, "contract": "TinyRover-Learn a0cf130 docs/Body-Model.md",
              "targets": {a: {"target": t, "tolerance": tol, "unit": UNITS[a], "need": f"{NEED}/{OF}"}
                          for a, (t, tol) in TARGETS.items()},
              "steerable": steerable, "acceptance": acceptance(records, steerable=steerable)}
    private_text(out_dir / "acceptance.json", json.dumps(report, indent=1, sort_keys=True) + "\n")
    return report


def record_measurement(path, *, calibration_id, session, trial, action, measured, measured_by):
    """Save one owner tape/angle measurement as a real body_validation record (append-only, 0600)."""
    if action not in TARGETS:
        raise Invalid("validation_values")
    target, _tol = TARGETS[action]
    record = check({"type": "body_validation", "source": "real", "calibration_id": calibration_id,
                    "session": session, "trial": trial, "action": action, "unit": UNITS[action],
                    "target": target, "measured": float(measured), "error": float(measured) - target,
                    "pass": within(action, float(measured)), "measured_by": measured_by})
    path = Path(path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "a", encoding="utf-8", newline="") as out:
        out.write(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")
        out.flush()
        os.fsync(out.fileno())
    return record


# ---------------------------------------------------------------- synthetic fixture

def synthetic_records(seed=0, calibration_id="synthetic-cal-1", session=1, *, validation_error=None):
    """A complete synthetic calibration: trials for every action and bucket, the model they imply, and
    ten validations per target (separate trial numbers). `validation_error(action, i)` overrides the error."""
    rng = random.Random(seed)
    per_ms = {"F": 2.0, "B": -1.3, "L": 0.30, "R": -0.30, "FL": 0.25, "FR": -0.25, "BL": -0.25, "BR": 0.25}
    trials, trial_no = [], 0
    for action in ACTIONS:
        for b in BUCKETS:
            for _ in range(TRUST_ATTEMPTS + 1):
                trial_no += 1
                roll = rng.random()
                result = "rejected" if roll < 0.05 else "no_start" if (b == 50 and roll < 0.4) else "moved"
                trials.append({"type": "body_trial", "source": "synthetic", "calibration_id": calibration_id,
                               "session": session, "trial": trial_no, "action": action, "unit": UNITS[action],
                               "pulse_ms": b + rng.choice((-1, 0, 0, 1)), "settle_ms": rng.randint(150, 400),
                               "measured": round(per_ms[action] * b * (1 + rng.gauss(0, 0.05)), 2) if result == "moved" else None,
                               "result": result, "reject_reason": "reference_lost" if result == "rejected" else None})
    rows = []
    for action in ACTIONS:
        for b in BUCKETS:
            cell = [t for t in trials if t["action"] == action and bucket(t["pulse_ms"]) == b and t["result"] != "rejected"]
            moved = [t["measured"] for t in cell if t["result"] == "moved"]
            mean = round(sum(moved) / len(moved), 2) if moved else None
            sd = round(math.sqrt(sum((m - mean) ** 2 for m in moved) / (len(moved) - 1)), 2) if len(moved) > 1 else None
            rows.append({"action": action, "bucket_ms": b, "attempts": len(cell), "successes": len(moved),
                         "estimate": mean, "stddev": sd})
    model = {"type": "body_model", "source": "synthetic", "calibration_id": calibration_id,
             "vehicle_id": "synthetic-rover", "mount_id": "synthetic-mount", "rows": rows}
    validations = []
    for action, (target, tolerance) in TARGETS.items():
        for i in range(OF):
            trial_no += 1
            error = validation_error(action, i) if validation_error else round(rng.uniform(-0.6, 0.6) * tolerance, 2)
            measured = target + error
            validations.append({"type": "body_validation", "source": "synthetic", "calibration_id": calibration_id,
                                "session": session, "trial": trial_no, "action": action, "unit": UNITS[action],
                                "target": target, "measured": measured, "error": measured - target,
                                "pass": within(action, measured), "measured_by": "synthetic"})
    return trials + [model] + validations


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(description="TinyRover body records: check and export (read-only).")
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export")
    e.add_argument("--records", required=True, nargs="+")
    e.add_argument("--out", required=True)
    e.add_argument("--not-steerable", action="store_true")
    s = sub.add_parser("synthetic")
    s.add_argument("--out", required=True)
    s.add_argument("--seed", type=int, default=0)
    args = p.parse_args(argv)
    if args.cmd == "synthetic":
        private_text(args.out, "".join(json.dumps(r, sort_keys=True) + "\n" for r in synthetic_records(args.seed)))
        return 0
    records, bad = [], []
    for path in args.records:
        good, wrong = read_jsonl(path)
        records += good
        bad += wrong
    report = export(records, args.out, steerable=not args.not_steerable)
    print(json.dumps({"records": len(records), "bad_lines": len(bad),
                      "overall": {s: {c: r["overall"] for c, r in v.items()} for s, v in report["acceptance"].items()}}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
