"""Measure one real recording. Measurements refer to app observations, not vehicle motion."""

import argparse, json, math
from pathlib import Path
from collections import Counter
from event_log import open_log
from policy import digest


def without_file(folder, x):
    """A picture of the standing car that was not kept on purpose (standing.py)."""
    return bool(x.get("held")) and not (folder / f"{x['seq']}.jpg").exists()


def summary(folder):
    with open_log(folder) as lines:
        rows = [json.loads(l) for l in lines]
    f = [x for x in rows if x["type"] == "frame"]
    cmd = {x["serial"]: x for x in rows if x["type"] == "cmd"}
    ack = {x["serial"]: x for x in rows if x["type"] == "ack"}
    if not f:
        raise ValueError("no JPEG frames")
    age = sorted(x["age_upper_ns"] / 1e6 for x in f if "age_upper_ns" in x)
    duration = (f[-1]["capture_us"] - f[0]["capture_us"]) / 1e6

    def valid(k, limit):
        return round(
            100
            * sum(x[k][0] > 0 and ((x["ms"] - x[k][1]) & 0xFFFFFFFF) < limit for x in f)
            / len(f),
            1,
        )

    accepted = [x for x in ack.values() if x["result"] == "accepted"]
    completed = {
        x["id"]
        for x in rows
        if x["type"] in ("frame", "state")
        and x["why"] == "complete"
        and x["active"] == "STOP"
    }
    return dict(
        frames=len(f),
        fps=round((len(f) - 1) / duration, 2) if duration > 0 else None,
        arrival_age_upper_p95_ms=(
            round(age[math.ceil(len(age) * 0.95) - 1], 2) if age else None
        ),
        frame_flags=dict(Counter(x["fresh"] for x in f)),
        seq_missing=sum(x["gap"] for x in f),
        imu_samples_dropped=sum(x.get("imu_drop", 0) for x in rows),
        range_valid_pct=dict(
            front=valid("front", 220),
            rear=valid("rear", 220),
            sonar=valid("sonar", 350),
        ),
        hash_mismatches=sum(
            digest((folder / f"{x['seq']}.jpg").read_bytes()) != x["sha256"]
            for x in f if not without_file(folder, x)
        ),
        standing_not_kept=sum(without_file(folder, x) for x in f),
        commands=len(cmd),
        acks_missing=len(cmd.keys() - ack.keys()),
        ack_results=dict(Counter(a["result"] for a in ack.values())),
        pulses_without_observed_completion=sum(
            a["id"] not in completed for a in accepted
        ),
        impact_flagged_frames=sum(bool(x["hit"]) for x in f),
        tilt_flagged_frames=sum(bool(x["tilt"]) for x in f),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("run", type=Path)
    f = p.parse_args().run
    report = json.dumps(summary(f), indent=2)
    print(report)
    (f / "metrics.json").write_text(report)
