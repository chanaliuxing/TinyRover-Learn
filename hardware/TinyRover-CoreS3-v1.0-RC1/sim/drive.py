"""Demonstrate, train and drive in simulation. Never talks to a vehicle.

    drive.py train OUT      teacher demonstrations, one corrected round, model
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
from donkey_replay import build_model, preprocess           # noqa: E402
from policy import ACTIONS                                  # noqa: E402
from real_gate import bind                                  # noqa: E402
from world import Car, Room, teacher                        # noqa: E402

TRAIN_SEEDS, CHECK_SEEDS, EXAM_SEEDS = 10_000, 20_000, 30_000
MIRROR = {"FL": "FR", "FR": "FL", "BL": "BR", "BR": "BL", "L": "R", "R": "L"}
CLASSES = len(ACTIONS)


def gates(lib, n, folder):
    """One private copy of the Gate library per car: its state is global."""
    out = []
    for i in range(n):
        copy = Path(folder) / f"gate-{os.getpid()}-{i}.so"
        shutil.copy(lib, copy)
        out.append(bind(copy))
        copy.unlink()
    return out


def predict(model, pictures):
    x = np.stack([preprocess(p) for p in pictures])
    return model({"img_in": x}, training=False).numpy()


def run(cars, steps, choose, noise=0, collect=None, seed=0):
    """Drive all cars in turns. `choose(cars, pictures)` gives (action, ms, why) per car."""
    rng = np.random.default_rng(seed)
    log = [dict(why={}, refused={}, stuck=False) for _ in cars]
    for car, one in zip(cars, log):
        car.log = one
    for _ in range(steps):
        live = [c for c in cars if not c.hit and not c.log["stuck"]]
        if not live:
            break
        pictures = [c.look() for c in live]
        if collect is not None:
            for c, p in zip(live, pictures):
                collect.append((p, teacher(c.room, c.pose, c.telemetry())))
        for c, (action, ms, why) in zip(live, choose(live, pictures)):
            c.log["why"][why] = c.log["why"].get(why, 0) + 1
            if why == "stuck":
                c.log["stuck"] = True
                continue
            if noise and rng.random() < noise:
                action, ms = str(rng.choice(["F", "FL", "FR", "BL", "BR"])), 200
            if action == "STOP":
                c.wait(700)
                continue
            result, on = c.step(action, ms)
            if result != "done":
                c.log["refused"][result] = c.log["refused"].get(result, 0) + 1
            if hasattr(c, "pilot"):
                c.pilot.moved(on, c.telemetry())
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
        for c, p in zip(cars, predict(model, pictures)):
            if not hasattr(c, "pilot"):
                c.pilot = Autopilot()
            out.append(c.pilot.decide(p, c.telemetry()))
        return out
    return choose


def fit(model, rows, epochs, rate):
    from tensorflow import keras
    x = np.stack([preprocess(p) for p, _ in rows]).astype(np.float16)
    x = np.concatenate([x, x[:, :, ::-1]])
    names = [a for _, a in rows] + [MIRROR.get(a, a) for _, a in rows]
    y = np.array([ACTIONS.index(a) for a in names])
    count = np.bincount(y, minlength=CLASSES)
    weight = {i: float((len(y) / max(1, n) / (count > 0).sum()) ** .5) for i, n in enumerate(count)}
    model.compile(optimizer=keras.optimizers.Adam(rate), loss="sparse_categorical_crossentropy", metrics=["accuracy"])
    h = model.fit({"img_in": x}, y, batch_size=64, epochs=epochs, class_weight=weight, shuffle=True, verbose=0)
    return dict(images=len(x), labels={a: int(n) for a, n in zip(ACTIONS, count) if n},
                accuracy=round(h.history["accuracy"][-1], 3))


def agreement(model, rows):
    p = np.concatenate([predict(model, [r[0] for r in rows[i:i + 64]]) for i in range(0, len(rows), 64)])
    return round(float(np.mean([ACTIONS[int(a.argmax())] == b for a, (_, b) in zip(p, rows)])), 3)


def train(a):
    from tensorflow import keras
    keras.utils.set_random_seed(31)
    began = time.time()
    say = lambda **k: print(json.dumps(dict(k, s=round(time.time() - began))), flush=True)
    g = gates(a.gate, a.rooms, a.out)
    fleet = lambda first: [Car(Room(first + i), x) for i, x in enumerate(g)]
    rows, check = [], []
    run(fleet(TRAIN_SEEDS), a.steps, by_teacher, .25, rows, 1)
    say(stage="demonstrations", pictures=len(rows))
    run(fleet(CHECK_SEEDS)[:8], 25, by_teacher, .25, check, 2)
    model = build_model()
    say(stage="first model", **fit(model, rows, a.epochs, 1e-3), unseen=agreement(model, check))
    for n in range(1, a.rounds + 1):
        # It drives and errs; the teacher labels what it saw. On the real car a person does this.
        run(fleet(TRAIN_SEEDS + 1000 * n), a.steps, by_model(model), .08, rows, 2 + n)
        say(stage=f"corrected {n}", pictures=len(rows), **fit(model, rows, a.epochs, 5e-4),
            unseen=agreement(model, check))
    model.save(a.out / "drive.keras")


def exam(a):
    from tensorflow import keras
    model = keras.models.load_model(a.out / "drive.keras", compile=False, safe_mode=True)
    g = gates(a.gate, a.rooms, a.out)
    drivers = dict(teacher=by_teacher, range_only=by_range, model=by_model(model))
    report = {}
    cases = dict(model=dict(), teacher=dict(), range_only=dict(), weak_battery=dict(battery=.5),
                 short_sight=dict(reach=1300), firmware_today=dict(reach=1300, open_ok=False))
    for key, options in cases.items():
        name = key if key in drivers else "model"
        cars = [Car(Room(EXAM_SEEDS + i), x, **options) for i, x in enumerate(g)]
        log = run(cars, a.steps, drivers[name])
        total = lambda key: {k: sum(one[key].get(k, 0) for one in log) for k in {k for one in log for k in one[key]}}
        report[key] = dict(
            rooms=len(cars), crashed=sum(c.hit for c in cars), stuck=sum(one["stuck"] for one in log),
            range_stops=sum(c.range_stops for c in cars),
            cells=sum(c.covered() for c in cars), steps=sum(len(c.trail) - 1 for c in cars),
            pictures=sum(c.pictures for c in cars), minutes=round(sum(c.now - 100_000 for c in cars) / 60000, 1),
            why=total("why"), refused=total("refused"),
            crashed_seeds=[EXAM_SEEDS + i for i, c in enumerate(cars) if c.hit])
        report[key]["pictures_per_s"] = round(report[key]["pictures"] / report[key]["minutes"] / 60, 2)
        print(key, json.dumps(report[key]), flush=True)
    main, best = report["model"], report["teacher"]
    report["passed"] = main["crashed"] == 0 and main["cells"] >= .7 * best["cells"]
    print("PASSED" if report["passed"] else "FAILED", flush=True)
    (a.out / "exam.json").write_text(json.dumps(report, indent=1))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("train", "exam"))
    p.add_argument("out", type=Path)
    p.add_argument("--gate", type=Path, required=True, help="tests/real_gate.py built for this Linux")
    p.add_argument("--rooms", type=int, default=20)
    p.add_argument("--steps", type=int, default=150)
    p.add_argument("--rounds", type=int, default=2)
    p.add_argument("--epochs", type=int, default=8)
    a = p.parse_args()
    dict(train=train, exam=exam)[a.mode](a)
