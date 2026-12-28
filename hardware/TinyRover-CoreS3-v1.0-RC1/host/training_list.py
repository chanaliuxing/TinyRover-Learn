"""Which stretches of the recordings are worth training on, and why. Simple rules, no model. Deletes nothing.

    python training_list.py CAPTURES [--out FILE] [--page FILE]         (a Python with numpy and Pillow)

One line a stretch in --out (default CAPTURES/training-list.jsonl): capture, first, last, kind, reason, pictures, and `bad`, the
pictures inside it to leave out. Knocks and near misses come first, then what is kept to compare them with, then other driving.
Left out, and counted by reason:
  exam      recordings a person holds back for tests
  usb       on the USB cable the wheels may hang in the air
  stood     nothing in the picture changed: it did not get anywhere, or a hand touched a standing car
  bad       fewer than 5 usable pictures, or most of them dark, blurred or missing
--page writes 20 random stretches as one local web page, to count by eye how many are useful. Pictures stay on this computer.
What `blurred` means was only set with made-up blur so far, not with pictures of this car.
"""
import argparse
import html
import json
import os
import random
from collections import Counter
from pathlib import Path

import numpy as np

from event_log import has_log
from outcomes import CHANGED, change, small
from photo_kinds import is_exam, kinds, rows

LEAST, PIECE_MS, APART_MS = 5, 6000, 400
DARK, FLAT = 45, 3                      # the dead pictures of 2026-12-27 had 38 at most; a dim room with detail had a mean of 40
BLURRED, AROUND = .35, 20               # this part of the sharpness of the pictures around it
ORDER = ("event", "near", "compare", "drive")
SAYS = dict(knock="碰撞", impact="碰撞", lean="倾斜", tilt="倾斜", front_close="前面太近而急停", rear_close="后面太近而急停",
            hold_timeout="松手信号超时", link_timeout="断线")


def look(path):
    """(dark, sharpness), or None for a picture that is not there or broken."""
    from PIL import Image
    try:
        g = np.asarray(Image.open(path).convert("L"), np.float32)
    except (OSError, ValueError):
        return None
    edge = g[1:-1, 2:] + g[1:-1, :-2] + g[2:, 1:-1] + g[:-2, 1:-1] - 4 * g[1:-1, 1:-1]
    return bool(np.percentile(g, 99.5) < DARK or g.std() < FLAT), float(edge.var() / (g.var() + 25))


def bad_ones(folder, seqs):
    """{seq: reason} of the pictures that should not be used."""
    seen, bad = {s: look(folder / f"{s}.jpg") for s in seqs}, {}
    good = [s for s in seqs if seen[s] and not seen[s][0]]
    for s in seqs:
        if s not in good:
            bad[s] = "dark" if seen[s] else "missing"
    sharp = np.array([seen[s][1] for s in good])
    for i, s in enumerate(good):
        if sharp[i] < BLURRED * np.median(sharp[max(0, i - AROUND):i + AROUND + 1]):
            bad[s] = "blurred"
    return bad


def moved(folder, seqs, at):
    """Did the picture change, against the first one? Slow driving does not show between neighbours."""
    views, last = [], None
    for s in seqs:
        if last is None or at[s] - last >= APART_MS:
            last, view = at[s], small(folder / f"{s}.jpg")
            if view is not None:
                views.append(view)
    return any(change(views[0], v) >= CHANGED for v in views[1:])


def reason(part):
    if part["kind"] == "event":
        return SAYS.get(part["why"], part["why"]) + "前 3 秒到后 1 秒"
    if part["kind"] == "near":
        return f"差点碰上：{'前方' if part['why'] == 'front' else '后方'}最近 {part['mm'] / 10:.0f} 厘米，没有碰到"
    return "普通行驶，和出事的片段对照" if part["kind"] == "compare" else "普通行驶，画面在变"


def clips(folder):
    """([clip], Counter of pictures left out by reason) of one recording."""
    if is_exam(folder):
        return [], Counter(exam=1)
    at, usb, parts = {}, set(), kinds(folder)
    for e in rows(folder):
        if e.get("type") == "frame":
            at[e["seq"]] = e["logged_ns"] // 1_000_000
            if e.get("vbus") == 1:
                usb.add(e["seq"])
    wanted, left = [], Counter()
    for part in parts:
        if part["kind"] not in ORDER:
            continue
        piece = []
        for s in (s for s in range(part["first"], part["last"] + 1) if s in at):
            if piece and at[s] - at[piece[0]] >= PIECE_MS:
                wanted.append((part, piece))
                piece = []
            piece.append(s)
        if piece:
            wanted.append((part, piece))
    kept = [(p, seqs) for p, seqs in wanted if not usb & set(seqs)]
    left["usb"] += sum(len(seqs) for _, seqs in wanted) - sum(len(seqs) for _, seqs in kept)
    bad, out = bad_ones(folder, sorted(s for _, seqs in kept for s in seqs)), []
    for part, seqs in kept:
        good = [s for s in seqs if s not in bad]
        if len(good) < LEAST or len(good) * 2 < len(seqs):
            left["bad"] += len(seqs)
        elif not moved(folder, good, at):
            left["stood"] += len(seqs)
        else:
            out.append(dict(capture=folder.name, first=seqs[0], last=seqs[-1], kind=part["kind"], reason=reason(part),
                            pictures=len(good), bad={str(s): bad[s] for s in seqs if s in bad}))
    return out, left


def write_clips(folder):
    """Save training.json in the recording, so that it is looked at only once."""
    some, left = clips(folder)
    temp = folder / f"training.{os.getpid()}"
    temp.write_text(json.dumps(dict(version=1, clips=some, left=left), ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temp, folder / "training.json")
    return some, left


def read_clips(folder):
    if not is_exam(folder):             # it may have been chosen after the list was made
        try:
            one = json.loads((folder / "training.json").read_text(encoding="utf-8"))
            if one["version"] == 1:
                return one["clips"], Counter(one["left"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return None


PAGE = """<!doctype html><meta charset=utf-8><title>抽看训练片段</title><style>body{font:15px system-ui;margin:20px;max-width:1100px}
section{margin:0 0 18px;border-top:1px solid #bbb;padding-top:8px}img{width:16%;margin-right:3px}button{margin:4px 6px 4px 0;padding:5px 14px}
.y{background:#bfe8c8}.n{background:#f3c2bd}#sum{position:sticky;top:0;background:#fff;padding:6px 0;font-weight:600}</style>
<div id=sum></div>BODY<script>const all=[...document.querySelectorAll('section')];function sum(){const y=all.filter(s=>s.dataset.v=='y').length,
n=all.filter(s=>s.dataset.v=='n').length;document.getElementById('sum').textContent=`有用 ${y}，没用 ${n}，还没看 ${all.length-y-n}`}
document.onclick=e=>{const v=e.target.dataset.v;if(!v||e.target.tagName!='BUTTON')return;const s=e.target.closest('section');s.dataset.v=v;
for(const b of s.querySelectorAll('button'))b.className=b.dataset.v==v?v:'';sum()};sum()</script>"""


def page(captures, some, path, seed=None):
    from policy import camera_rotation
    body = []
    for c in random.Random(seed).sample(some, min(20, len(some))):
        d = captures / c["capture"]
        good = [s for s in range(c["first"], c["last"] + 1) if str(s) not in c["bad"] and (d / f"{s}.jpg").is_file()]
        pick = [good[i * (len(good) - 1) // 5] for i in range(6)] if good else []
        try:
            turn = camera_rotation(json.loads((d / "run.json").read_text())["device"])
        except (OSError, ValueError, KeyError, TypeError):
            turn = 0
        body.append(f"<section><p>{html.escape(c['reason'])} · {html.escape(c['capture'])} · {c['first']}–{c['last']}</p>" + "".join(
            f'<img style="transform:rotate({turn}deg)" src="{html.escape((d / f"{s}.jpg").resolve().as_uri())}">' for s in pick)
            + "<br><button data-v=y>有用</button><button data-v=n>没用</button></section>")
    path.write_text(PAGE.replace("BODY", "".join(body)), encoding="utf-8")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("captures", type=Path)
    p.add_argument("--out", type=Path)
    p.add_argument("--page", type=Path)
    a = p.parse_args()
    os.umask(0o077)
    some, left = [], Counter()
    for d in sorted(d for d in a.captures.iterdir() if has_log(d))[:-1]:        # the last one may still be written
        one = read_clips(d) or clips(d)
        some += one[0]
        left += one[1]
    some.sort(key=lambda c: ORDER.index(c["kind"]))
    out = a.out or a.captures / "training-list.jsonl"
    temp = out.with_name(out.name + ".new")
    temp.write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in some), encoding="utf-8")
    os.replace(temp, out)
    if a.page:
        page(a.captures, some, a.page)
    for k in ORDER:
        mine = [c for c in some if c["kind"] == k]
        print(f"{k:8} {len(mine):6} 段 {sum(c['pictures'] for c in mine):7} 张")
    print("没选：", dict(left))


if __name__ == "__main__":
    main()
