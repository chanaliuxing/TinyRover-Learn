"""Train and drive in simulation. Never talks to a vehicle.

    drive.py train OUT      learn distances from pictures of random rooms
    drive.py exam OUT       the model drives rooms it has never seen
"""
import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "host"), str(HERE.parent / "tests")]
from autopilot import Autopilot                             # noqa: E402
from freespace import build, distances, encode, loss, preprocess     # noqa: E402
from real_gate import bind                                  # noqa: E402
from world import Car, Room, teacher                        # noqa: E402

TRAIN_SEEDS, CHECK_SEEDS, EXAM_SEEDS = 10_000, 20_000, 30_000


def gates(lib, n, folder):
    """One private copy of the Gate library per car: its state is global."""
    out = []
    for i in range(n):
        copy = Path(folder) / f"gate-{os.getpid()}-{i}.so"
        shutil.copy(lib, copy)
        out.append(bind(copy))
        copy.unlink()
    return out


def run(cars, steps, choose, eyes=True):
    """Drive all cars in turns. `choose(cars, pictures)` gives (action, ms, why) per car."""
    log = [dict(why={}, refused={}, stuck=False) for _ in cars]
    for car, one in zip(cars, log):
        car.log = one
    for _ in range(steps):
        live = [c for c in cars if not c.hit and not c.log["stuck"]]
        if not live:
            break
        pictures = [c.look() if eyes else None for c in live]       # None saves drawing it
        for c, (action, ms, why) in zip(live, choose(live, pictures)):
            c.log["why"][why] = c.log["why"].get(why, 0) + 1
            if why == "stuck":
                c.log["stuck"] = True
                continue
            if action == "STOP":
                c.wait(700)
                continue
            result, on = c.step(action, ms)
            if result != "done":
                c.log["refused"][result] = c.log["refused"].get(result, 0) + 1
            if hasattr(c, "pilot"):
                c.pilot.moved(on, c.yaw if on else 0, c.telemetry())
    return log


def by_teacher(cars, pictures):
    return [(teacher(c.room, c.pose, c.telemetry()), 200, "teacher") for c in cars]


def by_range(cars, pictures):
    """No camera: straight on, and back away when the range sensor says so."""
    out = []
    for c in cars:
        near = 0 < c.front[0] < 400
        out.append(("BL" if near and c.rear[0] >= 330 else "STOP" if near else "F", 200, "range"))
    return out


def by_model(model):
    def choose(cars, pictures):
        out = []
        for c, ahead in zip(cars, distances(model, pictures)):
            if not hasattr(c, "pilot"):
                c.pilot = Autopilot()
            out.append(c.pilot.decide(ahead, c.telemetry()))
        return out
    return choose


def by_truth(cars, pictures):
    """The same driver with perfect distances: shows what the network costs."""
    out = []
    for c in cars:
        if not hasattr(c, "pilot"):
            c.pilot = Autopilot()
        out.append(c.pilot.decide(np.clip(c.room.profile(c.pose), .05, 3), c.telemetry()))
    return out


def views(job):
    """Pictures and true distances from random places in one room."""
    seed, n = job
    room, x, y = Room(seed), [], []
    while len(x) < n:
        r = room.rng
        pose = np.array([r.uniform(.1, room.w - .1), r.uniform(.1, room.h - .1), r.uniform(-np.pi, np.pi)])
        if room.clearance(pose) > .015:
            x.append(preprocess(room.picture(pose)))
            y.append(encode(room.profile(pose)))
    return np.stack(x), np.stack(y)


def train(a):
    import multiprocessing
    from tensorflow import keras
    keras.utils.set_random_seed(31)
    began = time.time()
    say = lambda **k: print(json.dumps(dict(k, s=round(time.time() - began))), flush=True)
    with multiprocessing.get_context("spawn").Pool(5) as pool:
        x, y = map(np.concatenate, zip(*pool.imap(views, [(TRAIN_SEEDS + i, 6) for i in range(a.rooms * 60)], 16)))
        cx, cy = map(np.concatenate, zip(*pool.imap(views, [(CHECK_SEEDS + i, 6) for i in range(100)], 16)))
    x, y = np.concatenate([x, x[:, :, ::-1]]), np.concatenate([y, y[:, ::-1]])
    say(stage="pictures", train=len(x), unseen=len(cx))
    model = build()
    steps = a.epochs * (len(x) // 64)
    model.compile(optimizer=keras.optimizers.Adam(keras.optimizers.schedules.CosineDecay(2e-3, steps)), loss=loss)
    for n in range(a.epochs):
        h = model.fit(x, y, batch_size=64, epochs=1, verbose=0)
        if n % 3 == 2 or n == a.epochs - 1:
            p = np.exp(model.predict(cx, batch_size=64, verbose=0))
            t = np.exp(cy)
            close = t < 1
            say(epoch=n + 1, loss=round(h.history["loss"][0], 4),
                close_error_cm=round(float(np.median(np.abs(p - t)[close]) * 100), 1),
                close_seen_as_far=round(float(np.mean(p[close] > 1.5 * t[close] + .05)), 4))
    model.save(a.out / "freespace.keras")


CASES = dict(model=dict(), teacher=dict(), truth=dict(), range_only=dict(), weak_battery=dict(battery=.5),
             short_sight=dict(reach=1300), firmware_today=dict(reach=1300, open_ok=False))


def examine(job):
    a, key = job
    options, name = CASES[key], key if key in ("teacher", "range_only", "truth") else "model"
    if name == "model":
        from tensorflow import keras
        choose = by_model(keras.models.load_model(a.out / "freespace.keras", compile=False, safe_mode=True))
    else:
        choose = dict(teacher=by_teacher, range_only=by_range, truth=by_truth)[name]
    cars = [Car(Room(EXAM_SEEDS + a.first + i), x, **options) for i, x in enumerate(gates(a.gate, a.rooms, "/tmp"))]
    recent = {id(c): [] for c in cars}

    def watch(live, pictures):
        out = choose(live, pictures)
        for c, (action, ms, why) in zip(live, out):
            recent[id(c)] = recent[id(c)][-5:] + [[action, why, teacher(c.room, c.pose, c.telemetry()),
                                                  c.front[0], c.rear[0], round(float(c.room.clearance(c.pose)), 2)]]
        return out
    log = run(cars, a.steps, watch, eyes=name == "model")
    total = lambda k: {x: sum(one[k].get(x, 0) for one in log) for x in {x for one in log for x in one[k]}}
    pictures, minutes = sum(c.pictures for c in cars), sum(c.now - 100_000 for c in cars) / 60000
    return key, dict(
        rooms=len(cars), crashed=sum(bool(c.hit) for c in cars), stuck=sum(one["stuck"] for one in log),
        range_stops=sum(c.range_stops for c in cars), cells=sum(c.covered() for c in cars),
        steps=sum(len(c.trail) - 1 for c in cars), pictures_per_s=round(pictures / minutes / 60, 2),
        why=total("why"), refused=total("refused"),
        ends=[[EXAM_SEEDS + a.first + i, "crash" if c.hit else "stuck", recent[id(c)]]
              for i, (c, one) in enumerate(zip(cars, log)) if c.hit or one["stuck"]])


def exam(a):
    import multiprocessing
    with multiprocessing.get_context("spawn").Pool(3) as pool:
        report = {}
        for key, one in pool.imap_unordered(examine, [(a, key) for key in a.cases or CASES]):
            report[key] = one
            print(key, json.dumps({k: v for k, v in one.items() if k != "ends"}), flush=True)
    (a.out / "exam.json").write_text(json.dumps(report))
    if not {"model", "teacher"} <= set(report):
        return
    mine, best = report["model"], report["teacher"]
    report["passed"] = mine["crashed"] == 0 and mine["cells"] >= .7 * best["cells"]
    print("PASSED" if report["passed"] else "FAILED", flush=True)
    (a.out / "exam.json").write_text(json.dumps(report))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("train", "exam"))
    p.add_argument("out", type=Path)
    p.add_argument("--gate", type=Path, required=True, help="tests/real_gate.py built for this Linux")
    p.add_argument("--rooms", type=int, default=20)
    p.add_argument("--steps", type=int, default=150)
    p.add_argument("--first", type=int, default=0, help="exam: skip this many rooms, for a fresh set")
    p.add_argument("--cases", nargs="*", choices=CASES)
    p.add_argument("--epochs", type=int, default=15)
    a = p.parse_args()
    dict(train=train, exam=exam)[a.mode](a)
