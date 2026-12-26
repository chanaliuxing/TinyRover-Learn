"""Build a new candidate after each completed run, score locally, never self-approve."""

from policy import *
import argparse, time
from capture_context import read_capture_context, validate_capture_scope


def save(p, o):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_bytes(canon(o))
    os.replace(tmp, p)


def examples(folder, *, include_replay=False):
    manifest = json.loads((folder / "run.json").read_text())
    device = manifest["device"]["device"]
    if device == "SIM" or device.startswith("FIXTURE") or manifest.get("synthetic") or manifest["split"] == "bench":
        return
    sidecar = folder / "context.json"
    context = read_capture_context(sidecar) if sidecar.is_file() else None
    if context and context["purpose"] not in ("demo", "correction"):
        return
    rows = [json.loads(s) for s in (folder / "events.jsonl").read_text().splitlines()]
    # The Deck adapter separates explicit human demonstrations from raw bench
    # captures. Use only labels.json and never relax the calibration exclusion.
    role = manifest.get("route_role")
    human_drive = manifest.get("label_class") == "human_drive"
    if human_drive and (role not in ("train", "old", "new") or
                        manifest["split"] != ("train" if role == "train" else "eval")):
        return
    excluded = {"BODY_CAL", "BODY_CALIBRATION"}
    if not human_drive:
        excluded.add("WEB_BENCH")
    if any(r.get("mode") in excluded and r.get("active") in ACTIONS[1:] for r in rows):
        return
    if human_drive:
        rows = [r for r in rows if r.get("type") == "frame"]
    frames = {r["seq"]: r for r in rows if r["type"] == "frame"}
    for field in ("epoch", "session"):
        if field in manifest["device"] and any(f.get(field) != manifest["device"][field] for f in frames.values()):
            raise ValueError(f"capture {field} mismatch")
    acks = {r["serial"]: r for r in rows if r["type"] == "ack"}
    # User corrections are given separately; a confirmed stop is a human label.
    edits = {}
    if (folder / "labels.json").exists():
        edits = json.loads((folder / "labels.json").read_text())
    labels = {}
    observed_labels = () if include_replay and manifest["split"] == "eval" else rows
    for r in observed_labels:
        if r["type"] == "label":
            labels[r["seq"]] = (r["action"], None)
        if r["type"] == "cmd" and r["source"] == "human":
            ack = acks.get(r["serial"])
            session = manifest["device"].get("session")
            if (ack and ack["result"] == "accepted" and ack["seq"] == r["seq"]
                    and (session is None or ack.get("session") == session)):
                labels[r["seq"]] = (r["action"], ack["id"])
    for k, v in edits.items():
        labels[int(k)] = (v, None)
    for s, (a, aid) in labels.items():
        if a not in ACTIONS or s not in frames:
            continue
        m = frames[s]
        window = []
        for n in range(s + 1, s + 22):
            if n not in frames:
                break
            f = frames[n]
            if (
                f["capture_us"] <= (window[-1] if window else m)["capture_us"]
                or f["capture_us"] - (window[-1] if window else m)["capture_us"]
                > 400000
            ):
                break
            window.append(f)
            if f["capture_us"] - m["capture_us"] >= 800000:
                break
        if not window or window[-1]["capture_us"] - m["capture_us"] < 800000:
            continue
        if m["fresh"] != "fresh" or not allowed(a, m):
            continue
        hazard = any(
            z.get("imu_drop", 0) > 0
            or not z["imu_ok"]
            or z["fresh"] != "fresh"
            or z["hit"]
            or z["tilt"]
            or z["why"]
            in [
                "impact",
                "tilt",
                "front_close",
                "rear_close",
                "link_timeout",
                "imu_stale",
                "front_unknown",
                "rear_unknown",
            ]
            for z in [m] + window
        )
        if a != "STOP" and (
            hazard
            or (
                aid
                and not any(
                    f["id"] == aid and f["action_seq"] == s and f["why"] == "complete"
                    for f in window
                )
            )
        ):
            continue
        b = (folder / f"{s}.jpg").read_bytes()
        if digest(b) != m["sha256"]:
            raise ValueError("corrupt JPEG")
        try:
            x = features(b, m)
        except ValueError:
            continue
        row = dict(
            x=x,
            y=a,
            sha=m["sha256"],
            episode=folder.name,
            seq=s,
            group=manifest["group"],
            split=manifest["split"],
            source="human",
            hazard=hazard,
            capture_device=device,
            capture_context=context,
            # Stations before RGB recorded no mode and accepted grayscale only.
            camera=[camera_rotation(manifest["device"]), m.get("jpeg_mode", "L")],
        )
        if include_replay:
            row.update(jpeg=b, telemetry=m, camera_rotation=camera_rotation(manifest["device"]))
        yield row


def score(m, rows):
    ys = [r["y"] for r in rows]
    pred = []
    for row in rows:
        a, p = infer(m, row["x"])
        pred.append(a if p >= 0.80 else "STOP")
    correct = sum(a == b for a, b in zip(ys, pred))
    return dict(
        n=len(rows),
        correct=correct,
        miss_stop=sum(a == "STOP" and b != "STOP" for a, b in zip(ys, pred)),
        by_class={k: sum(y == p == k for y, p in zip(ys, pred)) for k in set(ys)},
    )


def cycle(data, root, worker=None):
    allrows = []
    for d in sorted(data.glob("*/DONE")):
        allrows += list(examples(d.parent))
    train = [r for r in allrows if r["split"] == "train"]
    test = [r for r in allrows if r["split"] == "eval"]
    validate_capture_scope(train + test)
    for k in ["group", "sha", "episode"]:
        if {r[k] for r in train} & {r[k] for r in test}:
            raise ValueError("holdout overlap " + k)
    if (
        len(train) < 12
        or len(set(r["y"] for r in train)) < 2
        or not any(r["y"] == "STOP" for r in train)
    ):
        result = {"decision": "need_labels", "train": len(train), "eval": len(test)}
        save(root / "latest.json", result)
        return result
    old, parent = active(root)
    key = digest(canon([allrows, parent, worker]))
    receipt = root / "reports" / (key + ".json")
    if receipt.exists():
        report = json.loads(receipt.read_text())
        save(root / "latest.json", report)
        return report
    rows = [{"x": r["x"], "y": r["y"]} for r in train]
    model = checked(remote(worker, "fit", {"rows": rows}, 45) if worker else fit(rows))
    rev = digest(canon(model))
    save(root / (rev + ".json"), model)
    prev = score(old, test)
    now = score(model, test)
    ready = (
        len(test) >= 12
        and len(set(r["group"] for r in train)) >= 2
        and set(r["y"] for r in train) <= set(r["y"] for r in test)
        and now["correct"] > prev["correct"]
        and now["miss_stop"] == 0
        and all(now["by_class"][a] >= v for a, v in prev["by_class"].items())
    )
    report = dict(
        parent=parent,
        revision=rev,
        dataset=key,
        train=len(train),
        prior=prev,
        candidate=now,
        decision="review" if ready else "shadow_only",
    )
    save(receipt, report)
    save(root / "latest.json", report)
    return report


def change(root, rev):
    _, old = active(root)
    if rev == "rollback":
        rev = json.loads((root / "active.json").read_text())["previous"]
    else:
        r = json.loads((root / "latest.json").read_text())
        if (r["decision"], r["revision"], r["parent"]) != ("review", rev, old):
            raise ValueError("not eligible")
    if rev != "stop":
        b = (root / (rev + ".json")).read_bytes()
        if digest(b) != rev:
            raise ValueError("bad revision")
        checked(json.loads(b))
    save(root / "active.json", dict(previous=old, current=rev))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--data", type=Path, default=Path("captures"))
    p.add_argument("--models", type=Path, default=Path("models"))
    p.add_argument("--worker")
    p.add_argument("--watch", action="store_true")
    p.add_argument("--approve")
    p.add_argument("--rollback", action="store_true")
    a = p.parse_args()
    if a.approve or a.rollback:
        return change(a.models, a.approve or "rollback")
    last = None
    while True:
        try:
            sig = [
                (str(f), f.stat().st_mtime_ns)
                for f in sorted(
                    list(a.data.glob("*/DONE")) + list(a.data.glob("*/labels.json"))
                )
                if f.name in ("DONE", "labels.json")
            ]
            if sig != last:
                print(cycle(a.data, a.models, a.worker), flush=True)
                last = sig
        except Exception as exc:
            if not a.watch:
                raise
            print("training deferred:", exc, flush=True)
        if not a.watch:
            break
        time.sleep(10)


if __name__ == "__main__":
    main()
