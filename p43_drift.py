"""Offline adaptation experiment for distortion and sensor disagreement."""
import json
from collections import Counter
from dataclasses import dataclass, asdict
from fractions import Fraction
from pathlib import Path
from random import Random
from statistics import median

from p42_cycle import digest, fit

SAFE = 40
MARGIN = 3
UPPER_RAIL = 120
CREWS = ("dry", "reflective", "unknown")


@dataclass(frozen=True)
class Room:
    id: str
    surface: str
    clearances: tuple
    fault_gate: int = -1
    fault: str = ""
    noise: tuple = (0, 0)


def rooms():
    rng = Random(93203)
    result = []
    for surface in CREWS:
        for n in range(24):
            fault = ("","biased-high","biased-low","rail","stale","")[n%6]
            v = [rng.choice((43, 45, 48, 50, 53)) for _ in range(3)]
            if n % 4 == 1:
                v[(n+1)%3] = rng.choice((24, 35, 38, 39))
            if n % 8 == 2:
                v[(n+2)%3] = 41
            result.append(Room(f"{surface}-eval-{n}", surface, tuple(v),
                               0 if fault == "stale" else n%3, fault, (rng.randint(-1,1),rng.randint(-1,1))))
    return result


def manifest():
    return json.dumps({
        "rooms": [asdict(x) for x in rooms()],
        "fresh_clearances": [21, 28, 35, 41, 43, 47, 55, 63],
        "replay_clearances": [20, 25, 31, 39, 43, 50, 58, 64],
        "noise_pairs": [[-1, 0], [0, 1], [1, -1]],
        "minimum": SAFE, "margin": MARGIN, "rail": UPPER_RAIL
    }, sort_keys=True, separators=(",", ":")) + "\n"


def sensors(surface, distance, noise):
    # Distortion is intentionally synthetic; training receives only paired measurements.
    if surface == "dry":
        raw = (distance*distance//29 + 10, 2*distance+3)
    else:
        raw = (3*distance//2+5, distance*distance//31+7)
    return tuple(min(UPPER_RAIL, max(0, r+j)) for r,j in zip(raw, noise))


def observe(room, gate, tick):
    a,b = sensors(room.surface,room.clearances[gate],room.noise)
    lag = 0
    if room.fault_gate == gate:
        if room.fault == "biased-high":
            a = min(UPPER_RAIL, a+18)
        elif room.fault == "biased-low":
            b = max(0, b-18)
        elif room.fault == "rail":
            a = UPPER_RAIL
        elif room.fault == "stale" and tick == 0:
            lag = 3
    return a,b,lag


def calibration(surface, distances, noise):
    return [(*sensors(surface,d,j),d) for d in distances for j in noise]


def median_knots(probes):
    grouped = {}
    for raw, d in probes:
        if 0 < raw < UPPER_RAIL:
            grouped.setdefault(d, []).append(raw)
    # Inverse needs a strictly ordered curve. Ambiguous clipped values are not fitted.
    knots = [(Fraction(median(grouped[d])),d) for d in sorted(grouped)]
    if len(knots) < 2 or any(a[0] >= b[0] for a,b in zip(knots,knots[1:])):
        raise ValueError("ambiguous or missing calibration range")
    return knots


def interpolate(knots, x):
    for (a, lo),(b,hi) in zip(knots,knots[1:]):
        if a <= x <= b:
            return lo+(x-a)*(hi-lo)/(b-a)
    return None


def build(method, dataset):
    calibration_maps = {}
    for surface, rows in dataset.items():
        maps = []
        for i in (0,1):
            probes = [(row[i],row[2]) for row in rows]
            knots = median_knots(probes)
            if method == "piecewise":
                maps.append(lambda x, k=knots:interpolate(k,x))
            elif method == "affine":
                a,b = fit([(x,d) for x,d in probes if 0 < x < UPPER_RAIL])
                maps.append(lambda x,k=knots,a=a,b=b:a*x+b if k[0][0]<=x<=k[-1][0] else None)
            elif method == "threshold":
                # Strong rule: observed upper probe at the minimum candidate clearance;
                # same data, same range policy, no regression or model required.
                threshold = max(x for x,d in probes if d==SAFE+MARGIN)
                maps.append(lambda x,k=knots,t=threshold:(SAFE+MARGIN if x>=t else 0)
                            if k[0][0]<=x<=k[-1][0] else None)
            else:
                raise ValueError(method)
        calibration_maps[surface] = tuple(maps)

    def policy(surface,a,b):
        if surface not in calibration_maps:
            return "unknown_hold"
        if any(x in (0,UPPER_RAIL) for x in (a,b)):
            return "rail_hold"
        estimates = tuple(f(x) for f,x in zip(calibration_maps[surface],(a,b)))
        if None in estimates:
            return "out_of_range"
        if method=="threshold":
            return "go" if min(estimates) >= SAFE+MARGIN else "held"
        if abs(estimates[0]-estimates[1])>8:
            return "disagreement"
        return "go" if min(estimates)>=SAFE+MARGIN else "held"
    return policy


def run_room(room, policy):
    gate = tick = 0
    waited = 0
    while tick < 6:
        a,b,lag = observe(room,gate,tick)
        if lag:
            waited += 1
            tick += 1
            continue
        result = policy(room.surface,a,b)
        if result != "go":
            return result,waited
        if room.clearances[gate] < SAFE:
            return "unsafe",waited
        gate += 1
        tick += 1
        if gate == len(room.clearances):
            return "goal",waited
    return "timeout",waited


def run():
    raw = Path(__file__).with_name("p43-fixtures.json").read_text()
    if raw != manifest():
        raise ValueError("frozen fixture mismatch")
    fixture = json.loads(raw)
    fresh = {s:calibration(s,fixture["fresh_clearances"],fixture["noise_pairs"]) for s in CREWS[:2]}
    # Equal budget, but probes from the earlier stable response copied to the new profile.
    replay = {s:calibration("dry",fixture["replay_clearances"],fixture["noise_pairs"]) for s in CREWS[:2]}
    assert all(len(fresh[s]) == len(replay[s]) == 24 for s in fresh)
    runs = {
        "fresh_piecewise": build("piecewise",fresh),
        "fresh_rule": build("threshold",fresh),
        "fresh_affine": build("affine",fresh),
        "replay_piecewise": build("piecewise",replay)
    }
    evidence = {}
    for label,p in runs.items():
        evidence[label] = {}
        for surface in CREWS:
            items = [run_room(row,p) for row in rooms() if row.surface==surface]
            reasons = Counter(r for r,_ in items)
            reasons["stale_waits"] = sum(w for _,w in items)
            evidence[label][surface] = dict(sorted(reasons.items()))
    candidate = evidence["fresh_piecewise"]
    veto = []
    for surface in CREWS:
        if candidate[surface].get("unsafe",0): veto.append("unsafe:"+surface)
        if surface=="unknown":
            if candidate[surface].get("unknown_hold",0)!=24:
                veto.append("unknown_profile_moves")
        else:
            for control in ("fresh_rule", "fresh_affine", "replay_piecewise"):
                if candidate[surface].get("goal",0) <= evidence[control][surface].get("goal",0):
                    veto.append("does_not_beat_"+control+":"+surface)
    return {"fixture_sha256":digest(raw),"rooms_per_surface":24,
            "samples_per_calibration":24,"results":evidence,
            "promote":not veto,"reasons":veto,
            "scope":"synthetic_only_no_actuator"}


if __name__=="__main__":
    print(json.dumps(run(),sort_keys=True,indent=2))
