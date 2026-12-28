"""Answers the car found out by itself: a picture, the way it then steered, and whether that went well.

    python roam_labels.py CAPTURE... [--place NAME] [--out FILE]

Reads the `roam` legs (Roam.h, sent by Link.h) in events.jsonl of runs driven by the car
itself. Sends nothing and changes no recording. The picture is the last one taken before the
car chose its steering. The answer belongs to the way it tried and to no other:
  0  within 2 s it came too near, knocked, or its front range stood still for 1.5 s
  1  after 2 s it was still driving that way, and its front range showed it moving; or it was
     stopped sooner by an opinion only, had come 20 cm nearer by its laser, and there was still room
Since V34 also the slow tries where the camera saw something and the laser did not: 1 when it drove past the place
(`passed`), 0 when it touched, stood or came near something there. Without having
moved in the try before, standing proves nothing.
Everything else gets no answer, and is counted with its reason. Nothing in view proves nothing:
the car's own `rolled` and `speed` are guesses then. A stop because of the depth
model (`seenAhead`) is an opinion, not an outcome: what the car did cover before it is one. Idea from ChatGPT's branch, e7f901a.
"""
import argparse
import json
from collections import Counter
from pathlib import Path

from drive_labels import after, capture_ms

WAYS = ("F", "FL", "FR")
WHY = ("none", "near", "stood", "steered", "moved", "rearNear", "floorUsed", "lost", "halted", "bumped", "seenAhead",
       "doubted", "passed")     # V34: the camera saw what the laser did not; the slow try found nothing there
HORIZON_MS, OLD_MS = 2000, 250
TURN_MS = 300                   # sooner than this the new steering cannot have mattered
COAST_MS, SHORT_MM, ROOM_MM, JUMP_MM = 700, 200, 600, 80     # it rolls on after a stop; Roam.h turns back at 550 mm
PUSH_MS = 700                   # it can still roll this long after the last push
FLAT_MS, MOVED_MM = 1500, 100   # Roam.h calls it "stood" after 1.5 s without change


def read(folder):
    """{(epoch, start of run): [rows]} with the car's own state, in the order written."""
    runs = {}
    with open(Path(folder) / "events.jsonl", encoding="utf-8", errors="replace") as lines:
        for line in lines:
            if '"roam"' not in line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue                    # the last line of a recording that was cut off
            r = e.get("roam")
            if isinstance(r, dict) and r.get("run") and isinstance(r.get("legs"), list):
                runs.setdefault((e.get("epoch"), r["at"]), []).append(e)
    return runs


def merge(rows):
    """{number: leg}. Every row repeats the last six; the one with an end wins."""
    legs = {}
    for e in rows:
        for n, phase, steer, start, end, rolled, why in e["roam"]["legs"]:
            if why or n not in legs:
                legs[n] = dict(phase=phase, steer=steer, start=start, end=end, rolled=rolled, why=WHY[why])
    return legs


def covered(n, legs, rows, at):
    """It came SHORT_MM nearer on this way, rolling to a stop included, touched nothing and had room left."""
    end, then = legs[n]["end"], legs.get(n + 1)
    if after(end, at) < TURN_MS or not then or then["why"] == "bumped" and after(then["end"], end) <= COAST_MS:
        return False
    during = [e for e in rows if 0 <= after(e["ms"], at) and after(e["ms"], end) <= COAST_MS]
    fronts = [e["front"][0] for e in during]
    if len(fronts) < 6 or min(fronts) <= 0 or any(e.get("hit") for e in during):
        return False
    # A jump is another thing coming into the beam, not the car coming nearer.
    if any(abs(a["front"][0] - b["front"][0]) > JUMP_MM + max(0, after(b["ms"], a["ms"])) for a, b in zip(during, during[1:])):
        return False
    first, last = (sorted(x)[1] for x in (fronts[:3], fronts[-3:]))     # one odd reading decides nothing
    return first - last >= SHORT_MM and last >= ROOM_MM


def answer(n, legs, rows, pictures):
    """(label, reason, decision time, picture row). The label is None when nobody can say."""
    leg, before = legs[n], legs.get(n - 1)
    if leg["why"] == "none":
        return None, "no_end", None, None
    tried = leg["why"] == "passed" or before is not None and before["why"] == "doubted"
    if tried:
        at = leg["start"]                   # it stood and looked at the place, then went to see
    elif before and before["phase"] == 1 and before["why"] in ("moved", "steered"):
        at = leg["start"]                   # it rolled already and chose this way
    elif leg["rolled"] and leg["why"] != "moved" and not leg["steer"]:
        at = leg["start"] + leg["rolled"]   # went on straight once it rolled
    elif n > 1 and before is None:
        return None, "gap", None, None
    else:
        return None, "startup", None, None
    during = [e for e in rows if 0 <= after(e["ms"], at) <= max(after(leg["end"], at), 1)]
    seen = [e for e in pictures if 0 <= after(at, capture_ms(e)) <= OLD_MS]
    if not seen:
        return None, "no_picture", at, None
    picture = min(seen, key=lambda e: after(at, capture_ms(e)))
    if any(e.get("vbus") for e in during + [picture]):
        return None, "usb", at, picture
    if tried:
        why = "bumped" if leg["why"] == "halted" and rows[-1]["roam"].get("why") == "impact" else leg["why"]
        if not any(e.get("active", "F") != "STOP" for e in during):
            return None, "not_pushed", at, picture
        if why == "stood" and not leg["rolled"]:
            return None, "never_moved", at, picture     # perhaps the motors have no power
        return {"passed": 1, "bumped": 0, "stood": 0, "near": 0}.get(why), why, at, picture
    if leg["why"] in ("seenAhead", "steered") and after(leg["end"], at) < HORIZON_MS and covered(n, legs, rows, at):
        return 1, "covered", at, picture
    if any(e["roam"].get("tight") for e in during[:-1] + [picture]):
        return None, "turning_round", at, picture           # short moves with other limits
    ms, why = after(leg["end"], at), leg["why"]
    if ms < 0:
        return None, "clock", at, picture
    fronts = [e["front"][0] for e in during if after(e["ms"], at) <= HORIZON_MS and e["front"][0] > 0]
    spread = max(fronts) - min(fronts) if len(fronts) >= 5 else None
    if why == "halted" and rows[-1]["roam"].get("why") == "impact":
        why = "bumped"                      # the fifth knock ends the run
    if why in ("stood", "bumped") and not any(e.get("active", "F") != "STOP" for e in rows
                                              if after(e["ms"], at) >= -PUSH_MS and after(e["ms"], leg["end"]) <= 0):
        return None, "not_pushed", at, picture      # it did not drive: a hand, or motors that stayed off
    if why == "stood":
        if FLAT_MS <= ms < HORIZON_MS and spread is not None and spread < MOVED_MM:
            return 0, why, at, picture
        return None, "stood_unclear", at, picture       # its clock may have begun before the choice
    if ms >= HORIZON_MS:
        if why == "halted":                 # perhaps coasting blind
            return None, why, at, picture
        if spread is None or spread < MOVED_MM:
            return None, "not_seen_moving", at, picture
        return 1, "drove", at, picture
    if why in ("near", "bumped"):
        if leg["steer"] and ms < TURN_MS:
            return None, "too_soon", at, picture
        return 0, why, at, picture
    return None, why, at, picture


def label(folder, place=None):
    """([label], Counter of reasons without one) of one recording."""
    folder = Path(folder)
    out, left = [], Counter()
    for (epoch, start), rows in read(folder).items():
        legs = merge(rows)
        pictures = [e for e in rows if e.get("type") == "frame" and e.get("jpeg_mode") == "RGB"
                    and e.get("mode") == "ROAM" and (folder / f"{e['seq']}.jpg").is_file()]
        for n in sorted(legs):
            if legs[n]["phase"] != 1:
                continue
            y, why, at, picture = answer(n, legs, rows, pictures)
            if y is None:
                left[why] += 1
                continue
            out.append(dict(capture=folder.name, picture=f"{picture['seq']}.jpg", epoch=epoch, run=start, leg=n,
                            way=WAYS[legs[n]["steer"]], good=y, why=why, place=place, source="outcome",
                            age_ms=after(at, capture_ms(picture)), front=picture["front"][0], rear=picture["rear"][0]))
    return out, left


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("capture", nargs="+", type=Path)
    p.add_argument("--place", help="where it drove, as told by a person; needed to hold a place back for the exam")
    p.add_argument("--out", type=Path, help="a new file on this machine, one label a line; not for Git")
    a = p.parse_args()
    labels, left = [], Counter()
    for folder in a.capture:
        some, none = label(folder, a.place)
        labels += some
        left += none
    if a.out:
        with open(a.out, "x", encoding="utf-8") as f:
            f.writelines(json.dumps(x, sort_keys=True) + "\n" for x in labels)
    print("runs", len({(x["epoch"], x["run"]) for x in labels}), "labels", len(labels))
    for way in WAYS:
        some = [x["good"] for x in labels if x["way"] == way]
        print(f"{way:3} good {sum(some)} bad {len(some) - sum(some)}")
    print("bad because", dict(Counter(x["why"] for x in labels if not x["good"])))
    print("no answer", dict(left.most_common()))


if __name__ == "__main__":
    main()
