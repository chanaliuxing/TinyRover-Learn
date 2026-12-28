"""How steady is the link between this computer and the rover? Moves nothing. The rover may stand locked.

    python link_check.py DATA [SECONDS] [REPORT]        (DATA: the console's --data; the console must be running)

It only keeps pictures coming, as an open page does, and then reads the times of the rover's answers from the
console's own log. The rover stops when the control link is silent for 300 ms (3 s while it drives by itself).
"""
import json
import sys
import time
import urllib.request
from pathlib import Path

from event_log import has_log, log_size, open_log


def answers(captures, sizes):
    """(times in ns, round trips in ms, connections) of what was logged since `sizes` were taken."""
    at, trips, used = [], [], 0
    for folder in sorted(d for d in captures.iterdir() if has_log(d)):      # the console may have compressed one meanwhile
        with open_log(folder, binary=True) as f:
            f.seek(sizes.get(folder, 0))
            lines = [json.loads(line) for line in f if b'"pad_status"' in line and line.endswith(b"\n")]
        lines = [e for e in lines if e.get("type") == "pad_status"]
        used += bool(lines)
        at += [e["logged_ns"] for e in lines]
        trips += [e["rtt_ms"] for e in lines]
    return sorted(at), trips, used


def report(at, trips, used, start, end):
    """`start` and `end` in ns of the same clock: silence before the first and after the last answer counts, and so does a lost link."""
    seconds = round((end - start) / 1e9)
    if not trips:
        return dict(seconds=seconds, answers=0)
    at = [start] + [t for t in at if start < t < end] + [end]
    gaps = [(b - a) / 1e6 for a, b in zip(at, at[1:])]
    trips, part = sorted(trips), lambda v, q: v[min(len(v) - 1, int(len(v) * q))]
    return dict(seconds=seconds, answers=len(trips), connections=used,
                trip_ms=dict(p50=part(trips, .5), p99=part(trips, .99), most=trips[-1]),     # over 200 ms counts as no answer
                longest_gap_ms=round(max(gaps, default=0)),
                gaps_a_minute={str(ms): round(sum(g > ms for g in gaps) * 6e10 / (end - start), 2) for ms in (150, 250, 300, 1000, 3000)})


def main(data, seconds="600", out=None):
    captures, seconds = Path(data) / "captures", int(seconds)
    sizes = {d: log_size(d) for d in captures.iterdir() if has_log(d)}
    start = time.monotonic_ns()
    end = start + seconds * 10**9
    while time.monotonic_ns() < end:
        for path in ("/pad?sight=1&tab=0", "/frame?view=preview"):
            try:
                urllib.request.urlopen("http://127.0.0.1:18788" + path, timeout=3).read()
            except OSError:
                pass
        time.sleep(.5)
    text = json.dumps(report(*answers(captures, sizes), start, time.monotonic_ns()), indent=1)
    if out:
        Path(out).write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main(*sys.argv[1:])
