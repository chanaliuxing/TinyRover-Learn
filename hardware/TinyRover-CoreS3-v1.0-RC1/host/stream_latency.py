"""Summarize one station session without exposing images or credentials."""
import argparse
from collections import deque
import gzip
import json
from pathlib import Path


def summarize(rows, limit=500):
    frames = deque((r for r in rows if r.get("type") == "frame" and
                    "age_upper_ns" in r), maxlen=limit)
    if len(frames) < 2:
        raise ValueError("need at least two synchronized frames")
    for a, b in zip(frames, list(frames)[1:]):
        if (a["seq"] >= b["seq"] or a["ingress_ns"] >= b["ingress_ns"]
                or a.get("session") != b.get("session")):
            raise ValueError("expected a single ordered session")

    def ms(fn):
        data = sorted(fn(r) for r in frames)
        return {f"p{n}": round(data[(len(data)-1)*n//100], 2) for n in (50, 95)}

    def preparation(row):
        return (row["send_us"] - row["capture_us"]) / 1000

    span = (frames[-1]["ingress_ns"] - frames[0]["ingress_ns"]) / 1e9
    result = dict(frames=len(frames), fps=round((len(frames)-1) / span, 2),
                  fresh_pct=round(100*sum(r["fresh"] == "fresh" for r in frames)/len(frames), 1),
                  age_upper_ms=ms(lambda r: r["age_upper_ns"]/1e6),
                  camera_to_send_ms=ms(preparation),
                  # Includes assembly, HMAC, transport and clock uncertainty.
                  remainder_upper_ms=ms(lambda r: r["age_upper_ns"]/1e6 - preparation(r)),
                  ingress_to_log_ms=ms(lambda r: (r["logged_ns"]-r["ingress_ns"])/1e6))
    for label in ("fb_us", "jpeg_us", "queue_us"):
        if all(label in r for r in frames):
            result[label[:-3]+"_ms"] = ms(lambda r: r[label]/1000)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events", type=Path)
    parser.add_argument("--limit", type=int, default=500)
    args = parser.parse_args()
    with (gzip.open if args.events.suffix == ".gz" else open)(args.events, "rb") as stream:
        print(json.dumps(summarize((json.loads(line) for line in stream if line.endswith(b"\n")),
                                   args.limit), indent=2))
