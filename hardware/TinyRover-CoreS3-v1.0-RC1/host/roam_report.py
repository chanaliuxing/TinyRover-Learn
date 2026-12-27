"""Read-only M1/M2 inventory of local ROAM field captures, never authorization.

Run with python host/roam_report.py /path/to/roam/field. No network or writes.
Replay the original sidecars, not mutable labels or optional human-review exports.
"""
import argparse
from collections import Counter
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re

from PIL import Image
from roam_labels import ACTIONS, HEADS, derive, uint


def require(ok, why):
    if not ok:
        raise ValueError(why)


def replay(folder):
    def read(name):
        p = folder / name
        require(not p.is_symlink() and p.is_file(), "missing_or_linked_" + name)
        return p.read_bytes()

    read("DONE")
    receipt = json.loads(read("summary.json"))
    raw = read("run.json")
    require(receipt["state"] == "saved" and receipt["issues"] == []
            and receipt["stop_seen"] is True and receipt.get("host_end") not in
            ("capture_failed", "video_lost", "usb", "send_error", "disconnect"), "no_receipt")
    require(sha256(raw).hexdigest() == receipt["meta_sha256"], "metadata_changed")
    meta = json.loads(raw)
    ctx = meta["context"]
    require(meta["field"] is True and meta["schema"] == "outcome_v1"
            and meta["roam_v"] == 2 and re.fullmatch(r"Rover-[a-fA-F0-9]{4}", meta["device"])
            and not meta.get("synthetic") and not meta.get("trial")
            and re.fullmatch(r"[\w-]{1,48}", meta["site"])
            and re.fullmatch(r"[0-9A-Fa-f]{16}", meta["epoch"])
            and uint(meta["session"]) and uint(meta["run_id"]) and meta["run_id"]
            and meta["budget_ms"] in (10000, 30000, 120000)
            and ctx["action"] == "AUTO" and uint(ctx["profile"]) and ctx["profile"]
            and all(isinstance(ctx[k], str) and ctx[k].strip()
                    for k in ("battery", "surface", "origin")), "not_field")
    raw = read("telemetry.jsonl")
    require(sha256(raw).hexdigest() == receipt["telemetry_sha256"], "telemetry_changed")
    rows = [json.loads(line) for line in raw.splitlines()]
    for r in rows:
        if not r.get("jpeg_ok"):
            continue
        require(r["type"] == "frame" and uint(r["seq"]) and r["seq"], "bad_sequence")
        content = read(f"{r['seq']}.jpg")
        require(4 < len(content) < 65000 and content.endswith(b"\xff\xd9")
                and sha256(content).hexdigest() == r["sha256"], "image_changed")
        with Image.open(BytesIO(content)) as image:
            require((image.format, image.mode, image.size) == ("JPEG", "RGB", (320, 240)),
                    "invalid_image")
            image.load()
    s, groups = derive(meta, rows)
    require(s["state"] == "saved" and s["stop_seen"], "unverified_stop_or_trace")
    require(all(s[k] == receipt[k] for k in ("run_id", "why", "site", "elapsed_ms", "powered_ms",
                                            "motion_ms", "attempted", "usable")), "receipt_mismatch")
    return meta, s, groups


def report(field):
    field = Path(field)
    require(field.is_dir() and not field.is_symlink(), "field_directory_required")
    quarantined, runs, images = {}, set(), set()
    sites, actions = Counter(), Counter({a: 0 for a in ACTIONS})
    heads = {a: dict(positive=0, negative=0, unknown=0) for a in HEADS}
    rounds = []
    attempts = no_output = stalled = impacts = duplicate_runs = duplicate_images = 0
    for folder in sorted(field.iterdir()):
        if not folder.is_dir():
            continue
        try:
            require(not folder.is_symlink(), "linked_directory")
            meta, s, data = replay(folder)
        except (ValueError, OSError, KeyError, TypeError, AttributeError, IndexError,
                Image.DecompressionBombError) as exc:
            quarantined[folder.name] = str(exc)[:80]
            continue
        uid = meta["epoch"], meta["session"], meta["run_id"]
        if uid in runs:
            duplicate_runs += 1
            continue
        runs.add(uid)
        site = s["site"]
        sites[site] += 0
        actions.update(s["actions"])
        attempts += s["attempted"]
        no_output += s["no_output"]
        stalled += s["why"] == "no_start"
        hit = s["why"] == "impact" or any(e["reason"] == "hit" for e in data["incidents"])
        impacts += hit
        for d in data["forward"] + data["review"]:
            if d["on"] is None or not d["powered"]:
                continue
            a = d["action"]
            result = "unknown"
            if d["status"] == "labeled":
                if d["sha256"] in images:
                    duplicate_images += 1
                else:
                    images.add(d["sha256"])
                    result = "positive" if d["target"][HEADS.index(a)] else "negative"
                    sites[site] += 1
            heads[a][result] += 1
        gaps = dict(time_ms=max(0, 120000-s["elapsed_ms"]), power_ms=max(0, 60000-s["powered_ms"]),
                    motion_ms=max(0, 60000-s["motion_ms"]))
        candidate = (meta["budget_ms"] == 120000 and s["why"] == "complete"
                     and not hit and not any(gaps.values()))
        rounds.append(dict(folder=folder.name, site=site, why=s["why"], candidate=candidate,
                           elapsed_ms=s["elapsed_ms"], powered_ms=s["powered_ms"],
                           motion_estimate_ms=s["motion_ms"], longest_estimate_ms=s["longest_ms"],
                           suspected_impact=hit, gap=gaps))
    usable = len(images)
    lost = attempts-usable
    counts = sum(v > 0 for v in sites.values())
    return dict(review_only=True, verified_runs=len(runs), quarantined=quarantined,
                duplicate_runs=duplicate_runs, duplicate_images=duplicate_images,
                actions=actions, heads=heads, no_start_runs=stalled, no_output_decisions=no_output,
                suspected_impact_runs=impacts, usable_by_site=sites,
                M1=dict(candidates=sum(d["candidate"] for d in rounds), rounds=rounds,
                        note="单轮供复核。通电为控制输出，移动为双测距估算，重撞仍需现场确认。"),
                M2=dict(attempted=attempts, discarded=lost, usable=usable, sites=counts,
                        gap_samples=max(0, 150-usable), gap_sites=max(0, 3-counts),
                        discard_ratio=lost/attempts if attempts else None,
                        below_ten_percent=10*lost < attempts if attempts else None,
                        clean_needed_for_ratio=max(0, 10*lost-attempts+1),
                        note="分母只含已核验回合中实际输出过的前进决策。隔离回合另列，重复图片算丢弃。"))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("field", type=Path)
    args = cli.parse_args()
    try:
        print(json.dumps(report(args.field), indent=2, ensure_ascii=False))
    except (ValueError, OSError) as exc:
        cli.error(str(exc))
