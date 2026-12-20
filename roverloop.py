"""Motor-disabled continual-learning fixture. Standard-library Python only."""
import argparse
import dataclasses as dc
import hashlib
import json
import math
from pathlib import Path
import sqlite3

BASE = (1.0, 0.0)
POLICY = "synthetic-sign-v1"
SCENARIOS = {"old-task", "new-task"}


@dc.dataclass(frozen=True)
class Sample:
    session: str
    layout: str
    group: str
    x: tuple
    label: int


def digest(obj):
    data = json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def fixture(split, bad=False):
    """Deterministic synthetic observations, not footage or route evidence."""
    values = (0.7, 1.0, 1.4) if split == "train" else (0.8, 1.1, 1.6)
    return tuple(
        Sample(f"{split}-{group}", f"{split}-layout-{group}", group,
               (sign * m, 0.0) if group == "old-task" else (-sign * m, sign * 2 * m),
               -sign if bad else sign)
        for group in sorted(SCENARIOS) for m in values for sign in (-1, 1)
    )


def validate(train, held):
    for split in (train, held):
        if {s.group for s in split} != SCENARIOS:
            raise ValueError("Both evaluation groups are required in each split")
        for s in split:
            if (not s.session or not s.layout or len(s.x) != len(BASE)
                    or any(not math.isfinite(x) for x in s.x)
                    or s.label not in (-1, 1)):
                raise ValueError("Invalid sample")
    for key in ("session", "layout"):
        if {getattr(s, key) for s in train} & {getattr(s, key) for s in held}:
            raise ValueError(f"{key} leakage across training and evaluation")


def logit(adapter, x):
    a0, a1, b = adapter
    return (BASE[0] + b * a0) * x[0] + (BASE[1] + b * a1) * x[1]


def train_adapter(samples, initial):
    """Fit both rank-one factors A=(a0,a1) and B=b by logistic descent.
    BASE is unchanged. Single-output toy, not a vision-model LoRA adapter.
    """
    a0, a1, b = initial
    for _ in range(300):
        d0 = d1 = db = 0.0
        for sample in samples:
            x0, x1 = sample.x
            y = sample.label
            z = y * logit((a0, a1, b), sample.x)
            g = -y / (1 + math.exp(max(-60, min(60, z))))
            d0 += g * b * x0
            d1 += g * b * x1
            db += g * (a0 * x0 + a1 * x1)
        step = 0.10 / len(samples)
        a0 -= step * d0
        a1 -= step * d1
        b -= step * db
    return (a0, a1, b)


def score(held, adapter):
    result = {}
    for group in sorted(SCENARIOS):
        subset = [s for s in held if s.group == group]
        result[group] = sum(s.label * logit(adapter, s.x) > 0 for s in subset) / len(subset)
    return result


class Loop:
    def __init__(self, db_path):
        self.db = sqlite3.connect(db_path, isolation_level=None)
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("""CREATE TABLE IF NOT EXISTS rounds(
          sequence INTEGER PRIMARY KEY, tag TEXT UNIQUE NOT NULL,
          inputs TEXT NOT NULL, receipt TEXT NOT NULL, promoted INTEGER NOT NULL)""")

    def close(self):
        self.db.close()

    def active(self):
        row = self.db.execute("SELECT receipt FROM rounds WHERE promoted=1 ORDER BY sequence DESC LIMIT 1").fetchone()
        if not row:
            return None, (0.0, 1.0, 0.0)
        record = json.loads(row[0])
        return record["candidate"], tuple(record["adapter"])

    def run(self, tag, train, held):
        train, held = tuple(train), tuple(held)
        validate(train, held)
        train_id = digest([dc.asdict(s) for s in train])
        eval_id = digest([dc.asdict(s) for s in held])
        inputs = digest([POLICY, BASE, train_id, eval_id])
        self.db.execute("BEGIN IMMEDIATE")
        try:
            old = self.db.execute("SELECT inputs, receipt FROM rounds WHERE tag=?", (tag,)).fetchone()
            if old:
                if inputs != old[0]:
                    raise ValueError("Round ID reused with different inputs")
                result = json.loads(old[1])
            else:
                parent, adapter = self.active()
                candidate = train_adapter(train, adapter)
                before, after = score(held, adapter), score(held, candidate)
                if after["old-task"] < before["old-task"]:
                    reason = "old_task_regression"
                elif after["new-task"] <= before["new-task"]:
                    reason = "no_new_task_gain"
                else:
                    reason = "synthetic_gate_pass"
                promoted = reason == "synthetic_gate_pass"
                version = digest([POLICY, parent, inputs, candidate])
                result = {"round": tag, "parent": parent or "V0", "candidate": version,
                          "active": version if promoted else parent or "V0",
                          "train_manifest": train_id, "eval_manifest": eval_id,
                          "before": before, "after": after, "promoted": promoted,
                          "reason": reason, "adapter": list(candidate), "mode": "synthetic_no_motor"}
                self.db.execute("INSERT INTO rounds(tag, inputs, receipt, promoted) VALUES(?,?,?,?)",
                                (tag, inputs, json.dumps(result, sort_keys=True, allow_nan=False), promoted))
            self.db.execute("COMMIT")
            return result
        except BaseException:
            self.db.execute("ROLLBACK")
            raise


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", type=Path, required=True)
    args = parser.parse_args()
    loop = Loop(args.state)
    try:
        eval_set = fixture("held")
        for tag, bad in (("clean", False), ("bad-labels", True), ("next-collection", False)):
            receipt = loop.run(tag, fixture("train", bad=bad), eval_set)
            print(json.dumps(receipt, sort_keys=True))
    finally:
        loop.close()


if __name__ == "__main__":
    main()
