"""Outcome-v1 for verified ROAM v2 telemetry, independent of the nine-action trainer.

Reuse the signed capture path, image eligibility and wrapping clock of drive_labels.
ROAM learns a *pre*decision view and one observed result, not human hold labels.
All times in derived files are relative to the firmware run start. Never drives.
"""
from collections import Counter
from drive_labels import after, capture_ms, usable

HEADS = ("F", "FL", "FR")
ACTIONS = HEADS + ("B", "BL", "BR")
FIELDS = ("id phase steer start end rolled why kind on turn powered flags drive").split()
MAX_GAP = 350


def uint(n):
    return type(n) is int and 0 <= n <= 0xffffffff


def unpack(raw, at, budget):
    if not isinstance(raw, list) or len(raw) != len(FIELDS) or not all(map(uint, raw)):
        raise ValueError("bad_leg")
    d = dict(zip(FIELDS, raw))
    if not (1 <= d["id"] <= 4096 and d["phase"] in (1, 2) and d["steer"] <= 2
            and d["kind"] in (0, d["phase"]) and d["flags"] <= 31):
        raise ValueError("bad_leg")
    d["action"] = ACTIONS[(d["phase"] - 1) * 3 + d["steer"]]
    # Completed legs can end precisely on the wrapping tick, so use the
    # terminal reason, not an integer-zero sentinel, to resolve that case.
    d["on"] = after(d["on"], at) if d["on"] or d["powered"] and not d["start"] else None
    d["end"] = after(d["end"], at) if d["why"] or d["end"] else None
    d["start"] = after(d["start"], at)
    start, on, end = d["start"], d["on"], d["end"]
    if not (0 <= start <= budget and (on is None or start <= on <= budget)
            and (end is None or (on if on is not None else start) <= end <= budget + 1000)
            and (not d["powered"] or on is not None and
                 d["powered"] <= (end if end is not None else budget + 1000) - on)):
        raise ValueError("leg_clock")
    return d


def collect_legs(rows, at, budget, issues):
    """Merge the rolling six-entry log, never replace a final leg with stale video."""
    index = {}
    for r in rows:
        for raw in r["roam"].get("legs", []):
            try:
                d = unpack(raw, at, budget)
            except ValueError as exc:
                issues.add(str(exc))
                continue
            old = index.get(d["id"])
            if old:
                if any(old[k] != d[k] for k in ("phase", "steer", "start", "kind", "drive")):
                    issues.add("leg_conflict")
                if old["end"] is not None:
                    if d["end"] is not None and old != d:
                        issues.add("leg_conflict")
                    continue
            index[d["id"]] = d
    legs = sorted(index.values(), key=lambda x: x["id"])
    last = 0
    for i, d in enumerate(legs, 1):
        if d["id"] != i:
            issues.add("leg_gap")
        if d["start"] < last:
            issues.add("leg_overlap")
        if d["end"] is None:
            issues.add("open_leg")
        last = d["end"] if d["end"] is not None else d["start"]
    return legs


def frame_time(r, at):
    return after(capture_ms(r), at) * 1000 + r["capture_us"] % 1000


def ranges(r):
    """Accept only the two physical ToF validity conventions used by Sensors.h."""
    try:
        f, ft = r["front"]
        b, bt = r["rear"]
        if (r["front_status"] == 0 and r["rear_status"] == 11
                and 40 <= f <= 4000 and 30 <= b <= 2000
                and all(0 <= after(r["ms"], t) < 220 for t in (ft, bt))):
            return f, b, ft, bt
    except (TypeError, KeyError, ValueError):
        pass
    return None


def covered(times, start, end):
    return all(b-a <= MAX_GAP for a, b in zip([start]+times, times+[end]))


def scene_range(photo, key, ok, low, reliable, high):
    """Body-Model V23. No post-exposure echo, invalid echo or false precision."""
    try:
        mm, stamp = photo[key]
        age = after(capture_ms(photo), stamp)
        if (photo[key+"_status"] == ok and uint(mm) and uint(stamp)
                and low <= mm <= high and 0 <= age < 220):
            return dict(mm=mm if mm <= reliable else None, age_ms=age,
                        state="measured" if mm <= reliable else "far")
    except (KeyError, ValueError, TypeError):
        pass
    return dict(mm=None, age_ms=None, state="unknown")


def outcome(d, frames, timed, confirmed):
    """Only the tried head gets a 0/1. Suspected contact alone never teaches."""
    def excluded(reason):
        return dict(status="excluded", reason=reason, target=[None]*3)

    if d["kind"] != 1:
        return excluded("startup" if not d["kind"] else "reverse")
    on, end, turn, flags = d["on"], d["end"], d["turn"], d["flags"]
    if on is None or not d["powered"]:
        return excluded("no_output")
    if end is None or end <= on:
        return excluded("missing_end")
    before = [(t, r) for t, r in frames if 0 <= t < d["start"]*1000]
    if not before:
        return excluded("no_predecision_frame")
    t, photo = before[-1]
    d.update(seq=photo["seq"], sha256=photo["sha256"], exposure_us=t)
    if on*1000-t > 250000:
        return excluded("frame_too_old")
    d["scene"] = dict(front=scene_range(photo, "front", 0, 40, 2000, 4000),
                      rear=scene_range(photo, "rear", 11, 30, 1200, 2000))
    if not (turn == 0 if d["steer"] == 0 else 0 < turn < 2000):
        return excluded("bad_turn_plan")
    if not flags & 1:
        return excluded("progress_unconfirmed")
    if not flags & 2:
        return excluded("protocol_interrupted")
    if d["powered"] < min(turn, end-on):
        return excluded("turn_interrupted")
    if d["powered"] < end-on and not flags & 8:
        return excluded("coast_unverified")
    span = [(t, r) for t, r in timed if on <= t < min(end, on+2000)]
    if not span or not covered([t for t, _ in span], on, min(end, on+2000)):
        return excluded("telemetry_gap")
    if not any(r.get("active") == d["action"] for t, r in span if not turn or t-on < turn):
        return excluded("output_not_seen")
    for elapsed, r in span:
        if (r.get("mode") != "ROAM" or r.get("imu_ok") != 1
                or r.get("tilt") or r.get("hit") or r.get("imu_drop", 0)
                or not ranges(r)):
            return excluded("sensor_gap")
        act = r.get("active")
        if elapsed-on < turn:
            if act != d["action"]:
                return excluded("action_mismatch")
        elif act not in ("F", "STOP") and not (
                act == d["action"] and elapsed-on <= turn+15):
            return excluded("action_mismatch")
        elif act == "STOP" and not flags & 8:
            return excluded("coast_unverified")
    # A stuck sensor pair that contradicts progress across the full window
    # is not evidence of free travel, even when an earlier progress bit stuck.
    if end-on >= 2000 and all(r["front"][0] == span[0][1]["front"][0]
                              and r["rear"][0] == span[0][1]["rear"][0]
                              for _, r in span):
        return excluded("stationary")
    if flags & 16:
        if not confirmed or end-on > 2000 or d["why"] != 8:
            return excluded("review_contact")
        reason, y = "confirmed_contact", 0
    elif d["why"] == 1 and flags & 4 and end-on <= 2000:
        reason, y = "verified_obstacle", 0
    elif d["why"] == 3 and end-on >= 2000 and not flags & 4:
        reason, y = "horizon", 1
    else:
        return excluded("censored")
    return dict(status="labeled", reason=reason,
                target=[y if a == d["action"] else None for a in HEADS])


def estimate(timed, elapsed):
    """Dual-range evidence intervals, not odometry. Never use PWM or gyro alone.

    Pair distinct samples over 100-300 ms, requiring opposite >=40 mm trends and
    the same drive direction. Count no unobserved time, including startup gaps.
    """
    anchor = last = None
    motion = longest = streak = coast = 0
    for t, r in timed:
        pair = ranges(r)
        phase = r["roam"].get("phase")
        if (not pair or not 0 <= t <= elapsed or r.get("mode") != "ROAM"
                or phase not in (1, 2) or r.get("imu_ok") != 1 or r.get("hit") or r.get("tilt")):
            anchor = None
            continue
        point = t, phase, pair, r["active"]
        if not anchor or phase != anchor[1] or t-anchor[0] > 300:
            anchor = point
            continue
        start, _, old, button = anchor
        if t-start < 100 or old[2] == pair[2] or old[3] == pair[3]:
            continue
        direction = 1 if phase == 1 else -1
        df, db = (old[0]-pair[0])*direction, (pair[1]-old[1])*direction
        # Slow movement can take longer than one frame pair to clear noise.
        if -15 <= min(df, db) < 40 and max(df, db) < 120 and t-start < 300:
            continue
        anchor = point
        if min(df, db) < 40 or max(df, db) > 2*(t-start) or abs(df-db) > 80:
            continue
        dt = t-start
        motion += dt
        streak = (streak if last == (start, phase) else 0) + dt
        last = t, phase
        longest = max(longest, streak)
        if button == r["active"] == "STOP":
            coast += dt
    return dict(motion_ms=motion, longest_ms=longest, coast_estimate_ms=coast,
                unconfirmed_ms=elapsed-motion, motion_method="dual_tof_estimate")


def windows(triggers, rows, at):
    """Reference hardlinked images and telemetry lines; report actual coverage."""
    timing = sorted((after(r["ms"], at), i+1) for i, r in enumerate(rows))
    images = sorted((frame_time(r, at), r["seq"]) for r in rows if r.get("jpeg_ok"))
    for t, reason in sorted(triggers):
        start, end = t-3000, t+2000
        lines = [(u, i) for u, i in timing if start <= u <= end]
        frames = [(u//1000, i) for u, i in images if start*1000 <= u <= end*1000]
        yield dict(at_ms=t, reason=reason, start_ms=start, end_ms=end,
                   telemetry_lines=[i for _, i in lines], frames=[i for _, i in frames],
                   telemetry_covered=covered([u for u, _ in lines], start, end),
                   video_covered=covered([u for u, _ in frames], start, end))


def derive(meta, rows, issues=(), confirmed=()):
    """Replay the sidecar. Explicitly reviewed impact leg IDs are optional.

    The live recorder never supplies confirmed. Reviewers must check visual
    evidence and the first cause before an offline re-evaluation.
    """
    issues = set(issues)
    key = meta["epoch"], meta["session"], meta["run_id"]
    active = []
    for r in rows:
        if (r.get("epoch"), r.get("session")) != key[:2]:
            issues.add("identity")
            continue
        if (r.get("roam") or {}).get("run") == key[2]:
            active.append(r)
    at = active[0]["roam"]["at"] if active else 0
    if not active or not uint(at) or any(r["roam"]["at"] != at for r in active):
        issues.add("run_identity")
        active, at = [], 0
    timed = sorted(((after(r["ms"], at), r) for r in active), key=lambda v: v[0])
    stops = [(t, r["roam"]["why"]) for t, r in timed if r["roam"].get("why")
             and r.get("mode") in ("LOCK", "WEB_BENCH") and r.get("active") == "STOP"]
    if not stops:
        issues.add("missing_stop")
    if len(set(w for _, w in stops)) > 1:
        issues.add("end_conflict")
    if any(r["roam"].get("v") != 2 for r in active):
        issues.add("wire_version")
    if stops and any(t > stops[0][0] and r.get("mode") == "ROAM" for t, r in timed):
        issues.add("resumed_after_stop")
    end, reason = stops[0] if stops else (max([0]+[t for t, _ in timed]), meta.get("host_end"))
    stop_seen = end
    final = {after(r["roam"]["last"], at) for _, r in timed
             if r["roam"].get("why") and uint(r["roam"].get("last"))}
    seeds = {r["roam"]["seed"] for r in active if uint(r["roam"].get("seed"))}
    if len(final) > 1 or len(seeds) > 1:
        issues.add("run_conflict")
    if final:
        end = min(final)
        if end > stop_seen:
            issues.add("stop_clock")
    if not 0 <= end <= meta["budget_ms"] + 4000:
        issues.add("run_clock")
        end = 0
    legs = collect_legs(active, at, meta["budget_ms"], issues)
    if not legs and any(r.get("active") in ACTIONS for r in active):
        issues.add("missing_legs")
    if legs and (legs[-1]["end"] or 0) > end:
        issues.add("late_leg")
    if any(r.get("vbus") == 1 and r.get("mode") == "ROAM" for r in active):
        issues.add("usb")
    frames = sorted(((frame_time(r, at), r) for r in active if r.get("jpeg_ok")
                     and r.get("jpeg_mode") == "RGB" and r.get("vbus") == 0
                     and r.get("mode") == "ROAM" and usable(r)), key=lambda p: p[0])
    triggers = set()
    if reason and reason != "complete":
        triggers.add((end, reason))
    for t, r in timed:
        for name in ("hit", "tilt"):
            if r.get(name):
                stamp = r.get(name+"_ms")
                if stamp and 0 <= after(stamp, at) <= end:
                    triggers.add((after(stamp, at), name))
                elif not any(why == name for _, why in triggers):
                    triggers.add((t, name))
    labels, body, review, applied = [], [], [], []
    prior = None
    for t, r in timed:
        state = r.get("active"), r["roam"].get("phase")
        if t <= stop_seen and state != prior:
            applied.append(dict(observed_ms=t, output=state[0], phase=state[1],
                                source=r["type"], commanded=True))
            prior = state
    valid = [ranges(r) for t, r in timed if 0 <= t <= end]
    valid = [p for p in valid if p]
    powered, attempted, never = 0, 0, 0
    counts, power_by_action = Counter(), Counter()
    for d in legs:
        if d["end"] is not None:
            powered += d["powered"]
            if d["powered"]:
                counts[d["action"]] += 1
                turn_on = min(d["turn"], d["powered"]) if d["steer"] else 0
                power_by_action[d["action"]] += turn_on
                power_by_action[d["action"][0]] += d["powered"] - turn_on
            incident = {1: "near", 2: "stood", 5: "rear_near"}.get(d["why"])
            if incident:
                triggers.add((d["end"], incident))
        d.update(outcome(d, frames, timed, d["id"] in confirmed and reason == "impact"
                         and d["id"] == legs[-1]["id"]
                         and (not final or d["end"] == end)))
        if d["kind"] != 1:
            body.append(d)
            continue
        if d["on"] is None or not d["powered"]:
            never += 1
        else:
            attempted += 1
        if d["status"] == "labeled" and meta["field"] and not issues:
            labels.append(d)
        else:
            if d["status"] == "labeled":
                d.update(status="excluded", target=[None]*3,
                         reason="quarantine" if issues else "diagnostic")
            review.append(d)
    events = list(windows(triggers, rows, at))
    summary = dict(state="quarantine" if issues else "saved", why=reason or "unknown",
                   path=meta["path"], run_id=meta["run_id"], site=meta["site"], field=meta["field"],
                   powered_ms=powered, stop_seen=bool(stops), stop_observed_ms=stop_seen,
                   seed=min(seeds) if seeds else None, elapsed_ms=end, at=at,
                   usable=len(labels), excluded=attempted-len(labels), no_output=never,
                   attempted=attempted, issues=sorted(issues), events=len(events),
                   actions={a: counts[a] for a in ACTIONS}, review_only=True,
                   planned_power_ms={a: power_by_action[a] for a in ACTIONS},
                   heads={a: dict(positive=sum(d["action"] == a and 1 in d["target"] for d in labels),
                                  negative=sum(d["action"] == a and 0 in d["target"] for d in labels),
                                  unknown=sum(d["action"] == a for d in review)) for a in HEADS},
                   min_front_mm=min((p[0] for p in valid), default=None),
                   min_rear_mm=min((p[1] for p in valid), default=None),
                   exclusion_reasons=dict(Counter(d["reason"] for d in review)),
                   video_drops=sum(r.get("gap", 0) for r in active if r["type"] == "frame"),
                   **estimate(timed, end))
    return summary, {"forward": labels, "body": body, "review": review, "incidents": events,
                     "outputs": applied}
