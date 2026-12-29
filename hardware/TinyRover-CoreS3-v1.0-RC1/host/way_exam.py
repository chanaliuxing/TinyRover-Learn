"""Can the car learn from its recordings which way to go? Teaches and examines, offline. Nothing here ever drives.

    python way_exam.py MODEL CAPTURES [CAPTURES...] --out FOLDER

First way_count.py with the pictures: below its lines nothing is taught. Then one picture a choice, the last one before
it, is looked at with the depth network the car already has. A small model (17 numbers, logistic) learns how likely the
way it chose goes well. It never sees in teaching what it is asked in the exam: recordings are split, never pictures.
Passed only when all of these hold, fixed on 2026-12-28 before any real recording was looked at:
  score       AUC at least .65 (.5 is a guess, 1 is perfect)
  rules       .05 more than the front range alone, and than the depth with the car's rule. Each of the two gets the
              better of its raw number and a small model of its own
  shuffled    more than 95 % of 200 exams with the answers mixed up inside each stretch of driving
  sides       told of the other side of the picture instead of its own, it must do worse: else it knows where it is
              dangerous, not which way to go. Only turns that the car's rule did not choose can show this: where the rule
              takes the freer side, "the other side is near" is a sign of a narrow place. Below 15 bad ones nobody can tell
  void        what has nothing to do with the view (how many pictures, the time, which recording) must stay under .65
              and, once the score is reached, .05 below it. Else the exam counts for nothing
What it cannot show: the car mostly tried the way that looked free, so nobody knows how the other way would have gone.
The score on ways that its rule did not choose is therefore given on its own. A good one and a bad one are only compared
when the same model judged both. With few answers even a real gain often fails, so "failed" is weak proof. All this is one home; it is no yes to drive.
FOLDER gets exam.md, exam.json, exams.jsonl (every exam ever taken) and `looked`, numbers without pictures.
"""
import argparse
import contextlib
import hashlib
import io
import json
import os
import sys
import time
import zipfile
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))       # also under `python -I`

import numpy as np                                  # noqa: E402

import experience
import way_count                                    # noqa: E402
from depth_view import CAUTION, HALF, ROUGH, SIDE, clear, distances      # noqa: E402
from eye_learn import NOTHING                       # noqa: E402
from freespace import FAR                           # noqa: E402
from roam_eyes import free_floor, settle            # noqa: E402
from way_count import WAYS, save                    # noqa: E402

LEAST_AUC, MORE, SHUFFLES, DRAWS, FOLDS = .65, .05, 200, 1000, 5
LEAST_SIDES = 15                        # bad turns that the rule did not choose
HELD, PARTS = 10., 8                    # how strongly the model is held back; numbers kept of the inner picture
ORDER = tuple(WAYS)                     # FL, F, FR: left to right, as in the picture
COLUMNS = {"FL": slice(0, 10), "F": slice(7, 17), "FR": slice(14, 24)}     # of the 24 of the inner picture
GROWN = 1.25                            # a new exam only with this many times the answers of the last one


# ---- From pictures to numbers

def turn(ahead, way):
    """Free metres when it does turn that way, as in roam_eyes.free_floor."""
    x, y, free = ahead, -SIDE * ahead, FAR
    for r in (2.5 * way, 1.2 * way):
        hit = (ahead < FAR) & (np.abs(np.hypot(x, y - r) - abs(r)) < HALF)
        if hit.any():
            free = min(free, float(x[hit].min()))
    return free


def describe(depth, inner, mm):
    """What one picture says of the three ways, or None for one that cannot be judged. `mm` of the laser or 0."""
    ahead, rough = distances(depth)
    if not np.isfinite(ahead).all() or rough > ROUGH:
        return None
    eyes = free_floor(settle(ahead, max(mm, 0) / 1000), rough)
    return dict(lane=[clear(ahead, w) for w in ORDER], turn=[turn(ahead, 1), clear(ahead, "F"), turn(ahead, -1)],
                eyes=eyes, rough=rough, inner=np.stack([inner[:, COLUMNS[w]].mean((0, 1)) for w in ORDER]))


def feature_checksum(features):
    digest = hashlib.sha256()
    for name, a in sorted(features.items()):
        digest.update(f"{name}:{a.shape}:{a.dtype}".encode())
        digest.update(a.tobytes())
    return digest.hexdigest()


def look(rows, model, out):
    """The numbers of every choice, a small file a recording, so that a stop loses one recording at most."""
    from PIL import Image
    kept, eyes, got, onnx = Path(out) / "looked", None, [], Path(model) / "depth.onnx"
    from roam_eyes import __file__ as eyes_file
    from depth_view import __file__ as view_file
    version = hashlib.sha256(experience.VERSION.encode())
    files = [onnx] if onnx.is_file() else sorted(p for p in Path(model).glob("*") if p.is_file())
    for path in [Path(__file__), Path(eyes_file), Path(view_file), *files]:
        version.update(path.name.encode())
        with path.open("rb") as source:
            while block := source.read(1024 * 1024):
                version.update(block)
    maker = version.hexdigest()
    kept.mkdir(exist_ok=True)
    for name in sorted({r["capture"] for r in rows}):
        mine = [r for r in rows if r["capture"] == name]
        file, seqs = kept / (name + ".npz"), [r["seq"] for r in mine]
        inputs = hashlib.sha256(json.dumps([(r["photo"], r["front"], r["status"]) for r in mine]).encode()).hexdigest()
        try:
            with open(file, "rb") as raw, np.load(raw) as f:
                d = dict(f)
            if (d["seq"].tolist() != seqs or str(d.pop("maker")) != maker + inputs
                    or str(d.pop("checksum")) != feature_checksum(d)):
                d = None
        except (OSError, ValueError, KeyError, TypeError, EOFError, zipfile.BadZipFile, zlib.error):
            d = None
        if d is None:
            if eyes is None:
                from depth_view import eyes_of
                eyes = eyes_of(model)
            said = []
            for r in mine:
                try:
                    path = Path(r["folder"]) / f"{r['seq']}.jpg"
                    raw = path.read_bytes() if not path.is_symlink() else b""
                    if hashlib.sha256(raw).hexdigest() != r["photo"]:
                        raise ValueError("image changed after indexing")
                    with Image.open(io.BytesIO(raw)) as im:
                        (depth,), (inner,) = eyes.look([im.convert("RGB")])
                    said.append(describe(depth, inner, r["front"]))
                except (OSError, ValueError):
                    said.append(None)
            blank = dict(lane=[np.nan] * 3, turn=[np.nan] * 3, eyes=[np.nan] * 3, rough=np.nan, inner=np.zeros((3, 384)))
            d = {k: np.array([(s or blank)[k] for s in said], np.float32) for k in blank}
            d["seq"] = np.array(seqs)
            temp = file.with_suffix(f".{os.getpid()}")
            with open(temp, "wb") as f:
                np.savez(f, maker=maker + inputs, checksum=feature_checksum(d), **d)
            os.replace(temp, file)
        got.append(d)
    order = sorted(range(len(rows)), key=lambda i: rows[i]["capture"])          # stable, as above
    rows = [rows[i] for i in order]
    d = {k: np.concatenate([g[k] for g in got]) for k in got[0]}
    good = np.isfinite(d["rough"])
    return [r for r, g in zip(rows, good) if g], {k: v[good] for k, v in d.items()}


def data(rows, d):
    """Everything the exam needs, as arrays: y, g, way (0 left, 1 straight, 2 right), the numbers of the three ways."""
    pick = lambda k: np.array([r[k] for r in rows], float)
    mm, status = pick("front"), pick("status")
    first = {g: min(r["wall"] for r in rows if r["g"] == g) for g in {r["g"] for r in rows}}
    wall = pick("wall")
    return dict(y=pick("good").astype(int), g=pick("g").astype(int), way=np.array([ORDER.index(r["way"]) for r in rows]),
                dice=~np.array([r["rule"] for r in rows], bool),
                front=np.where(mm > 0, mm / 1000, np.where(np.isin(status, NOTHING), 4., 0.)),
                nothing=((mm <= 0) & np.isin(status, NOTHING)).astype(float), fault=((mm <= 0) & ~np.isin(status, NOTHING)).astype(float),
                lane=d["lane"], turn=d["turn"], eyes=d["eyes"], rough=d["rough"], inner=d["inner"],
                aside=np.c_[pick("pictures"), pick("age_ms"), pick("since_ms") / 1000, pick("leg"), pick("g"),
                            wall / 86400 % 1, (wall - [first[r["g"]] for r in rows]) / 60,
                            np.unique([r["capture"] for r in rows], return_inverse=True)[1]])


# ---- The small models

def log(v):
    return np.log(np.clip(v, .1, 4.))


def numbers(d, way, side):
    """17 less PARTS numbers for going `way` in each picture; `side` is the way it is called, for left and right as such."""
    n, i = np.arange(len(way)), way
    other = np.where(i == 1, np.minimum(d["turn"][:, 0], d["turn"][:, 2]), d["turn"][n, 2 - i])
    return np.c_[log(d["lane"][n, i]), log(d["turn"][n, i]), log(d["lane"][:, 1]), log(other), log(d["front"]), d["nothing"], d["rough"] * 10,
                 side != 1, side == 2]


def coefficients(x, y, held=HELD):
    """Logistic, by Newton's steps. Every number is first measured in its own spread."""
    mean, spread = x.mean(0), x.std(0)
    spread = np.where(spread > 1e-9, spread, 1)
    z = np.c_[(x - mean) / spread, np.ones(len(x))]
    w, keep = np.zeros(z.shape[1]), np.r_[np.full(x.shape[1], held), 1e-6]
    for _ in range(25):
        p = 1 / (1 + np.exp(-np.clip(z @ w, -30, 30)))
        step = np.linalg.solve((z * (p * (1 - p) + 1e-9)[:, None]).T @ z + np.diag(keep), z.T @ (p - y) + keep * w)
        w -= step
        if np.abs(step).max() < 1e-6:
            break
    return mean, spread, w


def fit(x, y, held=HELD):
    mean, spread, w = coefficients(x, y, held)
    return lambda q: np.c_[(q - mean) / spread, np.ones(len(q))] @ w


def auc(s, y, fold=None):
    """How often a good one is put above a bad one; half for the same number. With `fold` only those that one model judged:
    the levels of two models differ by what they were taught, and that says nothing."""
    if fold is not None:
        some = [(auc(s[fold == f], y[fold == f]), (y[fold == f] == 1).sum() * (y[fold == f] == 0).sum()) for f in np.unique(fold)]
        many = sum(w for _, w in some)
        return float(sum(a * w for a, w in some) / many) if many else .5
    good, bad = np.sort(s[y == 1]), s[y == 0]
    if not len(good) or not len(bad):
        return .5
    return float(1 - (np.searchsorted(good, bad, "left") + np.searchsorted(good, bad, "right")).mean() / 2 / len(good))


def split(g, y):
    """Whole stretches of driving into FOLDS parts with about as many bad ones in each."""
    load, part = np.zeros((FOLDS, 2)), {}
    for one in sorted(set(g.tolist()), key=lambda k: (-(y[g == k] == 0).sum(), -(g == k).sum(), k)):
        part[one] = min(range(FOLDS), key=lambda f: (load[f][0], load[f][1], f))
        load[part[one]] += (y[g == one] == 0).sum(), (g == one).sum()
    return np.array([part[k] for k in g.tolist()])


def projection(inner):
    """Fit only on the pictures of the teaching groups."""
    some = inner.reshape(-1, inner.shape[-1]).astype(float)
    mean = some.mean(0)
    size, ways = np.linalg.eigh(np.cov((some - mean).T))
    return mean, ways[:, -PARTS:] / max(np.sqrt(size[-1]), 1e-9)


class Exam:
    """The split is made once from the real answers, and what the inner picture is boiled down to knows no answers."""

    def __init__(self, d):
        self.d, self.fold = d, split(d["g"], d["y"])
        self.folds = [f for f in range(FOLDS) if (self.fold == f).any()]
        assert not any(set(d["g"][self.fold == f]) & set(d["g"][self.fold != f]) for f in self.folds)
        way, turned = d["way"], 2 - d["way"]
        plain, back, n = numbers(d, way, way), numbers(d, turned, way), np.arange(len(way))
        self.x, self.turned = [], []
        for f in self.folds:
            mean, ways = projection(d["inner"][self.fold != f])
            self.x.append(np.c_[plain, (d["inner"][n, way] - mean) @ ways])
            self.turned.append(np.c_[back, (d["inner"][n, turned] - mean) @ ways])

    def answers(self, x, y, also=None):
        """What is said of every choice by a model that never saw its stretch of driving. `x` one a fold, or one for all."""
        out, second = np.zeros(len(y)), np.zeros(len(y))
        for i, f in enumerate(self.folds):
            here, one = self.fold == f, x[i] if isinstance(x, list) else x
            model = fit(one[~here], y[~here])
            out[here] = model(one[here])
            if also is not None:
                second[here] = model(also[i][here])
        return out if also is None else (out, second)


def draws(d, fold, scores, seed=2):
    """The same exam on other stretches of driving, drawn at random: how much of this is chance?"""
    r, names = np.random.default_rng(seed), np.unique(d["g"])
    where, out = {k: np.where(d["g"] == k)[0] for k in names}, []
    for _ in range(DRAWS):
        i = np.concatenate([where[k] for k in r.choice(names, len(names))])
        if 0 < d["y"][i].sum() < len(i):
            out.append([auc(s[i], d["y"][i], fold[i]) for s in scores])
    return np.array(out)


def exam(d, shuffles=SHUFFLES):
    y, way = d["y"], d["way"]
    e, n = Exam(d), np.arange(len(y))
    mark = lambda s, use=slice(None), y=y: auc(s[use], y[use], e.fold[use])
    learned, turned = e.answers(e.x, y, e.turned)
    side = np.c_[way != 1, way == 2]
    front = d["front"]
    eyes = np.where(np.isfinite(d["eyes"][n, way]), d["eyes"][n, way], d["lane"][n, way])
    rule, car = np.minimum(CAUTION * d["lane"][n, way], front), np.minimum(eyes, front)
    best = lambda some: max(some, key=mark)
    against = dict(front=best([front, e.answers(np.c_[log(front), d["nothing"], d["fault"], side], y)]),
                   rule=best([rule, car, e.answers(np.c_[log(d["lane"][n, way]), log(eyes), log(front), d["nothing"], d["fault"], side], y)]))
    aside = e.answers(d["aside"], y)
    r, luck = np.random.default_rng(1), []
    for _ in range(shuffles):
        mixed = y.copy()
        for k in np.unique(d["g"]):
            i = np.where(d["g"] == k)[0]
            mixed[i] = y[r.permutation(i)]
        luck.append(mark(e.answers(e.x, mixed), y=mixed))
    luck, a = np.array(luck), mark(learned)
    got = {k: mark(v) for k, v in against.items()}
    many = draws(d, e.fold, [learned, *against.values()])
    dice = d["dice"]
    turns = (way != 1) & dice
    t = {k: v[turns] for k, v in d.items()}
    enough = (t["y"] == 0).sum() >= LEAST_SIDES and t["y"].any()
    sides = draws(t, e.fold[turns], [learned[turns], turned[turns]]) if enough else np.empty((0, 2))
    out = dict(choices=len(y), bad=int((y == 0).sum()), groups=len(np.unique(d["g"])), learned=a,
               range=np.percentile(many[:, 0], [2.5, 97.5]).tolist(), **got,
               ahead=np.percentile(many[:, 0] - many[:, 1:].max(1), [2.5, 97.5]).tolist(),
               luck_95=float(np.percentile(luck, 95)), luck_most=float(luck.max()), luck_share=float((luck < a).mean()),
               turns=int(turns.sum()), turns_bad=int((t["y"] == 0).sum()), turns_auc=mark(learned, turns), turned_auc=mark(turned, turns),
               told=bool(enough),
               sides=float((sides[:, 0] > sides[:, 1]).mean()) if len(sides) else 0., aside=mark(aside),
               dice=int(dice.sum()), dice_bad=int((y[dice] == 0).sum()), dice_auc=mark(learned, dice),
               each={w: mark(learned, way == i) for i, w in enumerate(ORDER)})
    out["void"] = out["aside"] >= LEAST_AUC or a >= LEAST_AUC and out["aside"] > a - MORE
    out["held"] = dict(score=a >= LEAST_AUC, front=a >= got["front"] + MORE, rule=a >= got["rule"] + MORE,
                       shuffled=out["luck_share"] > .95, sides=out["sides"] >= .95)
    out["word"] = "void" if out["void"] else "passed" if all(out["held"].values()) else "failed"
    return out


# ---- What a person reads

def verdict(r):
    if r["void"]:
        return "作废：光看张数、时间、录像编号就快能猜对，这次成绩不能用，先查数据是怎么整理的。"
    if r["word"] == "passed":
        return "过了。旧录像能教会它选方向，但只是同一个家里的预考。上车试要你另外同意；换一个没见过的房间再考更有说服力。"
    held = r["held"]
    if held["score"] and held["shuffled"] and not r["told"]:
        return "没过，也说不准。它能看出哪里危险，但不由规则定的左右转里坏结果太少，看不出会不会选边。不上车，下次采数据多让它随机选左右。"
    if held["score"] and held["shuffled"] and not held["sides"]:
        return "没过。它学会了看哪里危险，没有证明会选哪一边。不上车，去采左右都试过的新数据。"
    if held["score"] and held["shuffled"]:
        return "没过。它学到了一点，但没有比现在的规则好出 0.05，换上去没有意义。不上车。"
    return "没过。用旧录像没有教会选方向。不上车，先换地方采数据。"


def table(r):
    f, yes = lambda v: f"{v:.2f}", lambda b: "过" if b else "没过"
    h, text = r["held"], ["# 试教选方向：考试结果", "", verdict(r), "", "0.5 等于瞎猜，1 是全对。", "", "| 考什么 | 成绩 | 要求 | 结果 |", "|---|---|---|---|"]
    text += [f"| 学出来的 | {f(r['learned'])}（95% 范围 {f(r['range'][0])}–{f(r['range'][1])}） | 至少 {LEAST_AUC} | {yes(h['score'])} |",
             f"| 只看前测距 | {f(r['front'])} | 学出来的要高 {MORE} | {yes(h['front'])} |",
             f"| 深度加规则 | {f(r['rule'])} | 学出来的要高 {MORE} | {yes(h['rule'])} |",
             f"| 打乱答案 {SHUFFLES} 次 | 95% 在 {f(r['luck_95'])} 以下，最高 {f(r['luck_most'])} | 真成绩高过 95% | {yes(h['shuffled'])} |",
             f"| 左右对调着看（只算不由规则定的左右转 {r['turns']} 次，坏 {r['turns_bad']} 次） | {f(r['turns_auc'])} → {f(r['turned_auc'])} | "
             + (f"对调后要变差（{r['sides']:.0%} 的抽样变差，要 95%）" if r["told"] else f"坏的至少 {LEAST_SIDES} 次才看得出") + f" | {yes(h['sides'])} |",
             f"| 只看张数、时间、录像编号 | {f(r['aside'])} | 低于 {LEAST_AUC}，且比学出来的低 {MORE} | {'作废' if r['void'] else '没问题'} |", "",
             f"- 考题 {r['choices']} 次选择，其中坏的 {r['bad']} 次，来自 {r['groups']} 段录像；每段录像只在教或考的一边。",
             f"- 比两个对照里高的那个多 {f(r['ahead'][0])} 到 {f(r['ahead'][1])}（95% 范围）。",
             "- 分方向：" + "、".join(f"{WAYS[w]} {f(v)}" for w, v in r["each"].items()),
             f"- 车多半挑看着空的一边走，没走的那边不知道会怎样。不由规则定的 {r['dice']} 次（坏 {r['dice_bad']} 次）单独算：{f(r['dice_auc'])}"
             + ("。" if r["dice_bad"] >= 15 else "，坏的太少，只供参考。"),
             "- 题少的时候，真有用也常常考不过；“没过”不等于永远学不会。",
             "- 全部来自同一个家。规则用的是没学过的测距，和现在车上装的学过的测距不完全一样。"]
    return "\n".join(text) + "\n"


def short(r):
    return dict(way=r["word"], auc=f"{r['learned']:.2f}", front=f"{r['front']:.2f}", rule=f"{r['rule']:.2f}", luck95=f"{r['luck_95']:.2f}",
                aside=f"{r['aside']:.2f}", sides=f"{r['sides']:.2f}", missed=",".join(k for k, v in r["held"].items() if not v) or "none")


def last_exam(out):
    try:
        return json.loads((Path(out) / "exams.jsonl").read_text().splitlines()[-1])
    except (OSError, ValueError, IndexError):
        return None


def lesson(model, captures, out):
    """One word and a few numbers for a log. The whole is in FOLDER."""
    out = Path(out)
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    skipped = {"unverified": 0}
    _, rows, broken = experience.index(captures, out, skipped=skipped)
    n = dict(way_count.count(rows, broken, True), **skipped)
    save(out / "count.json", n)
    save(out / "count.md", way_count.table(n))
    if not n["enough"]:
        return way_count.short(n)
    before = last_exam(out)
    if before and n["answers"] < GROWN * before["answers"]:     # the same exam again and again would be passed by luck one day
        return dict(way_count.short(n), way="examined_before", last=before["word"])
    rows, d = look(way_count.usable(rows), model, out)
    if not way_count.count(rows, broken, True)["enough"]:
        return dict(way_count.short(n), way="too_few_pictures", judged=len(rows))
    r = dict(exam(data(rows, d)), answers=n["answers"], at=time.strftime("%F %T"))
    with open(out / "exams.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(r) + "\n")
    r["number"] = len((out / "exams.jsonl").read_text().splitlines())
    save(out / "exam.json", r)
    save(out / "exam.md", table(r) + f"- 这是第 {r['number']} 次考。答案多出四分之一才再考，免得考多了碰巧过。\n")
    return short(r)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("model", type=Path, help="the folder with depth.onnx")
    p.add_argument("captures", nargs="+", type=Path)
    p.add_argument("--out", type=Path, required=True, help="a folder on this computer; not for Git")
    a = p.parse_args()
    os.umask(0o077)
    with contextlib.suppress(OSError):
        os.nice(10)
    said = lesson(a.model, a.captures, a.out)
    for name in ("exam.md",) if "auc" in said else ("count.md",):
        print((a.out / name).read_text())
    print("WAY " + json.dumps(said))


if __name__ == "__main__":
    main()
