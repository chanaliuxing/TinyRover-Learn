"""Hardware replay adapter. Run in the original repository to use existing checks."""

import sys, json, argparse
from pathlib import Path
from event_log import open_log
from policy import digest

p = argparse.ArgumentParser()
p.add_argument("run", type=Path)
p.add_argument("--repo", type=Path, default=Path("."))
a = p.parse_args()
sys.path.insert(0, str(a.repo.resolve()))
from replay_queue import Frame, Clock, inspect_frames
from camera_bench import observe

with open_log(a.run) as lines:
    rows = [json.loads(x) for x in lines]
fs = {
    r["seq"]: r
    for r in rows
    if r["type"] == "frame" and not (r.get("held") and not (a.run / f"{r['seq']}.jpg").exists())
}
decisions = {
    r["seq"]: r["decision_ns"]
    for r in rows
    if r["type"] in ("prediction", "cmd") and r["seq"]
}
prev = next(iter(fs), 1) - 1
with (a.run / "replay.jsonl").open("w") as o:
    for i, r in fs.items():
        f = Frame(
            r["epoch"],
            i,
            r["capture_us"] * 1000,
            r["ingress_ns"],
            decisions.get(i, r["ingress_ns"]),
        )
        clk = (
            Clock(f.epoch, r["clock_offset_ns"], r["error_ns"])
            if "clock_offset_ns" in r
            else None
        )
        b = (a.run / f"{i}.jpg").read_bytes()
        if digest(b) != r["sha256"]:
            raise ValueError("JPEG hash mismatch")
        report = inspect_frames([f], f.epoch, clk, 280000000)[0]
        if prev + 1 != i:
            report["reason"] = "sequence_gap"
        print(
            json.dumps(
                dict(
                    frame=vars(f),
                    clock=vars(clk) if clk else None,
                    validation=report,
                    decision_recorded=i in decisions,
                    observation=observe(b, i, prev + 1),
                )
            ),
            file=o,
        )
        prev = i
