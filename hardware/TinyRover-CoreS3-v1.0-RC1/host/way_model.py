"""Offline direction estimates only. See docs/Way-Model.md. Never connects to the rover."""
import argparse
import fcntl
import hashlib
import io
import json
from itertools import groupby
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np
from PIL import Image
import experience
import way_count as C
import way_exam as E
from capture_context import read_capture_context
from depth_view import OnnxEyes
from drive_labels import MASK, after, capture_ms
from event_log import open_log

SCHEMA = "way-logistic-1"
SHAPES = {"center": (384,), "basis": (384, E.PARTS), "mean": (17,), "spread": (17,), "weights": (18,)}


def require(ok, reason="invalid"):
    if not ok:
        raise ValueError(reason)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def read_run(folder, split):
    """Require positively marked floor recordings, completed and from the same session as the photo log."""
    meta = json.loads((folder / "run.json").read_bytes())
    device = meta["device"]
    name = meta["group"].strip().casefold()
    require(meta["schema"] == 1 and meta["split"] == split and not meta.get("synthetic") and not meta.get("bench")
            and name not in ("", "bench", "manual-bench", "static", "default") and device["device"].startswith("Rover-")
            and type(device["session"]) is int and device["session"] > 0 and bool(device["epoch"])
            and (folder / "DONE").is_file(), "unconfirmed")
    sidecar = folder / "context.json"
    if sidecar.exists() or sidecar.is_symlink():
        require(read_capture_context(sidecar)["purpose"] != "calibration", "unconfirmed")
    frames = {}
    with open_log(folder) as lines:
        for line in lines:
            event = json.loads(line)
            require(event.get("mode") not in ("BODY_CAL", "BODY_CALIBRATION", "WEB_BENCH") and not event.get("synthetic"))
            if event.get("type") == "frame":
                seq = event["seq"]
                require(type(seq) is int and seq >= 0 and seq not in frames
                        and all(event[k] == device[k] for k in ("epoch", "session")))
                frames[seq] = event
    rows = C.legs(folder, photos=True)
    align(rows, folder, name, device, frames)
    return rows, device["device"]


def align(rows, folder, name, device, frames):
    """Recheck the selected camera and laser rows independently, on the device clock."""
    for r in rows:
        if r["good"] is None or not r["fits"]:
            continue
        f = frames[r["seq"]]
        require(type(r["front"]) is int and type(r["status"]) is int and f["fresh"] == "fresh" and not f.get("gap") and not f["vbus"] and 0 <= r["age_ms"] <= 250)
        decision = r["decision_ms"]
        sensor = frames[r["laser_seq"]]
        mm, laser = sensor["front"]
        require(r["photo"] == f["sha256"] and r["age_ms"] == after(decision, capture_ms(f))
                and 0 < r["age_ms"] <= 250 and 0 < after(decision, f["ms"]) <= 250
                and sensor["fresh"] == "fresh" and not sensor["gap"] and sensor["vbus"] == 0
                and mm == r["front"] and sensor["front_status"] == r["status"]
                and type(laser) is int and laser == r["laser_ms"] and 0 <= laser <= MASK
                and 0 <= after(sensor["ms"], laser) and 0 < after(decision, sensor["ms"]) <= 250
                and 0 < after(decision, laser) < 220, "unconfirmed")
        r.update(capture=folder.name, folder=folder, place=digest(["place", name]),
                 session=digest(["session", device["epoch"], device["session"]]), photo=f["sha256"])


def sufficient_places(root, state):
    """No JPEGs or inference while ordinary practice lacks a separate exam."""
    places = set()
    for folder in C.recordings([root]):
        if folder.is_symlink() or not any((folder / k).is_file() for k in ("DONE", "EXPERIENCE_CLOSED")):
            continue
        try:
            if (folder / "events.jsonl").is_symlink() or (folder / "events.jsonl.gz").is_symlink():
                continue
            with open_log(folder) as lines:
                for line in lines:
                    if '"floor_context"' in line and (ctx := experience.identity(json.loads(line))):
                        if digest(["place", ctx["place"]]) not in state["held"]:
                            places.add(ctx["place"])
        except C.BROKEN:
            continue
    return (sum(p < "N" for p in places) >= C.LEAST_GROUPS + 1
            and sum(p >= "N" for p in places) >= C.LEAST_GROUPS)


def chronological(batches, state, eyes=None):
    """Take whole visits. Stop growing each training batch once its minimum is met.
    Later visits to the same rooms must not move the cutoff past the new place or the exam.
    """
    end, groups = 0, {}
    old, recent, test = result = [[], [], []]
    for selected, rows in zip(result, batches):
        previous = None
        for _, group in groupby(sorted(rows, key=lambda r: r["wall"]), lambda r: r["capture"]):
            visit = list(group)
            place = visit[0]["place"]
            if len({r["place"] for r in visit}) != 1:
                continue
            if place != previous and visit[0]["wall"] - end < C.APART_S:
                continue
            if eyes is not None:
                # Screen before freezing cutoffs. Keep the descriptors for the exact same fit.
                for row in visit:
                    row["_description"] = describe(row, eyes)
                visit = [row for row in visit if row["_description"] is not None]
                if not visit:
                    continue
            for row in visit:
                row["g"] = groups.setdefault(place, len(groups))
            selected.extend(visit)
            end = max(end, max(r["wall"] + r["ms"]/1000 for r in visit))
            previous = place
            if selected is old and state["train"] is None and len(old) >= C.LEAST:
                if C.count(old)["enough"] and all(any(r["good"] and r["way"] == w for r in old) for w in E.ORDER):
                    break
            if selected is recent and len(old) + len(recent) >= E.GROWN * len(old):
                break
        require(selected, "short")
    return result


def nightly(root, state):
    """A–E establish the baseline. Further training uses new places only. N–Z are always withheld."""
    old, recent, test = [], [], []
    batches = [old, recent, test]
    devices = set()
    for folder in C.recordings([root]):
        try:
            runs = list(experience.closed_roams(folder, exam=None))
        except C.BROKEN:
            continue
        for ctx, events in runs:
            place = ctx["place"]
            reserved = place >= "N"
            if reserved and digest(["place", place]) in state["held"]:
                continue
            historical = (place <= "E" if state["train"] is None else
                          digest(["capture", folder.name]) in state["seen"])
            if not historical and digest(["place", place]) in state["seen"]:
                continue
            quality = experience.training_list.Pictures(folder, events)
            rows = C.usable(r for r in experience.observations(folder, events, quality) if r["kind"] == "direction")
            if rows:
                align(rows, folder, place, ctx, {e["seq"]: e for e in events if e["type"] == "frame"})
                devices.add(ctx["device"])
                (test if reserved else old if historical else recent).extend(rows)
    for i, rows in enumerate(batches):
        C.once(rows)
        batches[i] = C.usable(rows)
        require(batches[i], "short")
    require(len(devices) == 1, "different_rover")
    return batches, digest(sorted(devices))


def collect(roots):
    """Three directories of recordings. No caches: check every selected picture again."""
    devices, batches = set(), []
    for root, split in zip(roots, ("train", "train", "eval"), strict=True):
        rows = []
        for folder in C.recordings([root]):
            batch, device = read_run(folder, split)
            rows.extend(batch)
            devices.add(device)
        C.once(rows)
        used = C.usable(rows)
        require(used, "short")
        batches.append(used)
    require(len(devices) == 1)
    return batches, digest(sorted(devices))


def source(rows):
    return {r[k] for r in rows for k in ("place", "session", "photo", "capture_id")}


def inventory(rows):
    """The previous training corpus must be the next baseline, without relabelling."""
    return digest(sorted(digest([r[k] for k in ("place", "session", "photo", "capture_id", "way", "good",
                                                 "rule", "front", "status", "wall")]) for r in rows))


def partition(batches, state):
    """Group by place, with no adjacent drive, session, photo or place crossing partitions."""
    groups, used, end = {}, set(), None
    for rows in batches:
        photos, tried = {}, set()
        for r in rows:
            r["capture_id"] = digest(["capture", r["capture"]])
            # Keep counterexamples within a place. A shared image must not straddle folds.
            key = (r["photo"], r["way"], r["good"], r["outcome"])
            require(photos.setdefault(r["photo"], r["place"]) == r["place"] and key not in tried, "duplicate")
            tried.add(key)
            r["g"] = groups.setdefault(r["place"], len(groups))
        require(not used.intersection(source(rows)), "overlap")
        used.update(source(rows))
        start = min(r["wall"] for r in rows)
        require(end is None or start - end >= C.APART_S, "adjacent")
        end = max(r["wall"] + r["ms"] / 1000 for r in rows)
    old, recent, test = batches
    train = old + recent
    require(state["train"] in (None, inventory(old)), "changed_history")
    for rows in (old, train, test):
        require(C.count(rows)["enough"] and all(any(r["good"] and r["way"] == w for r in rows) for w in E.ORDER), "short")
    # A reconnect must not put a stretch on both sides of a training fold either.
    last, place, labels = None, None, {}
    for r in sorted(train, key=lambda r: r["wall"]):
        require(labels.setdefault(r["session"], r["place"]) == r["place"], "overlap")
        require(last is None or r["place"] == place or r["wall"] - last >= C.APART_S, "adjacent")
        last, place = max(last or 0, r["wall"] + r["ms"] / 1000), r["place"]
    require(not source(train).intersection(state["held"]) and not source(test).intersection(state["seen"])
            and start - state["until"] >= C.APART_S, "reused")
    require(len(train) >= E.GROWN * max(len(old), state["answers"]), "not_grown")
    return source(test), end


def describe(r, eyes):
    blob = (r["folder"] / f"{r['seq']}.jpg").read_bytes()
    require(hashlib.sha256(blob).hexdigest() == r["photo"])
    with Image.open(io.BytesIO(blob), formats=["JPEG"]) as image:
        require(image.size == (320, 240) and image.mode == "RGB")
        (depth,), (inside,) = eyes([image])
    require(inside.shape == (13, 24, 384))
    return E.describe(depth, inside, r["front"])


def features(rows, eyes):
    values = []
    for r in rows:
        item = r["_description"] if "_description" in r else describe(r, eyes)
        require(item is not None, "unclear")
        values.append(item)
    d = E.data(rows, {key: np.stack([v[key] for v in values]) for key in values[0]})
    require(all(np.isfinite(v).all() for v in d.values()))
    return d


def design(d, way, side, center, basis):
    return np.c_[E.numbers(d, way, side), (d["inner"][np.arange(len(way)), way] - center) @ basis]


def train(d):
    center, basis = E.projection(d["inner"])
    x = design(d, d["way"], d["way"], center, basis)
    mean, spread, weights = E.coefficients(x, d["y"])
    return dict(center=center, basis=basis, mean=mean, spread=spread, weights=weights)


def score(model, d, way, side):
    x = design(d, way, side, model["center"], model["basis"])
    result = np.c_[(x - model["mean"]) / model["spread"], np.ones(len(x))] @ model["weights"]
    require(np.isfinite(result).all())
    return result


def baselines(d):
    i, way, front = np.arange(len(d["way"])), d["way"], d["front"]
    lane, eyes = d["lane"][i, way], d["eyes"][i, way]
    common = np.c_[E.log(front), d["nothing"], d["fault"], way != 1, way == 2]
    return dict(front=common, rule=np.c_[E.log(lane), E.log(eyes), common], aside=d["aside"])


def holdout(train_set, test, candidate, old, current):
    """No fit, scaling or feature selection on the final exam. Compare all on identical observations."""
    y, way = test["y"], test["way"]
    mark = lambda s: E.auc(s, y)
    prep = baselines(train_set)
    baseline = {k: mark(E.fit(prep[k], train_set["y"])(v)) for k, v in baselines(test).items()}
    front, i = test["front"], np.arange(len(y))
    baseline["front"] = max(mark(front), baseline["front"])
    baseline["rule"] = max(baseline["rule"], mark(np.minimum(E.CAUTION * test["lane"][i, way], front)),
                           mark(np.minimum(test["eyes"][i, way], front)))
    learned = score(candidate, test, way, way)
    older = {"old": mark(score(old, test, way, way))}
    if current is not None:
        older["current"] = mark(score(current, test, way, way))
    turns = (way != 1) & test["dice"]
    t = {k: v[turns] for k, v in test.items()}
    require((t["y"] == 0).sum() >= E.LEAST_SIDES and t["y"].any(), "too_few_turns")
    reverse = score(candidate, test, 2 - way, way)
    drawn = E.draws(t, np.zeros(turns.sum(), int), [learned[turns], reverse[turns]])
    require(len(drawn) > 0)
    sides = float(np.mean(drawn[:, 0] > drawn[:, 1]))
    a = mark(learned)
    rng, wins = np.random.default_rng(1), 0
    for _ in range(E.SHUFFLES):
        mixed = y.copy()
        for g in np.unique(test["g"]):
            mask = test["g"] == g
            mixed[mask] = rng.permutation(y[mask])
        wins += E.auc(learned, mixed) < a
    passed = (a >= E.LEAST_AUC and a >= max(baseline["front"], baseline["rule"]) + E.MORE
              and baseline["aside"] < E.LEAST_AUC and baseline["aside"] <= a - E.MORE
              and a > max(older.values()) and wins / E.SHUFFLES > .95 and sides >= .95)
    return dict(passed=bool(passed), learned=a, **older, **baseline, sides=sides, luck_share=wins / E.SHUFFLES,
                answers=len(y), places=len(np.unique(test["g"])), turns_bad=int((t["y"] == 0).sum()),
                each={w: E.auc(learned[way == k], y[way == k]) for k, w in enumerate(E.ORDER)})


def unpack(entry):
    if entry is None:
        return None
    require(entry["exam"]["passed"] is True and entry["cv"]["word"] == "passed")
    raw = entry["parameters"]
    require(raw.keys() == SHAPES.keys())
    model = {k: np.asarray(raw[k], float) for k in SHAPES}
    for k, values in model.items():
        require(values.shape == SHAPES[k] and np.isfinite(values).all())
    require((model["spread"] > 0).all())
    return model


def read(path, depth):
    state = json.loads(path.read_bytes())
    checksum = state.pop("sha256")
    require(checksum == digest(state) and state["schema"] == SCHEMA and state["depth"] == depth, "incompatible")
    unpack(state["current"])
    unpack(state["previous"])
    return state


def store(path, state):
    """One atomic replacement for the model pair and the list of already examined places."""
    fd, temp = tempfile.mkstemp(dir=path.parent)
    temp = Path(temp)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(dict(state, sha256=digest(state)), stream, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        read(temp, state["depth"])
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def update(path, state, batches, eyes):
    old, recent, test = batches
    held, end = partition(batches, state)
    data = features(old + recent, eyes)
    cv = E.exam(data)
    state["train"] = inventory(old + recent)
    state["answers"] = len(data["y"])
    state["seen"] = sorted(source(old + recent).union(state["seen"]))
    if cv["word"] != "passed":
        store(path, state)
        return dict(status=cv["word"], cv=cv)
    candidate = train(data)
    before = train({k: v[:len(old)] for k, v in data.items()})
    check = holdout(data, features(test, eyes), candidate, before, unpack(state["current"]))
    state["seen"] = sorted(held.union(state["seen"]))
    state["until"], state["held"] = end, sorted(held.union(state["held"]))
    if check["passed"]:
        entry = dict(parameters={k: v.tolist() for k, v in candidate.items()}, cv=cv, exam=check,
                     train=state["train"], held=inventory(test))
        state["previous"], state["current"] = state["current"], entry
        state["can_back"] = True
    store(path, state)
    return dict(status="exported" if check["passed"] else "not_better", cv=cv, exam=check)


def revise(out, model, roots=None, *, night=None):
    """Call without roots to roll back once, including back to no advice after the first export."""
    path = Path(out) / "way-model.json"
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (path.parent / ".way-lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        depth = hashlib.sha256((Path(model) / "depth.onnx").read_bytes()).hexdigest()
        state = read(path, depth) if path.exists() else dict(schema=SCHEMA, depth=depth, device=None, train=None, current=None,
                previous=None, can_back=False, seen=[], held=[], answers=0, until=0)
        if roots is None and night is None:
            require(state["can_back"], "nothing_to_restore")
            state.update(current=state["previous"], previous=None, can_back=False)
            store(path, state)
            return dict(status="restored" if state["current"] else "disabled")
        if night is not None and not sufficient_places(night, state):
            return dict(status="short")
        batches, device = nightly(night, state) if night is not None else collect(roots)
        require(state["device"] in (None, device), "different_rover")
        state["device"] = device
        # Lazy to avoid starting inference at all for short batches.
        eyes = None

        def look(images):
            nonlocal eyes
            if eyes is None:
                eyes = OnnxEyes(model)
            return eyes.look(images)

        if night is not None:
            if min(len(batches[0]), len(batches[2])) < C.LEAST:
                return dict(status="short")
            batches = chronological(batches, state, look)
        return update(path, state, batches, look)


def predict(out, depth_sha256, described, front_mm, status):
    """Relative scores for one offline E.describe result. No threshold here grants permission to drive."""
    model = unpack(read(Path(out) / "way-model.json", depth_sha256)["current"])
    if model is None:
        return None
    require(type(front_mm) is int and type(status) is int)
    row = dict(front=front_mm, status=status, g=0, wall=0, good=0, way="F", rule=False,
               pictures=0, age_ms=0, since_ms=0, leg=0, capture="offline")
    for k, shape in (("lane", (3,)), ("turn", (3,)), ("inner", (3, 384)), ("eyes", (3,)), ("rough", ())):
        require(np.shape(described[k]) == shape and np.isfinite(described[k]).all())
    require(0 <= described["rough"] <= E.ROUGH)
    data = E.data([row], {k: np.asarray([v]) for k, v in described.items()})
    return {name: float(score(model, data, np.array([i]), np.array([i]))[0]) for i, name in enumerate(E.ORDER)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--examine", nargs=3, metavar=("OLD", "RECENT", "EXAM"))
    actions.add_argument("--night", type=Path)
    actions.add_argument("--back", action="store_true")
    args = parser.parse_args()
    try:
        print(json.dumps(revise(args.out, args.model, args.examine, night=args.night), allow_nan=False))
    except Exception as exc:
        # Do not print private paths, names, file contents or recordings.
        reasons = {"short", "not_grown", "overlap", "adjacent", "duplicate", "reused", "unconfirmed", "unclear",
                   "too_few_turns", "changed_history", "incompatible", "different_rover", "nothing_to_restore"}
        print(json.dumps(dict(status=str(exc) if str(exc) in reasons else "invalid")))
        if not args.night or str(exc) not in reasons or str(exc) == "incompatible":
            sys.exit(1)
