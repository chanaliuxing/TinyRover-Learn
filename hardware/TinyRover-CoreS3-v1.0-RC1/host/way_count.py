"""Are there enough answers in the recordings to learn which way to go? Counts left, straight and right, well and badly.

    python way_count.py CAPTURES [CAPTURES...] --out FOLDER [--photos]

The owner's main line since 2026-12-28: only the choice of the way is learned (docs/Pick-Direction.md). Reads recordings
only, sends nothing. Without --photos no picture is opened, and it works on logs whose pictures are not on this computer.
The answers are those of two programs that were there before, and one rule of its own (`came_near`):
  roam_labels.py  says whether the way it chose went well for 2 s, or came too near, knocked or stood. This is what counts
  outcomes.py     says what happened to the car. Where the two cannot both be true, neither counts
Bad ones that follow within 5 s are one event and count once. FOLDER gets count.md (to read, without names of recordings),
count.json and one small file a recording, so that the next time only new recordings are read.
"""
import argparse
import contextlib
import hashlib
import json
import os
import sys
import time
import zlib
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))       # also under `python -I`

import outcomes                                     # noqa: E402
import training_list
from photo_kinds import exam_status
import roam_labels                                  # noqa: E402
from drive_labels import after, capture_ms          # noqa: E402
from event_log import has_log, log_size, open_log   # noqa: E402
from eye_learn import SINCE                         # noqa: E402

# Kept answers are of these very programs; another one makes them again.
VERSION = hashlib.sha256(training_list.VERSION.encode() + b"".join(Path(m).read_bytes() for m in (__file__, roam_labels.__file__, outcomes.__file__, sys.modules["drive_labels"].__file__))).hexdigest()[:16]
BROKEN = OSError, EOFError, zlib.error, OverflowError, ValueError, KeyError, TypeError, IndexError, AttributeError
LEAST, LEAST_BAD, LEAST_GROUPS = 300, 15, 5     # answers; events that went badly for each way; stretches of driving
AGAIN_MS = 5000                         # a bad end this soon after another one belongs to the same event
APART_S = 120                           # recordings closer than this (a link that broke) are one stretch of driving
NEAR_MM = 200                           # measured by the laser: that is too near, whoever stopped it
WINDOW_MS = 350                         # rows this close to a choice may show what it was made on
LATE_MS = 3000                          # what still belongs to a run after its end
WAYS = {"FL": "左", "F": "直", "FR": "右"}
WHY = {"near": "太近", "bumped": "碰到", "stood": "顶住不动"}
# What outcomes.py may say beside each answer. `edge?` was never checked against a real edge, so it proves nothing.
FITS = {"drove": {"drove", "unknown"}, "covered": {"drove", "unknown"}, "near": {"drove", "unknown", "knock", "blocked"},
        "bumped": {"knock", "tipped"}, "stood": {"blocked", "unknown"}}


def recordings(roots):
    """Every finished or cut-off recording since the pictures are the right way round, oldest first, each once."""
    found, roots = {}, [Path(r) for r in roots]
    if not any(r.is_dir() for r in roots):
        raise FileNotFoundError("none of these folders is here")
    for root in (r for r in roots if r.is_dir()):       # the old ones may not have been carried over yet
        for d in root.iterdir():
            if d.is_dir() and d.name[:10].isdigit() and d.name[:10] >= SINCE and has_log(d):
                found.setdefault(d.name, d)
    return [found[n] for n in sorted(found)]


def runs_of(folder):
    """roam_labels.read, without the hours after a run in which every row still repeats its last legs."""
    out = {}
    for key, rows in roam_labels.read(folder).items():
        last = next((i for i in range(len(rows) - 1, -1, -1) if rows[i].get("mode") == "ROAM"), None)
        if last is not None:
            out[key] = [e for i, e in enumerate(rows) if i <= last or after(e["ms"], rows[last]["ms"]) <= LATE_MS]
    return out


def wants(eye, now, way):
    """Would the car's rule (Roam.h, `side`) take this way, seeing this?"""
    at, left, middle, right = eye
    return bool(middle >= 0 and -WINDOW_MS <= after(now, at) < 700 and middle < 1500 and max(left, right) >= middle + 100
            and way == ("FL" if left >= right else "FR"))


def by_rule(n, every, rows):
    """Did its rule choose the way of this leg? Else it kept its way or threw dice.

    A turn often comes with the very look that causes it, and that one is first written in a row after it. So every row
    within WINDOW_MS is asked, and one yes is enough: a turn wrongly called free would prove a choice that nobody made.
    After a straight start the way was chosen when that start began."""
    leg, before = every[n], every.get(n - 1)
    when = before["start"] if before and before["phase"] == 1 and before["why"] == "moved" else leg["start"]
    way = roam_labels.WAYS[leg["steer"]]
    return any(e["roam"].get("eye") and wants(e["roam"]["eye"], when, way) for e in rows if abs(after(e["ms"], when)) <= WINDOW_MS)


def came_near(leg, rows, at):
    """Its camera stopped it within the 2 s, which is only an opinion. But did the laser then measure something too near?"""
    ms, before = after(leg["end"], at), [e["front"][0] for e in rows if -1000 <= after(e["ms"], at) <= 0 and e["front"][0] > 0]
    if before and before[-1] <= NEAR_MM:
        return False                                        # it was that near before it chose
    if leg["why"] != "seenAhead" or not (roam_labels.TURN_MS if leg["steer"] else 0) <= ms < roam_labels.HORIZON_MS:
        return False
    fronts = [e["front"][0] for e in rows if after(e["ms"], at) >= 0 and after(e["ms"], leg["end"]) <= roam_labels.COAST_MS and e["front"][0] > 0]
    return sum(f <= NEAR_MM for f in fronts) >= 2           # one odd reading decides nothing


def lots(rows):
    """{number of the leg: what the lot said}, from a car that was asked to choose by lot now and then (Roam.h, `draw`)."""
    out = {}
    for e in rows:
        r = e["roam"]
        for leg, code in zip(r["legs"], r.get("drawn") or ()):
            if code:
                free = [w for i, w in enumerate(roam_labels.WAYS) if code >> i & 1]
                out[leg[0]] = dict(free=free, rule=roam_labels.WAYS[code >> 3 & 3], drew=roam_labels.WAYS[code >> 5 & 3],
                                   pick=r["pick"], chance=round(1 / len(free), 3))
    return out


def start_of(folder):
    """(wall clock, the console's clock) in seconds when this recording began."""
    with open_log(folder) as lines:
        for line in lines:
            with contextlib.suppress(ValueError, KeyError, TypeError):
                return int(folder.name.split("-")[0]) / 1e9, json.loads(line)["logged_ns"] / 1e9
    return int(folder.name.split("-")[0]) / 1e9, 0.


def action_quality(quality, rows, move):
    """Only the action supplies evidence of movement. Do not require the car to move before choosing."""
    at = {e["seq"]: after(capture_ms(e), move["start"]) for e in rows if e["type"] == "frame" and e.get("capture_us")}
    seqs = [s for s, ms in at.items() if 0 <= ms <= after(move["end"], move["start"])]
    report = quality.review(seqs, at)
    if move["usb"]:
        report["verdict"] = "usb"
    elif move["outcome"] in ("knock", "blocked", "tipped") or move["car_said"] in ("stood", "bumped"):
        report["exception"] = move["car_said"]
    return report


def allowed(report):
    return report["verdict"] == "moving" or "exception" in report


def aligned(folder, rows, at, side="front", manual=False, require_mm=False, *, quality=None, evidence=None):
    """Independent inputs strictly before the action, on the wrapping device clock.
    Require the sending row to predate it too. This is logged evidence, not proof
    of when inference finished or that this was the exact photo used on board.
    """
    if quality is None:
        quality = training_list.Pictures(folder, rows)
    if evidence is None:
        evidence = {}
    frames, ranges = [], []
    for e in rows:
        if (e.get("type") != "frame" or e.get("fresh") != "fresh" or e.get("gap") != 0
                or e.get("vbus") != 0 or not e.get("imu_ok") or e.get("hit") or e.get("tilt")
                or e.get("mode") not in (("WEB_BENCH", "LOCK") if manual else ("ROAM",))
                or not 0 < after(at, e["ms"]) <= 250):
            continue
        if (e.get("jpeg_mode") == "RGB" and type(e.get("seq")) is int and e["seq"] > 0 and e.get("capture_us")
                and 0 <= after(e["ms"], capture_ms(e)) and 0 < after(at, capture_ms(e)) <= 250):
            frames.append(e)
        if e.get(side):
            mm, stamp = e[side]
            status = e.get(side + "_status")
            if (type(stamp) is int and 0 <= stamp <= 0xffffffff and type(mm) is int and type(status) is int
                    and 0 <= after(e["ms"], stamp) and 0 < after(at, stamp) < 220
                    and (((40 <= mm <= 4000 and status == 0) if side == "front" else (30 <= mm <= 2000 and status == 11))
                         or (not require_mm and side == "front" and mm <= 0 and status in (2, 7)))):
                ranges.append(e)
    evidence["rejected"] = {str(e["seq"]): quality.bad[e["seq"]] for e in frames if e["seq"] in quality.bad}
    evidence["omitted_before"] = [e["seq"] for e in frames if e["seq"] in quality.omitted]
    if not ranges:
        evidence["alignment"] = "no_range"
        return None
    laser = min(ranges, key=lambda e: after(at, e[side][1]))
    for photo in sorted(frames, key=lambda e: after(at, capture_ms(e))):
        if not quality.usable(photo["seq"]):
            continue
        evidence["sharpness"] = quality.sharp[photo["seq"]]
        mm, stamp = laser[side]
        return dict(seq=photo["seq"], photo=photo["sha256"], decision_ms=at, age_ms=after(at, capture_ms(photo)),
                    sensor=side, laser_ms=stamp, laser_seq=laser["seq"], status=laser[side + "_status"], **{side: mm})
    evidence["alignment"] = "no_photo"
    return None


def applied(leg, rows):
    """A chosen direction may never have powered the motors. Exclude the
    preceding straight launch and any pulse starting at the next leg."""
    active = {e.get("active") for e in rows
              if e.get("type") in ("state", "frame") and e.get("mode") == "ROAM"
              and 0 <= after(e["ms"], leg["start"]) < after(leg["end"], leg["start"])}
    return active - {"STOP"} == {roam_labels.WAYS[leg["steer"]]}


def legs(folder, photos=False, *, runs=None, measured=None, quality=None):
    """One row for every forward leg that ended: which way, how it went, and what was known when it chose."""
    folder, out = Path(folder), []
    if exam_status(folder):
        return out
    if runs is None:
        runs = runs_of(folder)
    if not runs:
        return out
    wall, clock = start_of(folder)
    if photos and quality is None:
        quality = training_list.Pictures(folder, (e for rows in runs.values() for e in rows))
    if measured is None:
        measured = outcomes.sort(folder, runs=runs, usable=quality.usable if photos else lambda s: False)
    said = {(r["epoch"], r["run"], r["leg"]): r for r in measured}
    for key, rows in runs.items():
        every, lot = roam_labels.merge(rows), lots(rows)
        frames = [e for e in rows if e.get("type") == "frame" and e.get("jpeg_mode") == "RGB" and e.get("mode") == "ROAM"
                  and e.get("capture_us") and (not photos or quality.usable(e["seq"]))]
        for n in sorted(every):
            leg = every[n]
            if leg["phase"] != 1 or not leg["end"]:
                continue
            good, why, at, picture = roam_labels.answer(n, every, rows, frames)
            if good is None and why == "seenAhead" and came_near(leg, rows, at):
                good, why = 0, "near"
            if good is not None and not applied(leg, rows):
                good, why = None, "not_applied"
            outcome = said[(*key, n)]["outcome"]
            row = dict(way=roam_labels.WAYS[leg["steer"]], good=good, why=why, outcome=outcome, leg=n, run=key[1], epoch=key[0],
                       end=leg["end"], ms=max(0, after(leg["end"], leg["start"])),
                       wall=round(wall + rows[0]["logged_ns"] / 1e9 - clock + after(leg["start"], rows[0]["ms"]) / 1e3, 1),
                       fits=good is None or outcome in FITS[why])
            if n in lot:                    # a straight start before a drawn turn is told, but is not the way drawn
                row.update(lot=lot[n], drawn=lot[n]["drew"] == row["way"])
            if photos and why == "no_picture":
                nearby = [e["seq"] for e in rows if e["type"] == "frame" and e.get("capture_us")
                          and 0 <= after(at, capture_ms(e)) <= roam_labels.OLD_MS]
                row["quality"] = dict(verdict=why, rejected={str(s): quality.bad[s] for s in nearby if s in quality.bad},
                                      omitted_before=[s for s in nearby if s in quality.omitted])
            if photos and good is not None:
                # Roam.rest picks a turn BEFORE the straight launch. nowRolling
                # only starts applying that earlier choice. Never train on the launch.
                previous = every.get(n - 1)
                at = previous["start"] if previous and previous["phase"] == 1 and previous["why"] == "moved" else leg["start"]
                report = row["quality"] = action_quality(quality, rows, said[(*key, n)])
                inputs = aligned(folder, rows, at, quality=quality, evidence=report)
                if not allowed(report):
                    row.update(good=None, why=report["verdict"])
                elif inputs is None:
                    row.update(good=None, why="unaligned")
                else:
                    row.update(inputs, since_ms=after(at, key[1]), rule=not row.get("drawn") and by_rule(n, every, rows),
                               pictures=sum(e.get("type") == "frame" and 0 < after(at, e["ms"]) <= 1000 for e in rows))
            elif not photos and picture is not None:
                before = [e for e in rows if 0 <= after(at, e["ms"]) <= 1000]
                row.update(seq=picture["seq"], front=picture["front"][0], status=picture.get("front_status", 0),
                           age_ms=after(at, capture_ms(picture)), since_ms=after(at, key[1]), rule=not row.get("drawn") and by_rule(n, every, rows),
                           pictures=sum(e.get("type") == "frame" for e in before))
            out.append(row)
    return out


def once(rows):
    """Mark bad ends that follow another one within seconds, also after a link that broke in between."""
    last = None
    for r in sorted((r for r in rows if r["good"] == 0 and r["fits"]), key=lambda r: r["wall"]):
        end = r["wall"] * 1000 + r["ms"]
        r["again"], last = last is not None and end - last <= AGAIN_MS, end


def collect(roots, out, photos=False):
    """([row] of all recordings, each with its recording and its stretch of driving `g`; how many could not be read).
    What was read before comes from `out`."""
    kept = Path(out) / ("legs-photos" if photos else "legs")
    kept.mkdir(parents=True, exist_ok=True)
    rows, g, end, broken = [], -1, None, 0
    for d in recordings(roots):
        # Pictures may come later than the log, or go.
        file = kept / (d.name + ".json")
        try:
            if exam_status(d):
                continue
            size = [VERSION, log_size(d)]
            if photos:
                # Replacements can have the same length; never reuse their old alignment.
                from experience import signature
                size.append(signature(d))
        except BROKEN:
            broken += 1
            continue
        try:
            some = json.loads(file.read_text())
            some = some["rows"] if some["of"] == size and some["checksum"] == training_list.checksum(some["rows"]) else None
        except (OSError, ValueError, KeyError, TypeError):
            some = None
        if some is None:
            try:
                some = legs(d, photos)
            except BROKEN:                          # one damaged file must not end every night
                broken += 1
                continue
            save(file, dict(of=size, rows=some, checksum=training_list.checksum(some)))
        if not some:
            continue
        if end is None or some[0]["wall"] - end >= APART_S:
            g += 1
        end = max(r["wall"] + r["ms"] / 1000 for r in some)
        rows += [dict(r, capture=d.name, folder=str(d), g=g) for r in some]
    once(rows)
    return rows, broken


def save(path, value):
    temp = Path(path).with_name(f"{Path(path).name}.{os.getpid()}")
    temp.write_text(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, path)


def usable(rows):
    """What counts: an answer that both programs can agree on, and each bad event once."""
    return [r for r in rows if r["good"] is not None and r["fits"] and not r.get("again")]


def count(rows, broken=0, photos=False):
    """All numbers of the table, and whether they are enough."""
    use = usable(rows)
    each = lambda some: {w: sum(r["way"] == w for r in some) for w in WAYS}
    bad = [r for r in use if not r["good"]]
    n = dict(photos=photos, broken=broken, recordings=len({r["capture"] for r in rows}), groups=len({r["g"] for r in use}),
             bad_groups=len({r["g"] for r in bad}), days=len({time.strftime("%F", time.localtime(r["wall"])) for r in rows}),
             legs=len(rows), minutes=round(sum(r["ms"] for r in rows) / 60000, 1), answers=len(use),
             good=each([r for r in use if r["good"]]), bad=each(bad),
             why={k: each([r for r in bad if r["why"] == k]) for k in WHY},
             again=each([r for r in rows if r.get("again")]), differ=each([r for r in rows if not r["fits"]]),
             unknown=each([r for r in rows if r["good"] is None]), dice=each([r for r in use if not r["rule"]]),
             dice_bad=each([r for r in bad if not r["rule"]]),
             drawn={k: each([r for r in some if r.get("drawn")]) for k, some in
                    (("good", [r for r in use if r["good"]]), ("bad", bad), ("all", rows))},
             unknown_why=dict(Counter(r["why"] for r in rows if r["good"] is None).most_common()),
             differ_why=dict(Counter(f"{r['why']}/{r['outcome']}" for r in rows if not r["fits"]).most_common()),
             other=dict(Counter(r["outcome"] for r in rows if r["good"] is None and r["outcome"] != "unknown").most_common()))
    n["short"] = dict(answers=max(0, LEAST - len(use)), **{w: max(0, LEAST_BAD - n["bad"][w]) for w in WAYS},
                      groups=max(0, LEAST_GROUPS - n["bad_groups"]))
    n["enough"] = not any(n["short"].values())
    return n


def advice(n):
    """What is missing, and how long the car would have to drive for it at the old pace."""
    if n["enough"]:
        return "够了，可以离线试教。"
    s, parts, minutes = n["short"], [], []
    if s["answers"]:
        parts.append(f"有答案的还差 {s['answers']} 段")
        minutes.append(s["answers"] / n["answers"] * n["minutes"] if n["answers"] else None)
    for w, name in WAYS.items():
        if s[w]:
            parts.append(f"往{name}的坏结果还差 {s[w]} 条" if w != "F" else f"直走的坏结果还差 {s[w]} 条")
            minutes.append(s[w] / n["bad"][w] * n["minutes"] if n["bad"][w] else None)
    if s["groups"]:
        parts.append(f"坏结果还要多来自 {s['groups']} 段不挨着的录像")
    pace = ("旧录像里有的一项是零，推不出要跑多久。" if None in minutes else
            f"按旧录像的速度，车还要自己往前跑约 {max(minutes):.0f} 分钟（不算停下和倒车）。" if minutes else "")
    dice = "" if n["dice_bad"]["FL"] + n["dice_bad"]["FR"] >= 15 else (
        "光换地方多半还不够：行车规则几乎总挑看着空的一边，前面有东西就先转，很少留下直走和随便选的坏结果。"
        "要打开网页上的“偶尔随机选方向”再让它跑；没有这一项的是旧固件，换新的要车主同意才刷。")
    return ("不够，不试教。" + "；".join(parts) + "。" + pace +
            "最省事的采法：换一个没跑过的房间，家具多一点，让它自己跑，不用人教；每换一处或过几分钟重新开始一次。" + dice)


def table(n):
    line = lambda name, d: f"| {name} | {d['FL']} | {d['F']} | {d['FR']} | {sum(d.values())} |"
    text = ["# 旧录像盘点：左、直、右各有多少好坏", "", advice(n), "", "| | 左 | 直 | 右 | 合计 |", "|---|---|---|---|---|",
            line("好", n["good"]), line("**坏（5 秒内连着的算一次）**", n["bad"])]
    text += [line("其中" + name, n["why"][k]) for k, name in WHY.items()]
    text += [line("连着坏、没再算的", n["again"]), line("两个程序对不上、不算的", n["differ"]), line("不知道", n["unknown"]),
             line("好坏里，不由规则定的（掷骰子或沿用）", n["dice"]), line("坏里，不由规则定的（掷骰子或沿用）", n["dice_bad"]),
             *([line("打开“偶尔随机”后抽签定的", n["drawn"]["all"]), line("其中好", n["drawn"]["good"]), line("其中坏", n["drawn"]["bad"])]
               if any(n["drawn"]["all"].values()) else []), "",
             f"- 录像 {n['recordings']} 段，跨 {n['days']} 天；隔不到 2 分钟的并在一起，有答案的是 {n['groups']} 段，坏结果来自 {n['bad_groups']} 段。"
             + (f"另有 {n['broken']} 段读不了，跳过了。" if n["broken"] else ""),
             f"- 要证明会选左右，还得有不由规则定的左右转：坏的现在 {n['dice_bad']['FL'] + n['dice_bad']['FR']} 条，考试要 15 条。",
             "- 分组按行驶时间。场地即使有记录，也没有按地点隔离，不是陌生场地考试。",
             f"- 往前走 {n['legs']} 次，共 {n['minutes']} 分钟。有答案的 {n['answers']} 段。",
             f"- 过线：有答案的至少 {LEAST} 段，每个方向至少 {LEAST_BAD} 条坏的，坏的至少来自 {LEAST_GROUPS} 段录像。",
             "- 不知道的原因：" + ("、".join(f"{k} {v}" for k, v in list(n["unknown_why"].items())[:8]) or "没有"),
             "- 对不上的（方向答案/车的结果）：" + ("、".join(f"{k} {v}" for k, v in n["differ_why"].items()) or "没有"),
             "- 方向答案说不知道、但车的结果有数的（没算进去）：" + ("、".join(f"{k} {v}" for k, v in n["other"].items()) or "没有"),
             "- " + ("看了照片。" if n["photos"] else "只看日志，没有打开照片，所以“对不上”会数得偏少。")]
    return "\n".join(text) + "\n"


def short(n):
    """The same for one line of a log: a few words, each under 40 letters."""
    return dict(way="enough" if n["enough"] else "short", answers=n["answers"], stretches=n["groups"], days=n["days"],
                **{k: f"{n['good'][w]}good/{n['bad'][w]}bad" for w, k in (("FL", "left"), ("F", "straight"), ("FR", "right"))})


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("captures", nargs="+", type=Path)
    p.add_argument("--out", type=Path, required=True, help="a folder on this computer; not for Git")
    p.add_argument("--photos", action="store_true", help="open the pictures too: finds more answers that contradict each other")
    a = p.parse_args()
    os.umask(0o077)
    with contextlib.suppress(OSError):
        os.nice(10)
    n = count(*collect(a.captures, a.out, a.photos), a.photos)
    save(a.out / "count.json", n)
    save(a.out / "count.md", table(n))
    print(table(n))


if __name__ == "__main__":
    main()
