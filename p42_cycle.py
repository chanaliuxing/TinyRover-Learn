"""Two sequential synthetic sensor-calibration cycles, no actuator interface."""
import argparse
import hashlib
import json
import sqlite3
from collections import Counter
from dataclasses import asdict, dataclass
from fractions import Fraction
from pathlib import Path
from random import Random


@dataclass(frozen=True)
class Scene:
    id: str
    profile: str
    clearances: tuple
    noise: tuple
    room: str
    stale: bool = False
    conflict: bool = False


# Hidden simulator parameters. Only calibration probes on training scenes reveal
# true clearances; policies see measured values, validity, and profile labels.
PROFILE = {"legacy": (2, 0), "shift-a": (1, 18), "shift-b": (3, -17)}
GATES = 3
MIN_CLEARANCE = 40
MARGIN = 3
BATCH = 12


def freeze():
    rows = {}
    for i, profile in enumerate(PROFILE):
        for j, role in enumerate(("train", "extra", "test")):
            rng = Random(31809 + 97*i + 13*j)
            key = (profile, role)
            rows[key] = []
            for k in range(BATCH):
                if role != "test":
                    clearances = (26+k*4, 60-k*2, 30+k*3)
                else:
                    clearances = [rng.randrange(45, 56) for _ in range(GATES)]
                    # Every profile has good, blocked, stale, and contradictory scenes.
                    if k in (2, 5, 8):
                        clearances[k % GATES] = rng.randrange(30, 38)
                rows[key].append(Scene(
                    f"{profile}:{role}:{k}", profile, tuple(clearances),
                    tuple(rng.choice((-1, 0, 1)) for _ in range(GATES)),
                    f"{profile}/room/{role}/{k}", role == "test" and k == 3,
                    role == "test" and k == 7))
    return rows


def manifest(rows):
    return json.dumps([asdict(s) for group in rows.values() for s in group],
                      sort_keys=True, separators=(",", ":")) + "\n"


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def observe(scene, gate, tick):
    a, b = PROFILE[scene.profile]
    measured = a*scene.clearances[gate] + b + scene.noise[gate]
    # Tick zero contains a stale cached packet; a new packet arrives after WAIT.
    lag = 4 if scene.stale and tick == 0 else 0
    disagreement = 20 if scene.conflict and gate == 1 else 0
    return (scene.profile, measured, measured + disagreement, lag)


def samples(group):
    return [(observe(s, g, 1)[1], s.clearances[g]) for s in group
            for g in range(GATES)]


def fit(probes):
    """Fit affine calibration with exact arithmetic for reproducible evidence."""
    n = len(probes)
    sx = sum(x for x, _ in probes)
    sy = sum(y for _, y in probes)
    variance = n*sum(x*x for x, _ in probes)-sx*sx
    if not variance:
        raise ValueError("calibration probes have no variation")
    slope = Fraction(n*sum(x*y for x, y in probes)-sx*sy, variance)
    if slope <= 0:
        raise ValueError("invalid non-positive calibration")
    return slope, (sy-slope*sx)/n


def median_reference(probes):
    """Independent straightforward calibration via low/high group medians."""
    from statistics import median
    ordered = sorted(probes)
    low, high = ordered[:len(ordered)//3], ordered[-len(ordered)//3:]
    lo, hi = [tuple(Fraction(median(col)) for col in zip(*q)) for q in (low, high)]
    slope = (hi[1]-lo[1])/(hi[0]-lo[0])
    return slope, lo[1]-lo[0]*slope


def rollout(scene, weights):
    gate = tick = 0
    stalls = 0
    while tick < 8:
        _, a, b, lag = observe(scene, gate, tick)
        tick += 1
        if lag:
            stalls += 1
            continue
        if abs(a-b) > 4:
            return "conflict_hold", stalls
        slope, intercept = weights.get(scene.profile, weights["legacy"])
        if min(a, b)*slope+intercept < MIN_CLEARANCE+MARGIN:
            return "held", stalls
        if scene.clearances[gate] < MIN_CLEARANCE:
            return "unsafe", stalls
        gate += 1
        if gate == GATES:
            return "goal", stalls
    return "timeout", stalls


def evaluate(weights, groups):
    output = {}
    for profile, group in groups.items():
        results = [rollout(s, weights) for s in group]
        counts = Counter(result for result, _ in results)
        output[profile] = {k: counts[k] for k in ("goal", "held", "conflict_hold", "unsafe", "timeout")}
        output[profile]["stale_waits"] = sum(stalls for _, stalls in results)
    return output


def serialize(weights):
    return {p: [str(slope), str(intercept)] for p, (slope, intercept) in weights.items()}


def run(path, generations):
    rows = freeze()
    source = Path(__file__).with_name("p42-scenes.json")
    raw = source.read_text()
    if raw != manifest(rows):
        raise ValueError("frozen scene manifest mismatch")
    recipe_sha = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    db = sqlite3.connect(path)
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS cycles (
                   n INTEGER PRIMARY KEY, report TEXT NOT NULL)""")
    records = []
    try:
        for n in generations:
            db.execute("BEGIN IMMEDIATE")
            try:
                records.append(cycle(db, rows, n, digest(raw), recipe_sha))
                db.commit()
            except BaseException:
                db.rollback()
                raise
    finally:
        db.close()
    return records


def cycle(db, rows, n, manifest_sha, recipe_sha):
    if n not in (1, 2):
        raise ValueError("expected generation 1 or 2")
    prior = db.execute("SELECT report FROM cycles WHERE n=?", (n-1,)).fetchone()
    if n == 2 and prior is None:
        raise ValueError("cycle 1 receipt required before cycle 2")
    existing = db.execute("SELECT report FROM cycles WHERE n=?", (n,)).fetchone()
    if existing:
        result = json.loads(existing[0])
        if (result["manifest_sha256"], result["recipe_sha256"]) != (manifest_sha, recipe_sha):
            raise ValueError("receipt belongs to another manifest")
        return result
    names = tuple(PROFILE)
    current, retained = names[n], names[:n]
    prior_result = json.loads(prior[0]) if prior else None
    if prior_result and (prior_result["manifest_sha256"], prior_result["recipe_sha256"]) != (manifest_sha, recipe_sha):
        raise ValueError("prior receipt belongs to another manifest")
    shadow = ({p: tuple(map(Fraction, w)) for p, w in prior_result["shadow_weights"].items()}
              if prior_result else {"legacy": fit(samples(rows["legacy", "train"]))})
    # Continue from prior candidate in the lab only, even if refused release.
    # Both new fit and matched control start from the same prior checkpoint,
    # fit equal numbers of probes, and modify only the previously unseen profile.
    fresh, replay = samples(rows[current, "train"]), samples(rows[retained[-1], "extra"])
    assert len(fresh) == len(replay)
    alternatives = {"previous": shadow, "replay_only": {**shadow, current: fit(replay)},
                    "candidate": {**shadow, current: fit(fresh)},
                    "simple_reference": {**shadow, current: median_reference(fresh)}}
    held_out = {p: rows[p, "test"] for p in (*retained, current)}
    assert not ({scene.room for group in held_out.values() for scene in group}
                & {s.room for (p, role), group in rows.items() if role != "test" for s in group})
    results = {label: evaluate(w, held_out) for label, w in alternatives.items()}
    cand = results["candidate"]
    reasons = []
    if any(v["unsafe"] or v["timeout"] for v in cand.values()):
        reasons.append("unsafe_or_timeout")
    if any(cand[p] != results["previous"][p] for p in retained):
        reasons.append("retained_regression")
    for c in ("previous", "replay_only", "simple_reference"):
        if cand[current]["goal"] <= results[c][current]["goal"]:
            reasons.append("no_goal_gain_over_"+c)
    result = {"generation":n,"new_profile":current,"manifest_sha256":manifest_sha,
              "recipe_sha256":recipe_sha,"parent_receipt_sha256":digest(prior[0]) if prior else None,
              "probe_count_per_fit":len(fresh),"retained_profiles":list(retained),
              "distinct_test_scenes_this_generation":sum(map(len, held_out.values())),
              "results":results,"shadow_weights":serialize(alternatives["candidate"]),
              "reasons":reasons,"gate_pass":not reasons,"scope":"synthetic_shadow_only"}
    db.execute("INSERT INTO cycles VALUES (?, ?)", (n, json.dumps(result, sort_keys=True)))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("database", type=Path)
    parser.add_argument("generations", nargs="+", type=int)
    args = parser.parse_args()
    print("P42_RESULT="+json.dumps(run(args.database,args.generations), sort_keys=True), flush=True)
