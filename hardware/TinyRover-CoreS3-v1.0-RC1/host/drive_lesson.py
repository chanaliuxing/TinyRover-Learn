"""Offline lessons for already screened experience rows. No movement or publication API."""
from collections import Counter, defaultdict
from itertools import groupby
from statistics import median

from body import Body
from drive_labels import after

AUTO = {"forward": "F", "reverse": "B"}
HUMAN = ("demo", "takeover")


def pair(e):
    # Two different sensors, both recent. Empty and out-of-range readings aren't distances.
    front, rear = e.get("front"), e.get("rear")
    if not (isinstance(front, list) and isinstance(rear, list) and len(front) == len(rear) == 2
            and e.get("front_status") == 0 and e.get("rear_status") == 11):
        return None
    f, ft = front
    b, bt = rear
    if (all(type(v) is int for v in (f, b, ft, bt)) and 40 <= f <= 4000 and 30 <= b <= 2000
            and all(0 <= t <= 0xffffffff and 0 <= after(e["ms"], t) < 220 for t in (ft, bt))
            and abs(after(ft, bt)) <= 100):
        return f, b, ft, bt


def travel(track, action, start, end):
    """Estimate change in range over this straight leg, not travel after coasting to rest."""
    samples = [s for e in track if (s := pair(e)) and after(end, s[2]) >= 0 and after(end, s[3]) >= 0]
    if not samples:
        return
    changes = []
    z = samples[-1]
    sign = 1 if action == "F" else -1
    for j, direction in ((0, -sign), (1, sign)):
        t = j + 2
        # A packet sent after launch may still carry a pre-launch range.
        # Take the last such reading independently on each sensor clock.
        first = max((i for i, s in enumerate(samples) if -220 < after(s[t], start) <= 0), default=None)
        if first is None or not 0 <= after(end, z[t]) < 220:
            return
        if len({s[t] for s in samples[first:]}) < 4:
            return
        for p, q in zip(samples, samples[1:]):
            delta, ms = direction * (q[j] - p[j]), after(q[t], p[t])
            if not 0 <= ms <= 220 or not -25 <= delta <= 150 or (not ms and delta):
                return
        changes.append(direction * (z[j] - samples[first][j]))
    front, rear = changes
    if min(front, rear) >= 30 and abs(front - rear) <= max(25, .2 * min(front, rear)):
        return (front + rear) / 2


def annotate(folder, events, rows):
    """Called within one confirmed floor interval. Never infer a successful route from a press."""
    frames = [e for e in events if e["type"] in ("frame", "state")]
    positions = {e["seq"]: i for i, e in enumerate(frames) if e["type"] == "frame"}
    for r in rows:
        human = r["kind"] in HUMAN
        if not human and (r["kind"] not in AUTO or r["outcome"] != "drove"):
            continue
        action = r["action"] if human else AUTO[r["kind"]]
        start, end = r["decision_ms"], r["end"]
        i = positions[r["seq"]]
        track = []
        for j in range(i, len(frames)):
            e = frames[j]
            if after(e["ms"], end) > (350 if human else 0) or (human and track and e.get("id") != r["id"]
                    and after(track[-1]["ms"], end) >= 100):
                break
            if after(e["ms"], start) < 0:
                track = [e]
            else:
                track.append(e)
        if not track or any(not 0 <= after(q["ms"], p["ms"]) <= 220 for p, q in zip(track, track[1:])):
            continue
        if any(e.get("vbus") != 0 or not e.get("imu_ok") or e.get("imu_drop") or e.get("gap")
               or (e["type"] == "frame" and e.get("fresh") != "fresh") for e in track):
            continue
        during = [e for e in track if after(e["ms"], start) >= 0]
        if not during or not any(e.get("active") == action and after(e["ms"], end) < 0 for e in during):
            continue
        if human:
            if any(e.get("id") != r["id"] or e.get("arm") != r["arm"] or e.get("mode") != "WEB_BENCH"
                   or (after(e["ms"], end) >= 0 and e.get("active") != "STOP")
                   or e.get("active") not in (action, "STOP") for e in during):
                continue
        elif any(e.get("mode") != "ROAM" or e.get("roam", {}).get("at") != r["run"]
                 or e.get("active") not in (action, "STOP") for e in during if after(e["ms"], end) < 0):
            continue
        if any(e.get("hit") or e.get("tilt") or e.get("lean") for e in during):
            if human:
                r["outcome"] = "adverse"
            continue
        if human and not any(e.get("active") == "STOP" and e.get("end") == end
                             and after(e["ms"], end) >= 100 for e in during):
            continue
        if action not in ("F", "B"):
            r["confirmed_stop"] = True  # Can only rate the following straight action.
            continue
        mm = travel(track, action, start, end)
        if mm is not None:
            r["range_change_mm"] = mm
            if human:
                r["outcome"] = "progress"


def daily(r):
    return r.get("place") in tuple("ABCDEFGHIJKLM")


def compare(rows, action):
    """Latest location held out entirely. Old and recent training recordings precede its last visit."""
    result = dict(status="short", samples=len(rows))
    if not rows or len({r["device"] for r in rows}) != 1:
        return result
    place = rows[-1]["place"]
    split = len(rows)
    while split and rows[split-1]["place"] == place:
        split -= 1
    exam = rows[split:]
    keys = ("photo", "capture", "session")
    used = {k: {r[k] for r in exam} for k in keys}
    train = [r for r in rows[:split] if r["place"] != place and all(r[k] not in used[k] for k in keys)]
    if not train:
        return result
    last = train[-1]["session"]
    old = [r for r in train if r["session"] != last]
    result.update(old=len(old), recent=len(train)-len(old), exam=len(exam))
    if min(result["old"], result["recent"], len(exam)) < 5:
        return result

    def fit(some):
        return Body((action, r["pushed_ms"], r["range_change_mm"]) for r in some)

    prior, candidate = fit(old), fit(train)
    for model in (prior, candidate):
        times = [t for t, _ in model.steps[action]]
        if action not in model.fit or max(times) - min(times) < 50:
            return result
        if any(not min(times) <= r["pushed_ms"] <= max(times) for r in exam):
            return result

    def error(fn):
        errors = [abs(fn(r["pushed_ms"]) - r["range_change_mm"]) for r in exam]
        return median(errors), max(errors)

    rule = error(lambda ms: ms * .5)  # self_check.train before its first fit
    before = error(lambda ms: prior.predict(action, ms))
    new = error(lambda ms: candidate.predict(action, ms))
    improved = new[0] < min(rule[0], before[0]) and new[1] <= min(rule[1], before[1])
    return dict(result, status="improved" if improved else "not_proven", rule_mm=rule[0],
                worst_mm=dict(rule=rule[1], prior=before[1], candidate=new[1]),
                prior_mm=before[0], candidate_mm=new[0], fit=dict(startup_ms=candidate.fit[action][0], mm_per_s=candidate.fit[action][1]*1000),
                interval_ms=[min(times), max(times)])


def teaching(human):
    """Recommend only a sequence observed before a measured change. Check against later corrections."""
    counts = Counter(r["outcome"] for r in human)
    votes = defaultdict(Counter)
    seen, checked, agreed = set(), 0, 0
    for _, group in groupby(human, key=lambda r: (r["capture"], r["teaching_id"])):
        lesson = list(group)
        r = lesson[0]
        original = r.get("prior_action") if r["kind"] == "takeover" else "demo"
        if not original or any(x["outcome"] == "adverse" for x in lesson):
            continue
        # A turn alone cannot prove passage. Record it only as context of a straight move.
        actions = []
        for x in lesson:
            actions.append(x["action"])
            if x["outcome"] == "progress":
                break
            if not x.get("confirmed_stop"):
                actions.clear()
                break
        if not actions or x["outcome"] != "progress":
            continue
        key = r["scene"], original
        visit = key, r["session"]
        if visit in seen:
            continue
        seen.add(visit)
        if votes[key]:
            checked += 1
            agreed += votes[key].most_common(1)[0][0] == tuple(actions)
        votes[key][tuple(actions)] += 1
    corrections = []
    for (scene, original), choices in sorted(votes.items()):
        actions, support = choices.most_common(1)[0]
        corrections.append(dict(scene=scene, prior_action=original, actions=list(actions), visits=support))
    return dict(progress=counts["progress"], adverse=counts["adverse"], unrated=counts["unrated"],
                corrections=corrections, checked=checked, agreed=agreed)


def report(rows):
    """Rows from experience.index, already ordered by recording. Never train motion on a lesson."""
    rows = [r for r in rows if daily(r)]
    result = {k: compare([r for r in rows if r["kind"] == k and "range_change_mm" in r], action)
              for k, action in AUTO.items()}
    human = [r for r in rows if r["kind"] in HUMAN]
    if len({r["device"] for r in human}) > 1:
        human = []
    lessons = result["teaching"] = teaching(human)
    least = min(AUTO, key=lambda k: result[k]["samples"])
    result["practice"] = (least if result[least]["samples"] < 15 else
                          "new_place" if any(result[k]["status"] == "short" for k in AUTO) else
                          "demo" if lessons["adverse"] or lessons["unrated"] else "compare")
    return result
