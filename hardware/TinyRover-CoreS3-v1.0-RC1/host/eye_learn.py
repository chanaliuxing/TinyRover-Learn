"""The front laser teaches the camera how far things are. Nobody labels anything.

    python eye_learn.py MODEL FOLDER CAPTURES      (a Python with torch; with depth.onnx in MODEL it needs no transformers)

The console runs it by itself after the car drove by itself (mac_preview.py, learn_after_runs).

One round: collect pictures with a laser reading of the same moment from recordings not yet
seen, learn, and take an exam. Every picture is judged by a learner that never saw its
recording. Reads recordings only; sends nothing. FOLDER stays on this machine:
  basis.npz        which 64 of the depth network's inner numbers are kept, made once
  seen/*.npz       what the depth network made of each picture, no pictures
  candidate.json   passed the exam. `current.json` is what the car uses (roam_eyes.py)
  exams.jsonl      every exam, passed or not
A small network reads the depth network's inner picture and says how far each direction is.
It only corrects the plain estimate, which keeps saying where thin things are: the laser looks
past chair legs, and a learner that hears only the laser forgets them (9 of 27 real knocks
seen coming, against 22). Hence `correct`: neighbouring directions move together, at most 1.5
times, little close by, and never beyond a laser reading of that moment; and roam_eyes.settle keeps
what only the camera sees within a metre where it is.
A candidate replaces `current.json` by itself only when the owner put a file `auto` there.
  previous.json    what the car used before that. `python eye_learn.py --back FOLDER` goes back to it, one step

The exam looks at the lane the car would use, laser included, as in roam_eyes.py: it must be
nearer the truth, notice as many near things, see as many real knocks coming and not call
more things too far. It must also beat the plain estimate pushed further by one factor. All this says nothing about places it has never been in.
"""
import argparse
import hashlib
import json
import os
import sys
import threading
import time
import zipfile
from pathlib import Path

import numpy as np

from depth_view import COLUMNS, INVERSE, ROUGH, clear, distances, floor_plane
from drive_labels import after, capture_ms
from event_log import has_log, log_size, open_log
from freespace import FAR
from roam_eyes import settle
from roam_labels import merge, read

TOP, BOTTOM, STEP = 66, 186, 6              # picture rows looked at, and how many are averaged
SAME_MM, SAME_MS, RANGE_MS = 25, 1500, 70   # near copies teach nothing; the laser must be this fresh
STILL_MM = 150                              # standing still, only a thing that comes or goes is new
NOTHING = (2, 7)                            # laser status that means nothing in its reach (Gate.h); -1 alone may be a fault or too near
BEAM = slice(7, 13)                         # of the 20 directions, those the front laser covers
KNOCK_MS = (150, 900)                       # a picture this long before a knock should have shown it
SINCE = "1798330000"                        # recordings before firmware V20 are mirrored or without this laser
FEWEST, FOLDS, BETTER = 1500, 4, .85        # pictures; parts; the error must fall at least to this share
NEAR_MM, OPEN_MM = 600, 1100
STOP_M = .7                                 # about where the car stops for a picture (Roam.h, 0.3 m + 0.4 s)
PUSHED = 1.15, 1.25, 1.5                # what learning is compared with: the same limits, nothing learned
KEPT, HIDDEN, WIDE, EPOCHS = 64, 48, 24, 9  # numbers kept of 384; size of the learner; directions; rounds
MOST, TOGETHER = 1.5, 9                     # most a direction moves away; directions that move together
LASER_M, RAMP, ALONE = .2, (.3, .5), (.5, 1.)   # correct fully from .5 m with a laser reading, from 1 m without


def profile(depth):
    """20 directions x 20 heights: 1/metres as the floor ahead scales it, less what bare floor would give."""
    a, b, lean, rough = floor_plane(depth)
    if a <= 0:
        return None, rough
    side = (np.arange(COLUMNS) - 9.5) / 10
    strips = np.stack([s.mean(1) for s in np.split(depth, COLUMNS, axis=1)])
    x = (strips - b - (lean * side)[:, None]) / a - INVERSE
    return x[:, TOP:BOTTOM].reshape(COLUMNS, -1, STEP).mean(2).astype(np.float32), rough


def resample(v, n):
    """The last axis, one value per direction, on `n` directions."""
    m = v.shape[-1]
    at = np.clip((np.arange(n) + .5) * m / n - .5, 0, m - 1)
    i = np.minimum(at.astype(int), m - 2)
    return v[..., i] * (1 - (at - i)) + v[..., i + 1] * (at - i)


def beside(x, ahead, rough):
    """What goes in next to the inner picture: the floor-scaled strips and the plain estimate, on 24 directions."""
    q = 1 / np.clip(ahead, .15, 3)
    r = np.repeat(np.clip(rough, 0, .3)[:, None, None] * 10, COLUMNS, 1)
    return resample(np.concatenate([np.clip(x, -3, 6), q[:, :, None], r], 2).transpose(0, 2, 1), WIDE).astype(np.float32)


def correct(ahead, said, laser):
    """The plain estimate moved to what was learned. (N, 20) metres each, `laser` metres or 0 for no reading.

    Thin things keep their place before their neighbours, which move together. What was learned may
    always say nearer. Straight ahead nothing is put beyond the laser."""
    half, far = TOGETHER // 2, ahead >= FAR
    said = np.where(said >= 1.95, FAR, np.clip(said, .1, FAR))      # it never learned beyond 2 m
    log = np.where(far, np.nan, np.log(said / np.clip(ahead, .1, FAR)))
    wide = np.pad(log, ((0, 0), (half, half)), constant_values=np.nan)
    near = np.stack([wide[:, i:i + COLUMNS] for i in range(TOGETHER)])
    none = np.isnan(near).all(0)
    more = np.exp(np.clip(np.nanmedian(np.where(none, 0, near), 0), 0, np.log(MOST))) - 1
    has = laser > LASER_M
    low, full = (np.where(has, a, b)[:, None] for a, b in zip(RAMP, ALONE))
    out = np.where(far, FAR, np.minimum(ahead * (1 + more * np.clip((ahead - low) / (full - low), 0, 1)), FAR))
    out = np.minimum(out, said)
    beam = np.maximum(np.median(out[:, BEAM], 1), .01)
    back = np.where(has, np.minimum(1, laser / beam), 1)[:, None]
    return np.where(out >= FAR, FAR, np.maximum(out * back, np.minimum(out, ahead)))


def network():
    import torch
    from torch import nn

    class Net(nn.Module):
        def __init__(self):
            super().__init__()
            self.near = nn.Sequential(nn.Dropout2d(.05), nn.Conv2d(KEPT, HIDDEN, 1), nn.GroupNorm(1, HIDDEN), nn.SiLU(),
                                      nn.Conv2d(HIDDEN, HIDDEN, 3, padding=1), nn.SiLU())
            self.across = nn.Sequential(nn.Dropout(.3), nn.Conv1d(HIDDEN * 13 + 22, 64, 1), nn.SiLU(),
                                        nn.Conv1d(64, 64, 5, padding=2), nn.SiLU(), nn.Dropout(.2))
            self.last = nn.Conv1d(128, 1, 1)
            nn.init.zeros_(self.last.weight)
            nn.init.zeros_(self.last.bias)

        def forward(self, z, a):
            h = self.across(torch.cat([self.near(z).flatten(1, 2), a], 1))
            return self.last(torch.cat([h, h.mean(2, keepdim=True).expand_as(h)], 1))[:, 0]     # log metres
    return Net()


class NumpyNet:
    """What network() answers, from its numbers alone: for a computer without torch."""
    device = "cpu"

    def __init__(self, numbers):
        shapes = {"near.1": (HIDDEN, KEPT, 1, 1), "near.2": (HIDDEN,), "near.4": (HIDDEN, HIDDEN, 3, 3),
                  "across.1": (64, HIDDEN * 13 + 22, 1), "across.3": (64, 64, 5), "last": (1, 128, 1)}
        wanted = {name + "." + part: shape if part == "weight" else shape[:1]
                  for name, shape in shapes.items() for part in ("weight", "bias")}
        self.n = {k: np.array(v, np.float32) for k, v in numbers.items()}
        if {k: v.shape for k, v in self.n.items()} != wanted or any(not np.isfinite(v).all() for v in self.n.values()):
            raise ValueError("invalid network")

    def __call__(self, z, a):
        n, silu = self.n, lambda v: v / (1 + np.exp(-np.clip(v, -60, 60)))

        def conv(v, name, pad):                 # over the last axis, (N, C, L)
            w = n[name + ".weight"]
            v = np.pad(v, ((0, 0), (0, 0), (pad, pad)))
            parts = np.lib.stride_tricks.sliding_window_view(v, w.shape[2], 2)
            return np.einsum("ncls,ocs->nol", parts, w, optimize=True) + n[name + ".bias"][None, :, None]
        h = np.einsum("nchw,oc->nohw", z, n["near.1.weight"][:, :, 0, 0], optimize=True) + n["near.1.bias"][None, :, None, None]
        flat = h.reshape(len(h), -1)
        mean, var = flat.mean(1), flat.var(1)
        h = (h - mean[:, None, None, None]) / np.sqrt(var + 1e-5)[:, None, None, None]
        h = silu(h * n["near.2.weight"][None, :, None, None] + n["near.2.bias"][None, :, None, None])
        parts = np.lib.stride_tricks.sliding_window_view(np.pad(h, ((0, 0), (0, 0), (1, 1), (1, 1))), (3, 3), (2, 3))
        h = silu(np.einsum("nchwst,ocst->nohw", parts, n["near.4.weight"], optimize=True) + n["near.4.bias"][None, :, None, None])
        h = np.concatenate([h.reshape(len(h), -1, h.shape[-1]), a], 1)
        h = silu(conv(silu(conv(h, "across.1", 0)), "across.3", 2))
        return conv(np.concatenate([h, np.repeat(h.mean(2, keepdims=True), h.shape[2], 2)], 1), "last", 0)[:, 0]


def device():
    import torch
    return "mps" if torch.backends.mps.is_available() else "cpu"


class Learned:
    def __init__(self, net, basis):
        self.net, self.basis, self.recordings = net, basis, ()
        self.plainly = isinstance(net, NumpyNet)
        if not self.plainly:
            self.device = next(net.eval().parameters()).device

    def said(self, z, x, ahead, rough):
        """Metres in 20 directions as learned, uncorrected. `z` from `keep`."""
        out, a = [], beside(x, ahead, rough)
        if self.plainly:
            return resample(np.exp(self.net(np.asarray(z, np.float32).transpose(0, 3, 1, 2), a)), COLUMNS)
        import torch
        with torch.inference_mode():
            for i in range(0, len(z), 256):
                part = torch.from_numpy(np.asarray(z[i:i + 256], np.float32).transpose(0, 3, 1, 2)).to(self.device)
                out.append(self.net(part, torch.from_numpy(a[i:i + 256]).to(self.device)).cpu().numpy())
        return resample(np.exp(np.concatenate(out)), COLUMNS)

    def look(self, depth, inner, laser):
        """(plain estimate, the learned one or None, rough, the learned one without limits). `inner` from Eyes.look, `laser` metres or 0."""
        ahead, rough = distances(depth)
        x, _ = profile(depth)
        if x is None or not np.isfinite(ahead).all():
            return ahead, None, rough, None
        said = self.said(keep(inner[None], self.basis), x[None], ahead[None], np.array([rough]))
        out = correct(ahead[None], said, np.array([laser]))[0]
        good = np.isfinite(out).all() and np.isfinite(said).all()
        return ahead, (out if good else None), rough, (said[0] if good else None)

    def plain(self):
        return dict(net={k: v.cpu().tolist() for k, v in self.net.state_dict().items()},
                    basis={k: np.asarray(v, float).round(6).tolist() for k, v in self.basis.items()})


def load(path):
    try:
        whole = json.loads(Path(path).read_text())
        # Validate with the same inference engine as the Deck, even if this host has torch.
        plain = NumpyNet(whole["net"])
        with np.errstate(over="raise", invalid="raise", under="raise"):
            probe = np.exp(plain(np.zeros((1, KEPT, 13, WIDE), np.float32), np.zeros((1, 22, WIDE), np.float32)))
        if probe.shape != (1, WIDE) or not np.isfinite(probe).all():
            return None
        try:
            import torch
            net = network()
            net.load_state_dict({k: torch.tensor(v) for k, v in whole["net"].items()})
            net.to(device())
        except ImportError:
            net = plain
        basis = {k: np.array(whole["basis"][k], np.float32) for k in ("mean", "ways")}
        if basis["ways"].shape != (384, KEPT) or basis["mean"].shape != (384,) or any(not np.isfinite(v).all() for v in basis.values()):
            return None
        out = Learned(net, basis)
        out.recordings = tuple(whole.get("recordings", ()))
        return out
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError, ArithmeticError):
        return None


def keep(inner, basis):
    """The 64 strongest ways the inner picture varies, all by one scale: strong ones stay strong."""
    return ((inner - basis["mean"]) @ basis["ways"]).astype(np.float16)


def mark(basis):
    """Pictures looked at with another basis cannot be mixed with these."""
    return hashlib.sha256(basis["mean"].tobytes() + basis["ways"].tobytes()).hexdigest()[:16]


def basis_of(inner):
    f = inner.reshape(-1, inner.shape[-1]).astype(np.float64)
    size, ways = np.linalg.eigh(np.cov((f - f.mean(0)).T))
    return dict(mean=f.mean(0).astype(np.float32), ways=(ways[:, -KEPT:] / np.sqrt(size[-1])).astype(np.float32))


def readings(folder):
    with open_log(folder) as lines:
        for line in lines:
            if '"front"' not in line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            yield e


def pictures(folder, rows=None):
    """[(file, laser mm or -1, capture ms, knock)] from a recording or one verified run."""
    seen, laser, moving = [], {}, []
    runs = {}
    for e in readings(folder) if rows is None else rows:
        r = e.get("roam")
        if rows is not None and isinstance(r, dict) and r.get("run") and isinstance(r.get("legs"), list):
            runs.setdefault((e.get("epoch"), r["at"]), []).append(e)
        if e.get("front") and (e["front"][0] > 0 or e.get("front_status") in NOTHING):
            laser[e["front"][1]] = e["front"][0]
        if e.get("active", "STOP") != "STOP" and e.get("ms"):
            moving.append(e["ms"])
        if e.get("type") == "frame" and e.get("jpeg_mode") == "RGB" and not e.get("vbus") and e.get("capture_us"):
            seen.append((folder / f"{e['seq']}.jpg", capture_ms(e)))
    if not laser:
        return []
    ends = []
    for rows in (read(folder) if rows is None else runs).values():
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


def opened(files):
    from PIL import Image
    out = []
    for f in files:
        try:
            out.append((f, Image.open(f[0]).convert("RGB")))
        except (OSError, ValueError):
            pass                                # one broken picture must not end all learning
    return out


def basis_for(folder, eyes, folders, selected=None):
    """The kept basis, or a new one from pictures spread over all recordings."""
    path = folder / "basis.npz"
    try:
        return dict(np.load(path))
    except (OSError, ValueError, zipfile.BadZipFile):
        pass
    some = [f for c in folders if has_log(c) for f in (pictures(c) if selected is None else selected[c.name])[::12]]
    some = opened(some[::max(1, len(some) // 500)])
    if len(some) < 50:
        return None
    inner = np.concatenate([eyes().look([i for _, i in some[k:k + 16]])[1] for k in range(0, len(some), 16)])
    basis = basis_of(inner)
    temp = path.with_suffix(".tmp")
    with open(temp, "wb") as f:
        np.savez(f, **basis)
    temp.replace(path)
    return basis


def gather(model, folder, folders, *, selected=None):
    data, made = folder / "seen", []
    data.mkdir(parents=True, exist_ok=True)

    def eyes():
        if not made:
            from depth_view import eyes_of
            made.append(eyes_of(model))
        return made[0]
    basis = basis_for(folder, eyes, folders, selected)
    if basis is None:
        return
    for c in folders:
        target = data / (c.name + ".npz")
        if not has_log(c):
            continue
        size, old = log_size(c), None
        if selected is None and target.exists():
            try:
                old = dict(np.load(target))
            except (OSError, ValueError, zipfile.BadZipFile):
                pass                            # made again
        if old is not None and str(old.get("basis")) != mark(basis):
            old = None
        if old is not None and int(old.get("size", -1)) == size:
            continue
        # One recording can hold many runs: only what came since is looked at.
        had = set(old["at"].tolist()) if old is not None else ()
        some, kept = [f for f in (pictures(c) if selected is None else selected[c.name]) if f[2] not in had], []
        for i in range(0, len(some), 16):
            images = opened(some[i:i + 16])
            if not images:
                continue
            depths, inner = eyes().look([i for _, i in images])
            for ((_, mm, at, knock), _), depth, z in zip(images, depths, keep(inner, basis)):
                x, rough = profile(depth)
                if x is not None:
                    kept.append((z, x, distances(depth)[0], rough, mm, at, knock))
        names = ("z", "x", "ahead", "rough", "mm", "at", "knock")
        empty = [np.empty((0, 13, WIDE, KEPT), np.float16), np.empty((0, 20, 20)), np.empty((0, 20))] + [np.empty(0)] * 4
        columns = dict(zip(names, map(np.array, zip(*kept)) if kept else empty))
        if old is not None and len(old["mm"]):
            columns = {k: np.concatenate([old[k], v]) if len(v) else old[k] for k, v in columns.items()}
        temp = target.with_suffix(".tmp")
        with open(temp, "wb") as f:
            np.savez(f, size=size, basis=mark(basis), **columns)
        temp.replace(target)


def known(data):
    """Everything collected, as one dict of arrays. `g` numbers the recordings."""
    files = [f for f in sorted(data.glob("*.npz"))]
    parts = [dict(np.load(f)) for f in files]
    some = [i for i, d in enumerate(parts) if len(d["mm"])]
    if not some:
        return None, []
    all_ = {k: np.concatenate([parts[i][k] for i in some]) for k in parts[some[0]] if k not in ("size", "basis")}
    all_["g"] = np.concatenate([[n] * len(parts[i]["mm"]) for n, i in enumerate(some)])
    good = (all_["rough"] <= ROUGH) & np.isfinite(all_["ahead"]).all(1)
    return {k: v[good] for k, v in all_.items()}, [files[i].stem for i in some]


def one_cycle(i, total, most=2e-3):
    """(step size, first beta) of step i, as torch's OneCycleLR gives them by default: up for 30 %, then down to nearly nothing."""
    up = .3 * total - 1
    turn = lambda a, b, part: b + (a - b) / 2 * (np.cos(np.pi * part) + 1)
    if i <= up:
        return turn(most / 25, most, i / up), turn(.95, .85, i / up)
    part = (i - up) / (total - 1 - up)
    return turn(most, most / 25e4, part), turn(.85, .95, part)


class AdamW:
    """torch.optim.AdamW with OneCycleLR, by hand: torch's own loads its compiler, and that needs sympy, which the Deck has not."""

    def __init__(self, net, total, decay=.05):
        import torch
        self.rows = [(p, torch.zeros_like(p), torch.zeros_like(p)) for p in net.parameters()]
        self.total, self.decay, self.done, self.no_grad = total, decay, 0, torch.no_grad

    def step(self):
        size, beta = one_cycle(self.done, self.total)
        self.done += 1
        with self.no_grad():
            for p, mean, square in self.rows:
                p.mul_(1 - size * self.decay)
                mean.lerp_(p.grad, 1 - beta)
                square.mul_(.999).addcmul_(p.grad, p.grad, value=1 - .999)
                p.addcdiv_(mean, (square.sqrt() / (1 - .999 ** self.done) ** .5).add_(1e-8), value=-size / (1 - beta ** self.done))
                p.grad = None


def fit(d, use, basis=None, seed=0):
    """Learn from the pictures in `use`. Laser readings below 150 mm fill the view and teach nothing."""
    import torch
    torch.manual_seed(seed)
    dev, use = device(), np.where(use & ((d["mm"] < 0) | (d["mm"] > 150)))[0]
    none, metres = d["mm"][use] < 0, np.where(d["mm"][use] < 0, 2., d["mm"][use] / 1000)
    # Long recordings and common distances must not drown the others.
    band = np.digitize(np.where(none, 2.3, metres), [.3, .45, .6, .9, 1.2, 1.6, 2.1])
    w = 1 / np.maximum(300, np.bincount(d["g"][use].astype(int))[d["g"][use].astype(int)])
    w = w / np.sqrt(np.bincount(band)[band])
    f32 = lambda v: torch.from_numpy(np.asarray(v, np.float32))
    y, w, none = f32(np.log(metres)), f32(w / w.mean()), torch.from_numpy(none)
    a, net = torch.from_numpy(beside(d["x"][use], d["ahead"][use], d["rough"][use])), network().to(dev)
    steps = max(1, EPOCHS * len(use) // 64)
    opt = AdamW(net, steps + 1)
    net.train()
    order = torch.cat([torch.randperm(len(use)) for _ in range(EPOCHS + 1)])
    for i in range(steps):
        b = order[i * 64:(i + 1) * 64]
        z, s = f32(d["z"][use[b.numpy()]].transpose(0, 3, 1, 2)).to(dev), a[b].to(dev)
        if torch.rand(1) < .5:
            z, s = z.flip(3), s.flip(2)
        q = net(z, s)[:, 8:16]                                  # the directions the laser covers
        e = (torch.softmax(-q * 6, 1) * q).sum(1) - y[b].to(dev)
        e = torch.where(none[b].to(dev), torch.relu(-e), e)     # nothing within its reach: only "near" is wrong
        loss = (torch.nn.functional.huber_loss(e, torch.zeros_like(e), delta=.15, reduction="none") * w[b].to(dev)).mean()
        loss.backward()
        opt.step()
    return Learned(net, basis)


def lane(plain, learned, mm, said=None):
    """Metres free straight on as the car gets them, the laser of that moment included."""
    return np.array([clear(settle(p, max(m, 0) / 1000, v, s), "F")
                     for p, v, m, s in zip(plain, learned, mm, [None] * len(mm) if said is None else said)])


def clear_plain(ahead):
    from depth_view import clear
    return np.array([clear(a, "F") for a in ahead])


def score(d, ahead, use, blind=None, said=None):
    """What the car would get from this estimate on the pictures in `use`. The laser is both teacher and, in the
    car, a helper: `blind`, the estimate made without it, shows what the camera is worth alone."""
    mm, free = d["mm"][use], lane(d["ahead"][use], ahead[use], d["mm"][use], None if said is None else said[use])
    g, k = d["g"][use], d["knock"][use]
    near, open_, both = (mm > 250) & (mm < NEAR_MM), (mm > OPEN_MM) | (mm < 0), (mm > 450) & (mm < 2000)
    seen_at = clear_plain(d["ahead"][use])
    beside = (seen_at >= .75) & (seen_at < 1.2) & (mm >= 1800 * seen_at)
    mid = (mm >= 750) & (mm < 1200)
    share = lambda v, none: round(float(v.mean()), 3) if len(v) else none
    knocks = {(a, b) for a, b in zip(g, k) if b}
    alone = lane(d["ahead"][use], (ahead if blind is None else blind)[use], np.zeros(len(mm)),
                 None if said is None else said[use])
    return dict(alone=round(float(np.median(np.abs(alone[both] - mm[both] / 1000))), 3) if both.any() else 9.,
                error=round(float(np.median(np.abs(free[both] - mm[both] / 1000))), 3) if both.any() else 9.,
                noticed=share(free[near] <= STOP_M, 0.), stops=share(free[open_] <= STOP_M, 1.),
                missed=share(alone[mid] >= 1.2, 0.),       # the camera alone calls far what is not
                past=share(free[beside] >= 1.2, 0.),        # the laser may look past what the camera sees
                beyond=share(free[both] > 1.3 * mm[both] / 1000, 1.),
                near=int(near.sum()), open=int(open_.sum()), knocks=len(knocks),
                seen=len({(a, b) for a, b, v in zip(g, k, free) if b and v <= STOP_M}))


def parts(g):
    size = np.bincount(g.astype(int))
    load, part = [0] * FOLDS, np.zeros(len(size), int)
    for i in np.argsort(-size):
        part[i] = int(np.argmin(load))
        load[part[i]] += size[i]
    return part[g.astype(int)]


def better(old, new):
    return (new["error"] < old["error"] and new["error"] <= BETTER * old["error"] and new["alone"] < old["alone"] and new["noticed"] >= old["noticed"] - .01
            and new["stops"] <= old["stops"] + .01 and new["beyond"] <= old["beyond"] + .01 and new["missed"] <= old["missed"] + .01
            and new["seen"] >= old["seen"])


def exam(d, basis, current=None, names=()):
    """(learned from everything, report). The report judges each picture by a learner that never saw its recording.

    It must beat the plain estimate. When the car already uses something learned, the two are
    also compared, only on recordings neither has seen; without enough of those it stays.
    """
    fold, every = parts(d["g"]), np.ones(len(d["mm"]), bool)
    laser = np.maximum(d["mm"], 0) / 1000

    def says(net, use):
        said = net.said(*(d[k][use] for k in ("z", "x", "ahead", "rough")))
        return correct(d["ahead"][use], said, laser[use]), correct(d["ahead"][use], said, 0 * laser[use]), said
    learned, blind, said = d["ahead"].copy(), d["ahead"].copy(), d["ahead"].copy()
    for k in range(FOLDS):
        if (fold == k).any() and (fold != k).any():
            learned[fold == k], blind[fold == k], said[fold == k] = says(fit(d, fold != k), fold == k)
    old, new = score(d, d["ahead"], every), score(d, learned, every, blind, said)
    net = fit(d, every, basis)
    report = dict(pictures=len(d["mm"]), recordings=int(d["g"].max()) + 1, plain=old, learned=new)
    # What the car will use has seen all this itself, so this only catches one that went wrong.
    report["saved"] = score(d, *(lambda a, b, c: (a, every, b, c))(*says(net, every)))
    # The laser helps any estimate that says far. So learning must also beat the plain one pushed further, under the same limits.
    report["pushed"] = []
    for k in PUSHED:
        far = np.minimum(k * d["ahead"], 1.94)
        got = score(d, correct(d["ahead"], far, laser), every, correct(d["ahead"], far, 0 * laser), far)
        report["pushed"].append({m: got[m] for m in ("error", "alone")})
    # `past` also has a rise that was there before anything was freed (docs/Driving-Loop.md); this holds the freed part.
    report["held"] = score(d, learned, every, blind)["past"]
    beats = new["past"] <= report["held"] + .01 and all(new["error"] < p["error"] and new["alone"] <= p["alone"] for p in report["pushed"])
    ok = len(d["mm"]) >= FEWEST and old["near"] >= 100 and beats and better(old, new) and better(old, report["saved"])
    if current is not None:
        fresh = np.array([n not in current.recordings for n in names], bool)[d["g"].astype(int)]
        report["fresh"] = int(fresh.sum())
        enough = False
        if fresh.any():
            now, dark, told = d["ahead"].copy(), d["ahead"].copy(), d["ahead"].copy()
            now[fresh], dark[fresh], told[fresh] = says(current, fresh)
            a, b, c = score(d, d["ahead"], fresh), score(d, now, fresh, dark, told), score(d, learned, fresh, blind, said)
            enough = b["near"] >= 40 and b["open"] >= 200
            report["current"], report["against"] = b, c
            ok = ok and c["error"] < b["error"] and c["noticed"] >= b["noticed"] and c["seen"] >= b["seen"]
        report["withdraw"] = bool(enough and (b["noticed"] < a["noticed"] - .05 or b["error"] > a["error"]))
        ok = ok and enough
    report["passed"] = bool(ok)
    return net, report


def save(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value))
    temp.replace(path)


def back(folder):
    """The car uses what it used before; the two change places. True when there was one.

    It counts as knowing the other one's recordings too: only new ones can bring something else into the car."""
    current, previous = folder / "current.json", folder / "previous.json"
    if load(previous) is None:
        return False
    good = json.loads(previous.read_text())
    try:
        bad = json.loads(current.read_text())
    except (OSError, ValueError):
        bad = None
    if bad:
        good["recordings"] = sorted({*good.get("recordings", ()), *bad.get("recordings", ())})
    save(current, good)
    if bad:
        save(previous, bad)
    else:
        previous.unlink()
    return True


def lesson(model, folder, captures, fresh=0):
    """One round of the loop. True when the car's own copy was replaced. fresh: no exam with fewer new pictures since the last one."""
    folder.mkdir(parents=True, exist_ok=True)
    gather(model, folder, [c for c in sorted(captures.iterdir()) if c.is_dir() and c.name[:10] >= SINCE])
    d, names = known(folder / "seen")
    if d is None or len(d["mm"]) < FEWEST:
        print("pictures", 0 if d is None else len(d["mm"]), "of", FEWEST, flush=True)
        return False
    try:
        had = json.loads((folder / "exams.jsonl").read_text().splitlines()[-1])["pictures"]
    except (OSError, ValueError, LookupError, TypeError):
        had = 0
    if fresh and had and len(d["mm"]) - had < fresh:
        print(json.dumps(dict(nothing_new=len(d["mm"]) - had, pictures=len(d["mm"]))), flush=True)
        return False
    current = folder / "current.json"
    net, report = exam(d, dict(np.load(folder / "basis.npz")), load(current), names)
    if report.get("withdraw"):
        current.replace(folder / "withdrawn.json")     # worse than nothing learned on new recordings
    report["at"] = time.strftime("%F %T")
    report["replaced"] = bool(report["passed"] and (folder / "auto").exists())
    if report["passed"]:
        whole = dict(**net.plain(), report=report, recordings=names)
        save(folder / "candidate.json", whole)
        if report["replaced"]:
            if load(current) is not None:       # the last good one stays, for `back`
                save(folder / "previous.json", json.loads(current.read_text()))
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
    if sys.argv[1:2] == ["--back"]:
        return 0 if back(Path(sys.argv[2])) else 1
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("model", type=Path)
    p.add_argument("folder", type=Path)
    p.add_argument("captures", type=Path)
    p.add_argument("--fresh", type=int, default=0, metavar="N", help="only with N new pictures since the last exam")
    p.add_argument("--with-parent", action="store_true", help="end when the program that started this ends")
    a = p.parse_args()
    if a.with_parent:
        threading.Thread(target=leave_with, args=(os.getppid(),), daemon=True).start()
    lesson(a.model, a.folder, a.captures, a.fresh)


if __name__ == "__main__":
    sys.exit(main())
