"""The teacher's side of the loop. Works on saved rounds only, never talks to the rover.

    learn.py sheet ROUND OUT.png        pictures of one round, with what it did
    learn.py learn ROUNDS OUT.json      learn from every round that has lessons.json
    learn.py score ROUNDS               how each round really went, rules against learned

The teacher looks at the sheet and writes ROUND/lessons.json: {"3": "FR", "4": "ok"}.
"ok" agrees with what the rover did, a button says what it should have pressed. Steps
without an entry are not used.

What is learned only ranks presses that have room (`depth_view.choose`). It becomes a
candidate when it agrees with the teacher more often than the rules do, on rounds it never
saw. That is not enough to use it: in simulation a student copied a poor teacher well and
then covered a third less ground (2026-12-26). It must also score no worse on the floor.
"""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np

from drive_steps import MOVES
from depth_view import BUTTONS, choose, features, possible

FEWEST, ROUNDS = 40, 3      # lessons and rounds before learning means anything
SWAP = [BUTTONS.index(a) for a in ("F", "FR", "FL", "BR", "BL")]


def number(x):
    return np.inf if x is None else x


class Step:
    def __init__(self, row, lesson):
        self.ahead = np.array([np.nan if x is None else x for x in row["ahead"]], float)
        self.rough, self.front, self.rear = row["rough"], number(row["front"]), number(row["rear"])
        self.backs = row.get("backs", 0)
        self.last, self.right = row["last"], row["action"] if lesson == "ok" else lesson
        self.x = features(self.ahead, self.front, self.rear, self.last)

    def choice(self, lessons=None):
        return choose(self.ahead, self.rough, self.front, self.rear, self.last, lessons, self.backs)[0]

    def can(self):
        return self.right in possible(self.ahead, self.rough, self.front, self.rear, self.backs)


def read(folder):
    """{round: its taught steps}. A lesson that had no room is a wrong distance, not a choice."""
    out, skipped = {}, 0
    for f in sorted(Path(folder).glob("*/lessons.json")):
        rows = {r["step"]: r for r in map(json.loads, (f.parent / "steps.jsonl").read_text().splitlines())}
        steps = []
        for k, lesson in json.loads(f.read_text()).items():
            if lesson != "ok" and lesson not in BUTTONS:
                raise ValueError(f"{f}: {lesson}?")
            s = Step(rows[int(k)], lesson)
            steps += [s] * s.can()
            skipped += not s.can()
        if steps:
            out[f.parent.name] = steps
    return out, skipped


def fit(steps):
    """Softmax with a mirrored copy of every step: left and right are learned as one."""
    x = np.array([s.x for s in steps])
    y = np.array([BUTTONS.index(s.right) for s in steps])
    m = np.c_[x[:, :20][:, ::-1], x[:, 20:22], x[:, 22:][:, SWAP]]
    x, y = np.r_[x, m], np.r_[y, np.array(SWAP)[y]]
    x = np.c_[x, np.ones(len(x))]
    want, w = np.eye(len(BUTTONS))[y], np.zeros((x.shape[1], len(BUTTONS)))
    for _ in range(1500):
        z = x @ w
        p = np.exp(z - z.max(1, keepdims=True))
        w -= .5 * (x.T @ (p / p.sum(1, keepdims=True) - want) / len(x) + 1e-3 * w)
    return w


def scorer(w):
    return lambda x: dict(zip(BUTTONS, np.r_[x, 1.] @ w))


def compare(rounds):
    """Leave one round out: (lessons, rules right, learned right)."""
    n = rules = learned = 0
    for name, steps in rounds.items():
        s = scorer(fit([x for k, v in rounds.items() if k != name for x in v]))
        n += len(steps)
        rules += sum(x.choice() == x.right for x in steps)
        learned += sum(x.choice(s) == x.right for x in steps)
    return n, rules, learned


def learn(folder, out):
    rounds, skipped = read(folder)
    n = sum(map(len, rounds.values()))
    report = dict(rounds=len(rounds), lessons=n, no_room=skipped, candidate=False)
    if n >= FEWEST and len(rounds) >= ROUNDS:
        _, rules, learned = compare(rounds)
        # A lead of a few lessons is luck.
        report.update(rules_right=rules, learned_right=learned, candidate=learned >= rules + max(3, .05 * n))
        if report["candidate"]:
            body = dict(buttons=BUTTONS, w=fit([x for v in rounds.values() for x in v]).round(6).tolist(), report=report)
            text = json.dumps(body, sort_keys=True)
            Path(out).write_text(json.dumps(dict(body, sha256=hashlib.sha256(text.encode()).hexdigest())))
    return report


def load(path):
    d = json.loads(Path(path).read_text())
    said = d.pop("sha256")
    w = np.array(d["w"], float)
    if (hashlib.sha256(json.dumps(d, sort_keys=True).encode()).hexdigest() != said or tuple(d["buttons"]) != BUTTONS
            or w.shape != (28, 5) or not np.isfinite(w).all()):
        raise ValueError("damaged lessons file")
    return scorer(w)


def score(folder, _=None):
    """Per round: steps, different views reached, and how it ended."""
    from collect_views import SAME_VIEW, small
    for f in sorted(Path(folder).glob("*/steps.jsonl")):
        rows, seen = [json.loads(x) for x in f.read_text().splitlines()], []
        for r in rows:
            v = small(f.parent / r["picture"])
            if all(np.abs(v - o).mean() >= SAME_VIEW for o in seen):
                seen.append(v)
        end = f.parent / "result.json"
        end = json.loads(end.read_text()) if end.exists() else {}
        print(json.dumps(dict(round=f.parent.name, learned=any(r["learned"] for r in rows), steps=len(rows),
                              views=len(seen), let_go=sum((r.get("cut") or MOVES) != MOVES for r in rows), end=end.get("why", "finished") if end else "crashed")))


def sheet(folder, out):
    from PIL import Image, ImageDraw
    rows = [json.loads(x) for x in (Path(folder) / "steps.jsonl").read_text().splitlines()]
    if not rows:
        raise SystemExit("this round has no steps")
    page = Image.new("RGB", (4 * 324, -(-len(rows) // 4) * 264))
    for i, r in enumerate(rows):
        im = Image.open(Path(folder) / r["picture"]).convert("RGB")
        top = np.quantile(np.asarray(im)[:180], .98)
        im = im.point(lambda v: min(255, int(v * 235 / max(60, top))))
        d = ImageDraw.Draw(im)
        for c, m in enumerate(r["ahead"]):          # what it believed, a bar per direction, 3 m is full
            d.rectangle((c * 16 + 2, 239 - 40 * (m or 0) / 3, c * 16 + 13, 239), fill=(0, 220, 0) if (m or 0) > 1 else (255, 60, 0))
        tile = Image.new("RGB", (320, 260))
        tile.paste(im, (0, 20))
        ImageDraw.Draw(tile).text((3, 4), f"{r['step']} {r['action']} {r['ms']} {r['why']} yaw {r.get('yaw_deg')} "
                                  f"f {r['front']} > {r.get('front_after')} r {r['rear']}", fill=(255, 255, 0))
        page.paste(tile, (i % 4 * 324, i // 4 * 264))
    page.save(out)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("mode", choices=("sheet", "learn", "score"))
    p.add_argument("source", type=Path)
    p.add_argument("out", type=Path, nargs="?")
    a = p.parse_args()
    if a.mode != "score" and not a.out:
        p.error("OUT is missing")
    done = dict(sheet=sheet, learn=learn, score=score)[a.mode](a.source, a.out)
    if done:
        print(json.dumps(done))
