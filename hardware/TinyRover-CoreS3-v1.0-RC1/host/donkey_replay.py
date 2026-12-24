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
IDENTITY_FIELDS = ("episode", "group", "split", "seq", "sha", "y", "camera_rotation")
REPO = Path(__file__).resolve().parents[3]
SEED, EPOCHS, BATCH_SIZE = 31, 8, 16
LEARNING_RATE, LORA_RATE, LORA_RANK = 0.001, 0.0003, 4
LORA_LAYERS = ("dense_1", "dense_2", "action")


class FrozenInputChanged(ValueError):
    pass


def build_model():
    from tensorflow.keras import Model, layers

    from donkey_linear import default_n_linear

    upstream = default_n_linear(2)
    shared = upstream.get_layer("n_outputs0").input
    actions = layers.Dense(len(ACTIONS), activation="softmax", name="action")(shared)
    return Model(upstream.inputs, actions, name="tinyrover_donkey")


def incremental_model(prior):
    model = build_model()
    model.set_weights(prior.get_weights())
    for layer in model.layers:
        layer.trainable = layer.name in LORA_LAYERS
        if layer.trainable:
            layer.enable_lora(LORA_RANK)
            layer.bias.trainable = False
    return model


def fold_adapters(model, images):
    folded = build_model()
    for target in folded.layers:
        if not target.weights:
            continue
        layer = model.get_layer(target.name)
        weights = ([np.asarray(layer.kernel), np.asarray(layer.bias)]
                   if layer.name in LORA_LAYERS else layer.get_weights())
        target.set_weights(weights)
    before = model.predict({"img_in": images}, batch_size=BATCH_SIZE, verbose=0)
    after = folded.predict({"img_in": images}, batch_size=BATCH_SIZE, verbose=0)
    if not np.allclose(before, after, rtol=1e-5, atol=1e-6):
        raise ValueError("folded candidate differs from LoRA candidate")
    return folded


def preprocess(jpeg):
    with Image.open(io.BytesIO(jpeg)) as image:
        if image.format != "JPEG" or image.size != (320, 240):
            raise ValueError("expected 320x240 JPEG")
        image = image.convert("RGB").resize(IMAGE_SIZE, Image.Resampling.BILINEAR)
        return np.asarray(image, dtype=np.float32) / 255.0


def dataset(data, records=None):
    if not data.is_dir():
        raise ValueError(f"capture directory does not exist: {data}")
    selection = None
    if records is None:
        folders = [done.parent for done in sorted(data.glob("*/DONE"))]
    else:
        selection = {(row["episode"], row["seq"]) for row in records}
        episodes = sorted({row["episode"] for row in records})
        if any(not name or name in (".", "..") or Path(name).name != name for name in episodes):
            raise ValueError("invalid frozen episode path")
        folders = [data / name for name in episodes]
        for folder in folders:
            if not (folder / "DONE").is_file():
                raise FileNotFoundError(f"frozen recording unavailable: {folder.name}")
    rows = [
        row
        for folder in folders
        for row in examples(folder, include_replay=True)
        if selection is None or (row["episode"], row["seq"]) in selection
    ]
    training = [row for row in rows if row["split"] == "train"]
    holdout = [row for row in rows if row["split"] == "eval"]
    for key in ("group", "sha", "episode"):
        if {row[key] for row in training} & {row[key] for row in holdout}:
            raise ValueError(f"holdout overlap: {key}")
    return training, holdout


def coverage(rows):
    return {action: sum(row["y"] == action for row in rows) for action in ACTIONS}


def inspection(training, holdout):
    return dict(train=len(training), eval=len(holdout),
                train_by_action=coverage(training), eval_by_action=coverage(holdout))


def has_demonstrations(summary, training):
    return (
        summary["train"] >= 12 and summary["eval"] >= 12
        and len({row["group"] for row in training}) >= 2
        and all(summary["train_by_action"].values()) and all(summary["eval_by_action"].values())
    )


def validate_routes(routes):
    if not isinstance(routes, dict) or set(routes) != {"old", "new"} or any(
        not isinstance(names, list) or not names
        or any(not isinstance(name, str) or not name.strip() for name in names)
        for names in routes.values()
    ):
        raise ValueError("route plan requires nonempty old and new group lists")
    old, new = set(routes["old"]), set(routes["new"])
    if old & new:
        raise ValueError("old and new parts of the route plan must be disjoint")
    return {"old": sorted(old), "new": sorted(new)}


def freeze(training, holdout, routes=None, reference=None):
    if routes is not None:
        routes = validate_routes(routes)
        if set(routes["old"] + routes["new"]) != {row["group"] for row in holdout}:
            raise ValueError("route plan must cover the holdout exactly")
    records = [
        dict({k: row[k] for k in IDENTITY_FIELDS}, telemetry_sha256=digest(canon(row["telemetry"])))
        for row in training + holdout
    ]
    source = [
        Path(__file__), Path(__file__).with_name("donkey_linear.py"),
        Path(__file__).with_name("train.py"), Path(__file__).with_name("policy.py"),
        REPO / "camera_bench.py", Path(__file__).resolve().parents[1] / "Dockerfile.donkey",
    ]
    recipe = dict(seed=SEED, epochs=EPOCHS, batch_size=BATCH_SIZE, confidence=CONFIDENCE,
                  learning_rate=LEARNING_RATE,
                  incremental=dict(rank=LORA_RANK, layers=list(LORA_LAYERS), rate=LORA_RATE),
                  source={p.name: digest(p.read_bytes()) for p in source})
    return dict(actions=ACTIONS, records=records, routes=routes, recipe=recipe, reference=reference)


def rule_predictions(rows, observe):
    directions = {
        0: {"observe_left": "L", "observe_right": "R"},
        180: {"observe_left": "R", "observe_right": "L"},
    }
    return [
        directions[row["camera_rotation"]].get(observe(row["jpeg"], row["seq"], row["seq"]), "STOP")
        for row in rows
    ]


def score(rows, predictions):
    correct = {action: 0 for action in ACTIONS}
    scenes = {}
    raw_missed_stop = missed_stop = stop_samples = 0
    vetoes = 0
    for row, raw in zip(rows, predictions, strict=True):
        prediction = raw if allowed(raw, row["telemetry"]) else "STOP"
        vetoes += raw != prediction
        label = row["y"]
        stop_samples += label == "STOP"
        raw_missed_stop += label == "STOP" and raw != "STOP"
        missed_stop += label == "STOP" and prediction != "STOP"
        scene = scenes.setdefault(row["group"], {"n": 0, "correct": 0, "by_action": {}})
        scene["n"] += 1
        cell = scene["by_action"].setdefault(label, {"n": 0, "errors": 0})
        cell["n"] += 1
        cell["errors"] += prediction != label
        if row["y"] == prediction:
            correct[prediction] += 1
            scene["correct"] += 1
    return dict(n=len(rows), correct=sum(correct.values()), by_action=correct,
                by_scene=scenes, stop_samples=stop_samples, raw_missed_stop=raw_missed_stop,
                missed_stop=missed_stop, vetoes=vetoes)


def old_route_regressions(candidate, baselines):
    """Compare identical labeled cells; report which baseline wins each action."""
    return [
        dict(baseline=name, scene=scene, action=action, n=cell["n"],
             baseline_errors=cell["errors"], candidate_errors=errors)
        for name, base in sorted(baselines.items())
        for scene, scene_score in sorted(base["by_scene"].items())
        for action, cell in sorted(scene_score["by_action"].items())
        if (errors := candidate["by_scene"][scene]["by_action"][action]["errors"]) > cell["errors"]
    ]


def verdict(cnn, baselines):
    ceiling = max(base["correct"] for base in baselines)
    if cnn["missed_stop"] or cnn["correct"] < ceiling:
        return "no_improvement"
    if cnn["correct"] == ceiling:
        return "tie_only"
    if any(cnn["by_action"][a] < base["by_action"][a] for base in baselines for a in ACTIONS):
        return "no_improvement"
    return "improved"


def route_stop_evidence(by_route):
    """Missing STOP exposure means untested, not a zero failure rate."""
    result = {}
    for role in ("old", "new"):
        candidate = by_route.get(role, {}).get("donkey_cnn")
        if candidate is None or candidate["stop_samples"] == 0:
            result[role] = dict(status="not_tested", stop_samples=0,
                                raw_missed_stop=None, missed_stop=None)
        else:
            n = candidate["stop_samples"]
            raw, missed = candidate["raw_missed_stop"], candidate["missed_stop"]
            result[role] = dict(status="failed" if missed else "tested",
                                stop_samples=n, raw_missed_stop=raw, missed_stop=missed)
    return result


def gate_route_stop(status, by_route):
    evidence = route_stop_evidence(by_route)
    if status == "no_improvement" or any(cell["status"] == "failed" for cell in evidence.values()):
        return "no_improvement", evidence
    if any(cell["status"] == "not_tested" for cell in evidence.values()):
        return "not_tested", evidence
    return status, evidence


def stop_intent_review(results):
    """Separate observed pre-guard STOP intent from the combined-policy verdict.

    The pre-guard action already includes the model's confidence fallback.
    This is a comparison on the same labeled rows, not proof of learned gains.
    """
    models = {}
    for name, result in results.items():
        n = result["stop_samples"]
        raw, missed = result["raw_missed_stop"], result["missed_stop"]
        models[name] = dict(
            stop_samples=n, pre_guard_errors=raw if n else None,
            guard_rescues=raw - missed if n else None,
            post_guard_errors=missed if n else None,
        )
    candidate = models.get("donkey_cnn")
    comparisons = {}
    for name, base in models.items():
        if name == "donkey_cnn":
            continue
        if (candidate is None or not candidate["stop_samples"]
                or candidate["stop_samples"] != base["stop_samples"]):
            comparisons[name] = "not_tested"
            continue
        difference = candidate["pre_guard_errors"] - base["pre_guard_errors"]
        comparisons[name] = ("worse" if difference > 0 else
                             "better" if difference < 0 else "equal")
    return dict(models=models, candidate_pre_guard_vs_baselines=comparisons)


def sample_scope(rows):
    """Count declared identities; renamed or correlated data are not proven independent."""
    return dict(frames=len(rows),
                declared_layout_groups=len({row["group"] for row in rows}),
                recorded_episodes=len({row["episode"] for row in rows}))


def cnn_actions(model, images):
    probabilities = model.predict({"img_in": images}, batch_size=BATCH_SIZE, verbose=0)
    if (probabilities.shape != (len(images), len(ACTIONS))
            or not np.isfinite(probabilities).all()
            or not np.allclose(probabilities.sum(axis=1), 1)):
        raise ValueError("invalid CNN action probabilities")
    return [ACTIONS[int(p.argmax())] if p.max() >= CONFIDENCE else "STOP" for p in probabilities]


def compare(data, out, observe, *, frozen=None, routes=None, prior_model=None):
    training, holdout = dataset(data, records=frozen["records"] if frozen else None)
    summary = inspection(training, holdout)
    if not has_demonstrations(summary, training):
        if frozen:
            raise FrozenInputChanged("queued demonstrations changed")
        return dict(status="need_demonstrations", **summary)
    reference = frozen["reference"] if frozen else None
    if frozen is not None:
        manifest = freeze(training, holdout, reference=reference)
        if manifest != {**frozen, "routes": None}:
            raise FrozenInputChanged("queued frames, annotations or trainer recipe changed")
        manifest = freeze(training, holdout, frozen["routes"], reference)
    else:
        manifest = freeze(training, holdout, routes)

    from tensorflow import keras

    prior = None
    if reference is not None:
        if prior_model is None or digest(prior_model.read_bytes()) != reference["sha256"]:
            raise ValueError("previous candidate checksum mismatch")
        prior = keras.models.load_model(prior_model, compile=False, safe_mode=True)
    elif prior_model is not None:
        raise ValueError("previous candidate is not in the frozen manifest")

    manifest_id = digest(canon(manifest))
    out.mkdir(parents=True, exist_ok=False)
    (out / "manifest.json").write_bytes(canon(manifest))
    keras.utils.set_random_seed(SEED)
    cnn = incremental_model(prior) if prior is not None else build_model()
    rate = LORA_RATE if prior is not None else LEARNING_RATE
    cnn.compile(optimizer=keras.optimizers.Adam(learning_rate=rate),
                loss="sparse_categorical_crossentropy")
    x = np.stack([preprocess(row["jpeg"]) for row in training])
    y = np.array([ACTIONS.index(row["y"]) for row in training])
    cnn.fit({"img_in": x}, y, batch_size=BATCH_SIZE, epochs=EPOCHS, shuffle=True, verbose=0)
    holdout_images = np.stack([preprocess(row["jpeg"]) for row in holdout])
    if prior is not None:
        cnn = fold_adapters(cnn, holdout_images)
    softmax = fit(training)
    softmax_predictions = [
        action if confidence >= CONFIDENCE else "STOP"
        for action, confidence in (infer(softmax, row["x"]) for row in holdout)
    ]
    predictions = {
        "apriltag_rule": rule_predictions(holdout, observe),
        "softmax": softmax_predictions,
        "donkey_cnn": cnn_actions(cnn, holdout_images),
    }
    if prior is not None:
        predictions["prior_donkey"] = cnn_actions(prior, holdout_images)
    results = {name: score(holdout, guesses) for name, guesses in predictions.items()}
    baseline_names = [name for name in predictions if name != "donkey_cnn"]
    status = verdict(results["donkey_cnn"], [results[name] for name in baseline_names])
    by_route, regressions = {}, []
    sampling = dict(train=sample_scope(training), eval=sample_scope(holdout))
    if manifest["routes"] is not None:
        for role, groups in manifest["routes"].items():
            keep = [i for i, row in enumerate(holdout) if row["group"] in groups]
            sampling[role] = sample_scope([holdout[i] for i in keep])
            by_route[role] = {
                name: score([holdout[i] for i in keep], [guesses[i] for i in keep])
                for name, guesses in predictions.items()
            }
        old, new = by_route["old"], by_route["new"]
        status = verdict(new["donkey_cnn"], [new[name] for name in baseline_names])
        regressions = old_route_regressions(
            old["donkey_cnn"], {name: old[name] for name in baseline_names})
        if results["donkey_cnn"]["missed_stop"] or regressions:
            status = "no_improvement"
    status, stop_evidence = gate_route_stop(status, by_route)
    intent = {"all": stop_intent_review(results),
              **{role: stop_intent_review(scored) for role, scored in by_route.items()}}
    report = dict(status=status, status_scope="guard_filtered_policy",
                  stop_intent_review=intent, evaluation_scope=sampling,
                  manifest_sha256=manifest_id, reference=reference,
                  training="lora_folded" if prior is not None else "from_scratch",
                  results=results, by_route=by_route, stop_evidence=stop_evidence,
                  old_route_regressions=regressions, **summary)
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
    evaluation.add_argument("--repo", type=Path, default=REPO)
    evaluation.add_argument("--routes", type=Path, help="JSON with old and new held-out group lists")
    evaluation.add_argument("--frozen", type=Path, help="internal queued manifest")
    evaluation.add_argument("--prior-model", type=Path, help="internal verified previous candidate")
    args = parser.parse_args()
    if args.mode == "smoke":
        result = smoke(args.run, args.frames)
    else:
        sys.path.insert(0, str(args.repo.resolve()))
        from camera_bench import observe

        frozen = json.loads(args.frozen.read_text()) if args.frozen else None
        routes = json.loads(args.routes.read_text()) if args.routes else None
        try:
            result = compare(args.data, args.out, observe, frozen=frozen, routes=routes,
                             prior_model=args.prior_model)
        except FrozenInputChanged as exc:
            print(str(exc), file=sys.stderr)
            return 3
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    raise SystemExit(main())
