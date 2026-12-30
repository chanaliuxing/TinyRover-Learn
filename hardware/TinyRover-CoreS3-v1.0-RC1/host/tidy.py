"""Keep the recordings small. Without an option it only shows how much there is.

    python tidy.py CAPTURES                              sizes: pictures of each kind, logs
    python tidy.py CAPTURES --compress                   compress the logs of all finished recordings; nothing is lost
    python tidy.py CAPTURES --exam FILE --list LIST      write down which old pictures may go, and show the sums. Deletes nothing
    python tidy.py CAPTURES --delete LIST                delete exactly the pictures in LIST. Only after the owner has seen the sums and agreed
    python tidy.py CAPTURES --finish                     what the console starts by itself after a recording: kinds.json,
                                                         training.json and compressing, for its own recordings only (file TIDY)

What may go, as the owner agreed on 2026-12-26: `stand` beyond the newest 500 MB; `drive` older than 30 days or beyond the
newest 1 GB. `event`, `near`, `compare`, recordings with labels.json and `exam` never go here; above 5 GB together it says so.
Logs, pictures without a kind and the recording that is still written are never touched. --exam names the recordings a
person holds back (an empty file when there are none), so that nobody forgets them.
"""
import argparse
import json
import os
import re
import sys
import time
from collections import Counter
from pathlib import Path

from event_log import NAME, PACKED, compress, has_log
from photo_kinds import exam_names, exam_status, is_exam, kinds, rows, write_kinds

MB, DAY = 10**6, 86400
STAND, DRIVE, DRIVE_DAYS, KEPT = 500 * MB, 1000 * MB, 30, 5000 * MB
QUIET_S = 600                                           # a log that changed later than this may still be written
MARK = "TIDY"
RECORDING = re.compile(r"[0-9]{19}-[0-9A-Fa-f]{16}-[0-9]+")


def log_file(folder):
    return next((folder / n for n in (NAME, PACKED) if (folder / n).exists()), None)


def finished(captures):
    """All recordings but the newest and those whose log changed a moment ago."""
    some = sorted(d for d in captures.iterdir() if RECORDING.fullmatch(d.name) and not d.is_symlink() and has_log(d))[:-1]
    return [d for d in some if time.time() - log_file(d).stat().st_mtime > QUIET_S]


def sizes(folder):
    return {int(f.name[:-4]): f.stat().st_size for f in os.scandir(folder) if re.fullmatch(r"[1-9][0-9]*\.jpg", f.name) and f.is_file(follow_symlinks=False)}


def sorted_out(folder, exam=False):
    """{kind: {seq: bytes}} of the pictures that are there. `unknown` has no row in the log."""
    there, out = sizes(folder), {}
    known = {e["seq"] for e in rows(folder) if e.get("type") == "frame"}
    for part in kinds(folder):
        kind = "exam" if exam else "labelled" if (folder / "labels.json").exists() or (folder / "TEACHING").exists() else part["kind"]
        for s in range(part["first"], part["last"] + 1):
            if s in there and s in known:
                out.setdefault(kind, {})[s] = there.pop(s)
    if there:
        out["unknown"] = there
    return out


def plan(captures, exam, now=None):
    """([{capture, kind, seqs, bytes}] that may go, Counter of bytes by kind, Counter of pictures by kind)."""
    now, total, count = now or time.time(), Counter(), Counter()
    left, out = dict(stand=STAND, drive=DRIVE), []
    for d in reversed(finished(captures)):              # the newest are kept
        old = now - int(d.name[:19]) / 1e9 > DRIVE_DAYS * DAY
        for kind, some in sorted_out(d, d.name in exam or is_exam(d)).items():
            total[kind] += sum(some.values())
            count[kind] += len(some)
            if kind not in left:
                continue
            go = []
            for s in sorted(some, reverse=True):
                left[kind] -= some[s]
                if left[kind] < 0 or kind == "drive" and old:
                    go.append(s)
            if go:
                out.append(dict(capture=d.name, kind=kind, seqs=sorted(go), bytes=sum(some[s] for s in go)))
    return out, total, count


def delete(captures, listed):
    """Only what is listed, and nothing of a recording that was chosen as exam or labelled since."""
    may, count, size = {d.name: d for d in finished(captures)}, 0, 0
    for one in listed:
        d = may.get(one["capture"])
        if d is None or one["kind"] not in ("stand", "drive") or is_exam(d) or (d / "labels.json").exists() or (d / "TEACHING").exists():
            print("留着：", one["capture"])
            continue
        for s in one["seqs"]:
            f = d / f"{int(s)}.jpg"
            try:
                n = f.stat().st_size
                f.unlink()
            except FileNotFoundError:
                continue
            count, size = count + 1, size + n
    return count, size


def finish(folder):
    from training_list import write_clips
    write_kinds(folder, exam_status(folder))
    compress(folder)
    write_clips(folder)
    (folder / MARK).unlink(missing_ok=True)


def show(captures):
    total, count, logs, packed = Counter(), Counter(), 0, 0
    for d in finished(captures):
        for kind, some in sorted_out(d, is_exam(d)).items():
            total[kind] += sum(some.values())
            count[kind] += len(some)
        log = log_file(d)
        logs += log.stat().st_size * (log.name == NAME)
        packed += log.stat().st_size * (log.name == PACKED)
    for kind, n in total.most_common():
        print(f"照片 {kind:9} {count[kind]:8} 张 {n / MB:9.1f} MB")
    print(f"日志 没压缩 {logs / MB:.1f} MB，已压缩 {packed / MB:.1f} MB")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("captures", type=Path)
    p.add_argument("--exam", type=Path)
    what = p.add_mutually_exclusive_group()
    what.add_argument("--compress", action="store_true")
    what.add_argument("--list", type=Path)
    what.add_argument("--delete", type=Path)
    what.add_argument("--finish", action="store_true")
    p.add_argument("--trips", action="store_true", help="update Deck practice counts after finishing recordings")
    p.add_argument("--but", default="", help="with --finish: the recording that is still written")
    a = p.parse_args()
    os.umask(0o077)
    if a.finish:
        if a.trips and sys.platform == "linux":
            os.environ["OPENBLAS_NUM_THREADS"] = "1"  # before finish imports numpy
        for mark in sorted(a.captures.glob("*/" + MARK)):
            if mark.parent.name == a.but:
                continue
            if a.trips and any((mark.parent / k).is_file() for k in ("DONE", "EXPERIENCE_CLOSED")):
                from roam_pauses import publish
                publish(mark.parent, a.captures.parent / "experience")
            try:
                finish(mark.parent)
            except Exception as exc:                    # one broken recording must not keep the others waiting
                print("tidy:", mark.parent.name, type(exc).__name__, flush=True)
                mark.unlink(missing_ok=True)
        if a.trips:
            # Only this disposable Linux child shares the live console's 2 GiB.
            # Bound even one enormous floor interval. Leave the last atomic report
            # in place on exhaustion. The separate nightly job rebuilds it in full.
            if sys.platform == "linux":
                import resource
                soft, hard = resource.getrlimit(resource.RLIMIT_AS)
                cap = 768 * 1024**2
                resource.setrlimit(resource.RLIMIT_AS, (cap if soft < 0 else min(soft, cap), hard))
            try:
                import experience
                experience.collect(a.captures, a.captures.parent / "experience", trips_only=True)
            except MemoryError:
                print("tidy: trip counts deferred to nightly review", flush=True)
    elif a.compress:
        before = after = 0
        for d in finished(a.captures):
            done = compress(d) or (0, 0)
            before, after = before + done[0], after + done[1]
        print(f"日志 {before / MB:.1f} MB 压成 {after / MB:.1f} MB")
    elif a.list:
        if not a.exam:
            p.error("--list needs --exam: a file with the names of recordings that are held back, or an empty one")
        exam = exam_names(a.exam)
        if missing := [n for n in exam if not (a.captures / n).is_dir()]:
            p.error("--exam names a recording that is not here: " + missing[0])
        out, total, count = plan(a.captures, exam)
        with open(a.list, "x", encoding="utf-8") as f:
            f.writelines(json.dumps(one) + "\n" for one in out)
        days = {}
        for one in out:
            day = days.setdefault((time.strftime("%Y-%m-%d", time.localtime(int(one["capture"][:19]) / 1e9)), one["kind"]), [0, 0])
            day[0] += len(one["seqs"])
            day[1] += one["bytes"]
        print("只列清单，什么都没删。可以删的：")
        for (day, kind), (n, size) in sorted(days.items()):
            print(f"  {day} {'停着' if kind == 'stand' else '普通行驶'} {n} 张 {size / MB:.1f} MB")
        print(f"  合计 {sum(n for n, _ in days.values())} 张 {sum(s for _, s in days.values()) / MB:.1f} MB")
        print("留着的：" + "，".join(f"{k} {(total[k] - sum(o['bytes'] for o in out if o['kind'] == k)) / MB:.1f} MB" for k in total))
        if sum(total[k] for k in ("event", "near", "compare", "labelled", "exam")) > KEPT:
            print("碰撞、对照和考试照片超过 5 GB：不会自动删，请车主决定")
    elif a.delete:
        n, size = delete(a.captures, [json.loads(line) for line in a.delete.read_text().splitlines()])
        print(f"删了 {n} 张 {size / MB:.1f} MB")
    else:
        show(a.captures)


if __name__ == "__main__":
    sys.exit(main())
