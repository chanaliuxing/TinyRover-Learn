"""The front laser teaches the camera how far things are. Nobody labels anything.

    python eye_learn.py MODEL FOLDER CAPTURES      (the Python with torch, the one of --eyes)

The console runs it by itself after the car drove by itself (mac_preview.py, learn_after_runs).

One round: collect pictures with a laser reading of the same moment from recordings not yet
seen, learn, and take an exam. Every picture is judged by a learner that never saw its
recording. Reads recordings only; sends nothing. FOLDER stays on this machine:
  data/*.npz       what the depth model made of each picture, no pictures
  candidate.json   passed the exam. `current.json` is what the car uses (roam_eyes.py)
  exams.jsonl      every exam, passed or not
Where the plain estimate shows something near, what was learned can never move it away: the
laser cannot confirm a chair leg, so it may not teach that there is none.
A candidate replaces `current.json` by itself only when the owner put a file `auto` there.

The exam: at the same share of near things noticed (90 %), the present estimate and the
learned one are compared by how often they call open floor near. The laser is one narrow beam
and misses chair legs, so a second part counts the real knocks forward: the learned one must
have seen no fewer of them coming. All this says nothing about places it has never been in.
"""
import argparse
import json
import os
import sys
import threading
import time
import zipfile
from pathlib import Path

import numpy as np

from depth_view import COLUMNS, INVERSE, ROUGH, distances, floor_plane
from drive_labels import after, capture_ms
from freespace import FAR
from roam_labels import merge, read

TOP, BOTTOM, STEP = 66, 186, 6              # picture rows looked at, and how many are averaged
SAME_MM, SAME_MS, RANGE_MS = 25, 1500, 70   # near copies teach nothing; the laser must be this fresh
STILL_MM = 150                              # standing still, only a thing that comes or goes is new
NOTHING = (2, 7)                            # laser status that means nothing in its reach (Gate.h); -1 alone may be a fault or too near
KEEP_M = .55                                # nearer than this the plain estimate has the last word
BEAM = slice(7, 13)                         # the directions the front laser covers
KNOCK_MS = (150, 900)                       # a picture this long before a knock should have shown it
SINCE = "1798330000"                        # recordings before firmware V20 are mirrored or without this laser
FEWEST, FOLDS, BETTER = 1500, 5, .85        # pictures; parts; false alarms must fall at least to this share
CATCH, NEAR_MM, OPEN_MM = .9, 600, 1100
STOP_M = .7                                 # about where the car stops for a picture (Roam.h, 0.3 m + 0.4 s)


def profile(depth):
    """20 directions x 20 heights: 1/metres as the floor ahead scales it, less what bare floor would give."""
    a, b, lean, rough = floor_plane(depth)
    if a <= 0:
        return None, rough
    side = (np.arange(COLUMNS) - 9.5) / 10
    strips = np.stack([s.mean(1) for s in np.split(depth, COLUMNS, axis=1)])
    x = (strips - b - (lean * side)[:, None]) / a - INVERSE
    return x[:, TOP:BOTTOM].reshape(COLUMNS, -1, STEP).mean(2).astype(np.float32), rough


def inputs(x, ahead, rough):
    """What the learner sees of each direction: the present estimate, its neighbours, its strip, the whole picture."""
    q = 1 / np.minimum(ahead, FAR)
    wide = np.pad(q, ((0, 0), (3, 3)), mode="edge")
    x = np.clip(x, -3, 6)
    each = [q] + [wide[:, 3 + s:23 + s] for s in (-3, -1, 1, 3)]
    each += [np.repeat(q.mean(1, keepdims=True), COLUMNS, 1), np.repeat(rough[:, None] * 20, COLUMNS, 1)]
    return np.concatenate([np.stack(each, 2), x, np.repeat(x.mean(1, keepdims=True), COLUMNS, 1)], 2)


class Learned:
    """A small network in numpy: a correction of 1/metres for each direction."""

    def __init__(self, w):
        self.w = {k: np.asarray(w[k], float) for k in ("mean", "std", "a", "b", "c", "d", "scale")}
        self.recordings = ()

    def __call__(self, x, ahead, rough):
        return self.guard(self.free(x, ahead, rough), ahead)

    @staticmethod
    def guard(out, ahead):
        out = np.where(out >= FAR - .3, FAR, out)
        return np.where(ahead <= KEEP_M, np.minimum(out, ahead), out)

    def free(self, x, ahead, rough):
        w = self.w
        h = (inputs(x, ahead, rough) - w["mean"]) / w["std"] @ w["a"].T + w["b"]
        h = h / (1 + np.exp(-np.clip(h, -50, 50)))
        q = np.maximum(1 / np.minimum(ahead, FAR) + h @ w["c"] + w["d"], .3)
        return w["scale"] / q

    def look(self, depth):
        """As depth_view.distances, with what was learned."""
        ahead, rough = distances(depth)
        x, _ = profile(depth)
        if x is None or not np.isfinite(ahead).all():
            return ahead, rough
        return self(x[None], ahead[None], np.array([rough]))[0], rough


def load(path):
    try:
        whole = json.loads(Path(path).read_text())
        net = Learned(whole["net"])
        net.recordings = tuple(whole.get("recordings", ()))
        return net
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def pictures(folder):
    """[(file, laser mm or -1, capture ms, knock)] worth learning from in one recording."""
    seen, laser, moving = [], {}, []
    with open(folder / "events.jsonl", encoding="utf-8", errors="replace") as lines:
        for line in lines:
            if '"front"' not in line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("front") and (e["front"][0] > 0 or e.get("front_status") in NOTHING):
                laser[e["front"][1]] = e["front"][0]
            if e.get("active", "STOP") != "STOP" and e.get("ms"):
                moving.append(e["ms"])
            if e.get("type") == "frame" and e.get("jpeg_mode") == "RGB" and not e.get("vbus") and e.get("capture_us"):
                seen.append((folder / f"{e['seq']}.jpg", capture_ms(e)))
    if not laser:
        return []
    ends = []
    for rows in read(folder).values():
        legs = merge(rows)
        hit = [n for n in legs if legs[n]["phase"] == 1 and (
            legs[n]["why"] == "bumped" or legs[n]["why"] == "halted" and n == max(legs)
            and rows[-1]["roam"].get("why") == "impact")]
        ends += [(len(ends) + i + 1, legs[n]["end"]) for i, n in enumerate(hit)]
    times, moving = np.array(sorted(laser)), np.array(sorted(moving))
    out, last = [], None
    for file, at in seen:
        t = int(times[np.abs(times - at).argmin()])
        knock = next((n for n, end in ends if KNOCK_MS[0] <= after(end, at) <= KNOCK_MS[1]), 0)
        if abs(after(t, at)) > RANGE_MS or not file.is_file():
            continue
        if not knock and last:
            change = abs(laser[t] - last[0])
            stood = not np.searchsorted(moving, at, "right") - np.searchsorted(moving, last[1])
            if change < STILL_MM if stood else change < SAME_MM and abs(after(at, last[1])) < SAME_MS:
                continue
        last = laser[t], at
        out.append((file, laser[t], at, knock))
    return out


def gather(model, data, folders):
    from PIL import Image
    data.mkdir(parents=True, exist_ok=True)
    eyes = None
    for folder in folders:
        target, log = data / (folder.name + ".npz"), folder / "events.jsonl"
        if not log.exists():
            continue
        size, old = log.stat().st_size, None
        if target.exists():
            try:
                old = dict(np.load(target))
            except (OSError, ValueError, zipfile.BadZipFile):
                pass                            # made again
        if old is not None and int(old.get("size", -1)) == size:
            continue
        # One recording can hold many runs: only what came since is looked at.
        had = set(old["at"].tolist()) if old is not None else ()
        some, keep = [f for f in pictures(folder) if f[2] not in had], []
        if some and eyes is None:
            from depth_view import Eyes
            eyes = Eyes(model)
        for i in range(0, len(some), 16):
            part = some[i:i + 16]
            images = []
            for f in part:
                try:
                    images.append((f, Image.open(f[0]).convert("RGB")))
                except (OSError, ValueError):
                    pass                        # one broken picture must not end all learning
            if not images:
                continue
            for ((_, mm, at, knock), _), depth in zip(images, eyes([i for _, i in images])):
                x, rough = profile(depth)
                if x is not None:
                    keep.append((x, distances(depth)[0], rough, mm, at, knock))
        names = ("x", "ahead", "rough", "mm", "at", "knock")
        columns = map(np.array, zip(*keep)) if keep else [np.empty((0, 20, 20)), np.empty((0, 20))] + [np.empty(0)] * 4
        columns = dict(zip(names, columns))
        if old is not None and len(old["mm"]):
            columns = {k: np.concatenate([old[k], v]) if len(v) else old[k] for k, v in columns.items()}
        temp = target.with_suffix(".tmp")
        with open(temp, "wb") as f:
            np.savez_compressed(f, size=size, **columns)
        temp.replace(target)


def known(data):
    """Everything collected, as one dict of arrays. `g` numbers the recordings."""
    files = [f for f in sorted(data.glob("*.npz"))]
    parts = [dict(np.load(f)) for f in files]
    some = [i for i, d in enumerate(parts) if len(d["mm"])]
    if not some:
        return None, []
    all_ = {k: np.concatenate([parts[i][k] for i in some]) for k in parts[some[0]] if k != "size"}
    all_["g"] = np.concatenate([[n] * len(parts[i]["mm"]) for n, i in enumerate(some)])
    good = (all_["rough"] <= ROUGH) & np.isfinite(all_["ahead"]).all(1)
    return {k: v[good] for k, v in all_.items()}, [files[i].stem for i in some]


def fit(d, use, seed=0):
    """Learn from the pictures in `use`. Laser readings below 200 mm fill the view and teach nothing."""
    import torch
    torch.manual_seed(seed)
    use = use & ((d["mm"] < 0) | (d["mm"] > 200))
    metres, none = d["mm"][use] / 1000, d["mm"][use] < 0
    f = inputs(d["x"][use], d["ahead"][use], d["rough"][use])
    mean, std = f.mean((0, 1)), f.std((0, 1)) + 1e-3
    t = lambda v: torch.tensor(np.asarray(v)).float()
    x, q0 = t((f - mean) / std), t(1 / np.minimum(d["ahead"][use], FAR))
    y, none_t = t(np.where(none, .45, 1 / np.maximum(metres, .2))), torch.tensor(none)
    # Long recordings and common distances must not drown the others.
    band = np.digitize(np.where(none, 2.2, metres), [.4, .6, .9, 1.2, 1.6, 2.05])
    w = 1 / np.maximum(300, np.bincount(d["g"][use].astype(int))[d["g"][use].astype(int)])
    w = t(w / np.sqrt(np.bincount(band)[band]))
    w = w / w.mean()
    net = torch.nn.Sequential(torch.nn.Linear(x.shape[2], 32), torch.nn.SiLU(), torch.nn.Dropout(.2), torch.nn.Linear(32, 1))
    torch.nn.init.zeros_(net[-1].weight)
    torch.nn.init.zeros_(net[-1].bias)
    opt = torch.optim.AdamW(net.parameters(), 2e-3, weight_decay=.05)
    for _ in range(20):
        for b in torch.randperm(len(x)).split(256):
            q = (q0[b] + net(x[b])[..., 0]).clamp(min=.3)[:, BEAM]
            e = (torch.softmax(q * 4, 1) * q).sum(1) - y[b]
            e = torch.where(none_t[b], torch.relu(e) * .5, e)       # nothing within its reach: only "near" is wrong
            loss = (torch.nn.functional.huber_loss(e, torch.zeros_like(e), delta=.3, reduction="none") * w[b]).mean()
            opt.zero_grad()
            loss.backward()
            opt.step()
    v = {k: p.detach().numpy() for k, p in net.named_parameters()}
    return Learned(dict(mean=mean, std=std, a=v["0.weight"], b=v["0.bias"], c=v["3.weight"][0], d=v["3.bias"][0], scale=1.))


def straight(ahead):
    return ahead[:, BEAM].min(1)


def score(d, ahead, use):
    """How often open floor is called near, when 90 % of the near things are noticed; and knocks seen coming."""
    p, near, far = straight(ahead), use & (d["mm"] > 250) & (d["mm"] < NEAR_MM), use & ((d["mm"] > OPEN_MM) | (d["mm"] < 0))
    limit = float(np.quantile(p[near], CATCH)) if near.any() else 0.
    knocks = {(g, k) for g, k in zip(d["g"][use], d["knock"][use]) if k}
    seen = {(g, k) for g, k, v in zip(d["g"][use], d["knock"][use], ahead[use].min(1)) if k and v <= STOP_M}
    return dict(limit=round(limit, 2), false=round(float((p[far] <= limit).mean()), 4) if far.any() else 1.,
                noticed=round(float((p[near] <= STOP_M).mean()), 3) if near.any() else 0., stops=round(float((p[far] <= STOP_M).mean()), 3) if far.any() else 1.,
                near=int(near.sum()), open=int(far.sum()), knocks=len(knocks), seen=len(seen))


def parts(g):
    size = np.bincount(g.astype(int))
    load, part = [0] * FOLDS, np.zeros(len(size), int)
    for i in np.argsort(-size):
        part[i] = int(np.argmin(load))
        load[part[i]] += size[i]
    return part[g.astype(int)]


def better(old, new):
    return (new["false"] <= BETTER * old["false"] and new["stops"] < old["stops"]
            and new["noticed"] >= old["noticed"] - .01 and new["seen"] >= old["seen"])


def exam(d, current=None, names=()):
    """(learned from everything, report). The report judges each picture by a learner that never saw its recording.

    It must beat the plain estimate. When the car already uses something learned, the two are
    also compared, only on recordings neither has seen; without enough of those it stays.
    """
    fold, every = parts(d["g"]), np.ones(len(d["mm"]), bool)
    raw = np.zeros_like(d["ahead"])
    for k in range(FOLDS):
        if (fold == k).any():
            raw[fold == k] = fit(d, fold != k).free(d["x"][fold == k], d["ahead"][fold == k], d["rough"][fold == k])
    # Shrunk until, where the car really stops, it notices a little more near things than the plain estimate does.
    # The amount comes from the other parts too, so it is not fitted to what is being judged.
    learned = raw.copy()

    def shrink(use):
        near = use & (d["mm"] > 250) & (d["mm"] < NEAR_MM)
        if not near.any():
            return .5
        share = min(1., float((straight(d["ahead"])[near] <= STOP_M).mean()) + .02)
        return min(1., STOP_M / float(np.quantile(straight(raw)[near], share)))
    for k in range(FOLDS):
        learned[fold == k] = Learned.guard(raw[fold == k] * shrink(fold != k), d["ahead"][fold == k])
    old, new = score(d, d["ahead"], every), score(d, learned, every)
    net = fit(d, every)
    net.w["scale"] = np.float64(shrink(every))
    report = dict(pictures=len(d["mm"]), recordings=int(d["g"].max()) + 1, plain=old, learned=new)
    # What the car will use has seen all this itself, so this only catches one that went wrong.
    report["saved"] = score(d, net(d["x"], d["ahead"], d["rough"]), every)
    ok = len(d["mm"]) >= FEWEST and old["near"] >= 100 and better(old, new) and better(old, report["saved"])
    if current is not None:
        fresh = np.array([n not in current.recordings for n in names], bool)[d["g"].astype(int)]
        report["fresh"] = int(fresh.sum())
        a, b, c = (score(d, v, fresh) for v in (d["ahead"], current(d["x"], d["ahead"], d["rough"]), learned))
        enough = b["near"] >= 40 and b["open"] >= 200
        report["current"], report["against"] = b, c
        report["withdraw"] = bool(enough and (b["noticed"] < a["noticed"] - .05 or b["stops"] > a["stops"]))
        ok = ok and enough and c["stops"] < b["stops"] and c["noticed"] >= b["noticed"] and c["seen"] >= b["seen"]
    report["passed"] = bool(ok)
    return net, report


def save(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value))
    temp.replace(path)


def lesson(model, folder, captures):
    """One round of the loop. True when the car's own copy was replaced."""
    folder.mkdir(parents=True, exist_ok=True)
    gather(model, folder / "data", [c for c in sorted(captures.iterdir()) if c.is_dir() and c.name[:10] >= SINCE])
    d, names = known(folder / "data")
    if d is None or len(d["mm"]) < FEWEST:
        print("pictures", 0 if d is None else len(d["mm"]), "of", FEWEST, flush=True)
        return False
    current = folder / "current.json"
    net, report = exam(d, load(current), names)
    if report.get("withdraw"):
        current.replace(folder / "withdrawn.json")     # worse than nothing learned on new recordings
    report["at"] = time.strftime("%F %T")
    report["replaced"] = bool(report["passed"] and (folder / "auto").exists())
    if report["passed"]:
        whole = dict(net={k: v.tolist() for k, v in net.w.items()}, report=report, recordings=names)
        save(folder / "candidate.json", whole)
        if report["replaced"]:
            save(current, whole)
    with open(folder / "exams.jsonl", "a") as f:
        f.write(json.dumps(report) + "\n")
    print(json.dumps(report), flush=True)
    return report["replaced"]


def leave_with(parent):
    while os.getppid() == parent:
        time.sleep(1)
    os._exit(1)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("model", type=Path)
    p.add_argument("folder", type=Path)
    p.add_argument("captures", type=Path)
    p.add_argument("--with-parent", action="store_true", help="end when the program that started this ends")
    a = p.parse_args()
    if a.with_parent:
        threading.Thread(target=leave_with, args=(os.getppid(),), daemon=True).start()
    lesson(a.model, a.folder, a.captures)


if __name__ == "__main__":
    sys.exit(main())
