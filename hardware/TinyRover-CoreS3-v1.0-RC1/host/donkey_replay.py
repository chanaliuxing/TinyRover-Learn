"""Offline Donkey Car KerasLinear replay. No vehicle or release interface."""

import argparse
import io
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image

from policy import ACTIONS, allowed, canon, digest, fit, infer
from train import examples

IMAGE_SIZE = (160, 120)
CONFIDENCE = 0.80
IDENTITY_FIELDS = ("episode", "group", "split", "seq", "sha", "y")


def build_model():
    from tensorflow.keras import Model, layers

    from donkey_linear import default_n_linear

    upstream = default_n_linear(2)
    shared = upstream.get_layer("n_outputs0").input
    actions = layers.Dense(len(ACTIONS), activation="softmax", name="action")(shared)
    return Model(upstream.inputs, actions, name="tinyrover_donkey")


def preprocess(jpeg):
    with Image.open(io.BytesIO(jpeg)) as image:
        if image.format != "JPEG" or image.size != (320, 240):
            raise ValueError("expected 320x240 JPEG")
        image = image.convert("RGB").resize(IMAGE_SIZE, Image.Resampling.BILINEAR)
        return np.asarray(image, dtype=np.float32) / 255.0


def dataset(data):
    if not data.is_dir():
        raise ValueError(f"capture directory does not exist: {data}")
    rows = [
        row
        for done in sorted(data.glob("*/DONE"))
        for row in examples(done.parent, include_replay=True)
    ]
    training = [row for row in rows if row["split"] == "train"]
    holdout = [row for row in rows if row["split"] == "eval"]
    for key in ("group", "sha", "episode"):
        if {row[key] for row in training} & {row[key] for row in holdout}:
            raise ValueError(f"holdout overlap: {key}")
    return training, holdout


def coverage(rows):
    return {action: sum(row["y"] == action for row in rows) for action in ACTIONS}


def rule_predictions(rows, observe):
    action = {"observe_left": "L", "observe_right": "R"}
    return [action.get(observe(row["jpeg"], row["seq"], row["seq"]), "STOP") for row in rows]


def score(rows, predictions):
    correct = {action: 0 for action in ACTIONS}
    scenes = {}
    missed_stop = 0
    vetoes = 0
    for row, raw in zip(rows, predictions, strict=True):
        prediction = raw if allowed(raw, row["telemetry"]) else "STOP"
        vetoes += raw != prediction
        missed_stop += row["y"] == "STOP" and prediction != "STOP"
        scene = scenes.setdefault(row["group"], {"n": 0, "correct": 0})
        scene["n"] += 1
        if row["y"] == prediction:
            correct[prediction] += 1
            scene["correct"] += 1
    return dict(n=len(rows), correct=sum(correct.values()), by_action=correct,
                by_scene=scenes, missed_stop=missed_stop, vetoes=vetoes)


def verdict(cnn, baselines):
    ceiling = max(base["correct"] for base in baselines)
    if cnn["missed_stop"] or cnn["correct"] < ceiling:
        return "no_improvement"
    if cnn["correct"] == ceiling:
        return "tie_only"
    if any(cnn["by_action"][a] < base["by_action"][a] for base in baselines for a in ACTIONS):
        return "no_improvement"
    return "improved"


def compare(data, out, observe):
    training, holdout = dataset(data)
    train_by_action, eval_by_action = coverage(training), coverage(holdout)
    summary = dict(train=len(training), eval=len(holdout),
                   train_by_action=train_by_action, eval_by_action=eval_by_action)
    if (
        len(training) < 12 or len(holdout) < 12
        or len({row["group"] for row in training}) < 2
        or not all(train_by_action.values()) or not all(eval_by_action.values())
    ):
        return dict(status="need_demonstrations", **summary)

    from tensorflow import keras

    identity = [{k: row[k] for k in IDENTITY_FIELDS} for row in training + holdout]
    manifest = dict(actions=ACTIONS, records=identity)
    manifest_id = digest(canon(manifest))
    out.mkdir(parents=True, exist_ok=False)
    (out / "manifest.json").write_bytes(canon(manifest))
    keras.utils.set_random_seed(31)
    cnn = build_model()
    cnn.compile(optimizer=keras.optimizers.Adam(learning_rate=0.001),
                loss="sparse_categorical_crossentropy")
    x = np.stack([preprocess(row["jpeg"]) for row in training])
    y = np.array([ACTIONS.index(row["y"]) for row in training])
    cnn.fit({"img_in": x}, y, batch_size=16, epochs=8, shuffle=True, verbose=0)
    holdout_images = np.stack([preprocess(row["jpeg"]) for row in holdout])
    probabilities = cnn.predict({"img_in": holdout_images}, batch_size=16, verbose=0)
    if not np.isfinite(probabilities).all():
        raise ValueError("nonfinite CNN predictions")
    cnn_predictions = [ACTIONS[int(p.argmax())] if p.max() >= CONFIDENCE else "STOP"
                       for p in probabilities]
    softmax = fit(training)
    softmax_predictions = [
        action if confidence >= CONFIDENCE else "STOP"
        for action, confidence in (infer(softmax, row["x"]) for row in holdout)
    ]
    results = {
        "apriltag_rule": score(holdout, rule_predictions(holdout, observe)),
        "softmax": score(holdout, softmax_predictions),
        "donkey_cnn": score(holdout, cnn_predictions),
    }
    report = dict(status=verdict(results["donkey_cnn"], [results["apriltag_rule"], results["softmax"]]),
                  manifest_sha256=manifest_id, results=results, **summary)
    cnn.save(out / "donkey.keras")
    (out / "report.json").write_bytes(canon(report))
    return report


def smoke(run, limit):
    model = build_model()
    frames = []
    with (run / "events.jsonl").open() as events:
        for line in events:
            event = json.loads(line)
            if event["type"] != "frame":
                continue
            jpeg = (run / f'{event["seq"]}.jpg').read_bytes()
            if digest(jpeg) != event["sha256"]:
                raise ValueError("corrupt JPEG")
            frames.append(preprocess(jpeg))
            if len(frames) == limit:
                break
    if not frames:
        raise ValueError("capture has no frames")
    outputs = model({"img_in": np.stack(frames)}, training=False).numpy()
    if outputs.shape != (len(frames), len(ACTIONS)) or not np.allclose(outputs.sum(axis=1), 1):
        raise ValueError("invalid CNN output")
    return dict(status="replay_smoke", frames=len(frames), shape=list(outputs.shape),
                parameters=model.count_params(), trained=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    replay = modes.add_parser("smoke")
    replay.add_argument("run", type=Path)
    replay.add_argument("--frames", type=int, default=24, choices=range(1, 257), metavar="1..256")
    evaluation = modes.add_parser("compare")
    evaluation.add_argument("--data", type=Path, required=True)
    evaluation.add_argument("--out", type=Path, required=True)
    evaluation.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[3])
    args = parser.parse_args()
    if args.mode == "smoke":
        result = smoke(args.run, args.frames)
    else:
        sys.path.insert(0, str(args.repo.resolve()))
        from camera_bench import observe

        result = compare(args.data, args.out, observe)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
