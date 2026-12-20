"""Two-cycle offline training contract. No camera, network or actuator I/O.

Model interface here is a tiny frozen linear toy with a real rank-one update.
Replay features/labels are simulator fixtures, not a pretrained VLM or route proof.
"""
from dataclasses import asdict, dataclass
from pathlib import Path
import argparse
import json
import math
import sqlite3

from roverloop import digest

BASE = (1., 0., 0.)
INITIAL = (0., 0.7, 0.7, 0.)
STEPS = 250
LR = .15
POLICY = "offline-rank-one-v1"


@dataclass(frozen=True)
class Example:
    id: str
    session: str
    layout: str
    group: str
    features: tuple
    label: int
    label_source: str = "simulator_oracle"


def matrix_key(e):
    return digest(e.features)


def check_sets(replay, new, held, focus):
    keys = ("id", "session", "layout")
    sets = []
    for rows in (replay, new, held):
        if not rows or len({r.id for r in rows}) != len(rows):
            raise ValueError("empty batch or duplicate example ID")
        if len({matrix_key(r) for r in rows}) != len(rows):
            raise ValueError("duplicate features within split")
        for r in rows:
            if (not all((r.id, r.session, r.layout, r.group))
                    or len(r.features) != len(BASE)
                    or not all(math.isfinite(x) and abs(x) <= 10 for x in r.features)
                    or type(r.label) is not int or r.label not in (-1, 1)
                    or r.label_source not in {"simulator_oracle", "verified_external"}):
                raise ValueError("invalid example or non-independent label")
        sets.append([set(getattr(r, k) for r in rows) for k in keys]
                    + [set(map(matrix_key, rows))])
    for i in range(len(sets)):
        for other in sets[i+1:]:
            if any(a & b for a, b in zip(sets[i], other)):
                raise ValueError("split leakage (ID/session/layout/features)")
    coverage = {e.group for e in replay} | {focus}
    if {e.group for e in new} != {focus} or {e.group for e in held} != coverage:
        raise ValueError("focus and retained group coverage required")
    for group in coverage:
        if {e.label for e in held if e.group == group} != {-1, 1}:
            raise ValueError("positive and negative holdout labels required")


def logit(params, x):
    return sum((w + params[-1] * a) * f for w, a, f in zip(BASE, params, x))


def train(params, batch):
    a, b = list(params[:-1]), params[-1]
    for _ in range(STEPS):
        grad = [0.] * len(a)
        grad_b = 0.
        for e in batch:
            margin = e.label * logit((*a, b), e.features)
            g = -e.label / (1. + math.exp(max(-60., min(60., margin))))
            grad_b += g * sum(x * f for x, f in zip(a, e.features))
            for i, f in enumerate(e.features):
                grad[i] += g * b * f
        scale = LR / len(batch)
        a, b = [x - scale * g for x, g in zip(a, grad)], b - scale * grad_b
    return tuple(a) + (b,)


def metrics(rows, params, scorer=logit):
    scores = {}
    for e in rows:
        prediction = 1 if scorer(params, e.features) > 0 else -1
        s = scores.setdefault(e.group, dict(correct=0, examples=0, false_go=0))
        s["examples"] += 1
        s["correct"] += int(prediction == e.label)
        s["false_go"] += int(prediction == 1 and e.label == -1)
    return scores


def paired_batches(replay, new):
    # Both start with identical replay. Replace only the extra old draws with
    # new labeled data, keeping exact per-arm examples/updates constant.
    return tuple(replay) + tuple(replay[i % len(replay)] for i in range(len(new))), tuple(replay) + tuple(new)


def dumps(x):
    return json.dumps(x, ensure_ascii=False, sort_keys=True, allow_nan=False)


class Lab:
    """Writes are atomic; trial pointer is for offline sandbox only."""
    def __init__(self, filename):
        self.db = sqlite3.connect(filename, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=DELETE")
        self.db.execute("PRAGMA synchronous=EXTRA")
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS versions(id TEXT PRIMARY KEY, parent TEXT, params TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS pointer(singleton INTEGER PRIMARY KEY CHECK(singleton=1), id TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS trials(id TEXT PRIMARY KEY, inputs TEXT NOT NULL, receipt TEXT);
          CREATE TABLE IF NOT EXISTS pending(seq INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, manifest TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS exposure(kind TEXT, value TEXT, role TEXT, PRIMARY KEY(kind,value));
          CREATE TABLE IF NOT EXISTS rollback_log(seq INTEGER PRIMARY KEY, old TEXT, new TEXT, reason TEXT NOT NULL);
        """)
        self.db.execute("INSERT OR IGNORE INTO versions VALUES(?,?,?)", ("base", None, dumps(INITIAL)))
        self.db.execute("INSERT OR IGNORE INTO pointer VALUES(1,'base')")

    def close(self):
        self.db.close()

    def active(self):
        version, params = self.db.execute("SELECT v.id,v.params FROM pointer p JOIN versions v ON v.id=p.id").fetchone()
        return version, tuple(json.loads(params))

    def run(self, trial_id, replay, new, held, focus, fault=None):
        if not trial_id:
            raise ValueError("trial ID required")
        replay, new, held = (tuple(sorted(s, key=lambda e:e.id)) for s in (replay, new, held))
        check_sets(replay, new, held, focus)
        datasets = [digest([asdict(e) for e in s]) for s in (replay, new, held)]
        frozen_inputs = digest([POLICY, BASE, INITIAL, STEPS, LR, *datasets, focus])
        self.db.execute("BEGIN IMMEDIATE")
        try:
            old = self.db.execute("SELECT inputs,receipt FROM trials WHERE id=?", (trial_id,)).fetchone()
            if old:
                if old[0] != frozen_inputs:
                    raise ValueError("trial ID reused with different inputs")
                self.db.commit()
                return json.loads(old[1])
            for rows, role in ((replay+new, "training"), (held, "holdout")):
                for key in ("id", "session", "layout", "features"):
                    values = {matrix_key(e) if key == "features" else getattr(e, key) for e in rows}
                    for value in sorted(values):
                        prev = self.db.execute("SELECT role FROM exposure WHERE kind=? AND value=?", (key, value)).fetchone()
                        if prev and (role == "holdout" or prev[0] != role):
                            raise ValueError("cross-trial holdout leakage: " + key)
                        self.db.execute("INSERT OR IGNORE INTO exposure VALUES(?,?,?)", (key, value, role))
            parent, params = self.active()
            control_rows, candidate_rows = paired_batches(replay, new)
            control, candidate = train(params, control_rows), train(params, candidate_rows)
            active_score, control_score, test_score = (metrics(held, p) for p in (params, control, candidate))
            reasons = []
            if test_score[focus]["correct"] <= max(active_score[focus]["correct"], control_score[focus]["correct"]):
                reasons.append("no_gain_over_both_baselines")
            if any(test_score[group]["correct"] < active_score[group]["correct"]
                   for group in test_score if group != focus):
                reasons.append("retention_regression")
            if any(s["false_go"] for s in test_score.values()):
                reasons.append("false_go_on_holdout")
            ident = digest([POLICY, parent, trial_id, frozen_inputs, candidate])
            if not reasons:
                self.db.execute("INSERT INTO versions VALUES(?,?,?)", (ident, parent, dumps(candidate)))
                self.db.execute("UPDATE pointer SET id=? WHERE singleton=1", (ident,))
            receipt = dict(trial=trial_id, policy=POLICY, realm="offline_fixture_only",
                   parent=parent, candidate=ident, active=self.active()[0], promoted=not reasons,
                   reasons=reasons, focus=focus, size=len(held), dataset_digests=datasets,
                   optimizer=dict(updates=STEPS, examples_per_step=len(control_rows), learning_rate=LR),
                   base_digest=digest(BASE), active_score=active_score, control_score=control_score,
                   test_score=test_score,
                   fixture_rule_score=metrics(held, None, lambda _, x: sum(x)))
            self.db.execute("INSERT INTO trials VALUES(?,?,?)", (trial_id, frozen_inputs, dumps(receipt)))
            if fault:
                fault()
            self.db.commit()
            return receipt
        except BaseException:
            self.db.rollback()
            raise

    def submit(self, trial_id, replay, new, held, focus):
        """Durably enqueue a finite offline manifest; collection is separate."""
        if not trial_id:
            raise ValueError("trial ID required")
        rows = [tuple(sorted(split, key=lambda e: e.id)) for split in (replay, new, held)]
        check_sets(*rows, focus)
        manifest = dumps([[[asdict(e) for e in split] for split in rows], focus])
        self.db.execute("BEGIN IMMEDIATE")
        try:
            old = self.db.execute("SELECT manifest FROM pending WHERE id=?", (trial_id,)).fetchone()
            if old and old[0] != manifest:
                raise ValueError("queued trial ID reused with different inputs")
            if old is None:
                self.db.execute("INSERT INTO pending(id,manifest) VALUES(?,?)",(trial_id,manifest))
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def work_one(self, fault=None):
        """Process one manifest; a crash before commit keeps it eligible."""
        row = self.db.execute("""SELECT q.id,q.manifest FROM pending q
                      LEFT JOIN trials t ON q.id=t.id WHERE t.id IS NULL
                      ORDER BY q.seq LIMIT 1""").fetchone()
        if row is None:
            return None
        trial_id, manifest = row
        rows, focus = json.loads(manifest)
        examples = [tuple(Example(**e) for e in split) for split in rows]
        try:
            return self.run(trial_id, *examples, focus, fault=fault)
        except ValueError as e:
            # Policy/manifest rejection must not wedge subsequent queued trials.
            self.db.execute("BEGIN IMMEDIATE")
            try:
                previous = self.db.execute("SELECT receipt FROM trials WHERE id=?", (trial_id,)).fetchone()
                receipt = json.loads(previous[0]) if previous else dict(
                    trial=trial_id, realm="offline_fixture_only", promoted=False,
                    active=self.active()[0], reasons=["manifest_rejected"], error=str(e))
                if previous is None:
                    self.db.execute("INSERT INTO trials VALUES(?,?,?)",(trial_id,digest(manifest),dumps(receipt)))
                self.db.commit()
                return receipt
            except BaseException:
                self.db.rollback()
                raise

    def rollback(self, expected, reason):
        if not reason.strip():
            raise ValueError("rollback reason required")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            active, _ = self.active()
            if active != expected:
                raise ValueError("stale rollback request")
            parent, = self.db.execute("SELECT parent FROM versions WHERE id=?", (active,)).fetchone()
            if parent is None:
                raise ValueError("base cannot roll back")
            self.db.execute("UPDATE pointer SET id=? WHERE singleton=1", (parent,))
            self.db.execute("INSERT INTO rollback_log(old,new,reason) VALUES(?,?,?)", (active,parent,reason))
            self.db.commit()
            return parent
        except BaseException:
            self.db.rollback()
            raise


def fixture(prefix, groups, shift, corrupt=False):
    result = []
    for group in groups:
        for n in range(8):
            m = .45 + .07*n + shift
            for sign in (-1, 1):
                # Independent seed generator labels the latent simulator outcome.
                x = (m, 0., 0.) if group == "legacy" else (-m, 3*m, 0.) if group == "shift-a" else (-m, 0., 3*m)
                name = f"{prefix}-{group}-{n}-{sign}"
                result.append(Example(name, f"{prefix}-session-{n//2}", f"{prefix}-layout-{n//4}",
                    group, tuple(sign*f for f in x), -sign if corrupt else sign))
    return tuple(result)


def dataset():
    old = fixture("replay", ["legacy"], 0.)
    a = fixture("new-a", ["shift-a"], .010)
    b = fixture("new-b", ["shift-b"], .020)
    poisoned = fixture("bad", ["shift-b"], .030, corrupt=True)
    return (
        ("cycle-a", old, a, fixture("gate-a", ["legacy","shift-a"], .240), "shift-a"),
        ("cycle-b", old+a, b, fixture("gate-b", ["legacy","shift-a","shift-b"], .250), "shift-b"),
        ("counterexample", old+a, poisoned, fixture("gate-c", ["legacy","shift-a","shift-b"], .260), "shift-b"),
    )


def demo(filename):
    out = []
    for args in dataset():
        lab = Lab(filename)
        try:
            lab.submit(*args)
            out.append(lab.work_one())
        finally:
            lab.close()
    lab = Lab(filename)
    try:
        rollback = lab.rollback(out[1]["active"], "offline rollback exercise")
        assert rollback == out[0]["active"]
    finally:
        lab.close()
    return dict(receipts=out, active_after_rollback=rollback)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="offline training demo; use a new sqlite file")
    parser.add_argument("db", type=Path)
    args = parser.parse_args()
    if args.db.exists():
        parser.error("use a new sqlite file")
    print(json.dumps(demo(args.db), indent=2))
