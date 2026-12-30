"""Offline timing sensitivity on stored V41 samples. No controller or action output."""
from collections import deque
import csv
from pathlib import Path

# Delay in ms and assumed braking magnitude in mm/s². Scenarios, not a fit.
SCENARIOS = ((200, 1500), (400, 700), (600, 700))
FIELDS = 'ms phase on powered_ms tight v_est front front_ms front_status'.split()


def records():
    with (Path(__file__).resolve().parents[1] / 'docs/Roam-235.csv').open() as f:
        for row in csv.DictReader(f):
            # Range is recorded once per physical tick. Skip the renewal-only line.
            if row['front_ms']:
                yield {k: (float if k == 'v_est' else int)(row[k]) for k in FIELDS}


def limits(v, age, delay, brake):
    # Stop pushing (ordinary forward, fresh image) and warning during coast
    # are distinct comparisons. No credit for drag. Never reduce the input v.
    reference = 50 + int(v * .980)
    budget = 100 + v * (age + 200 + 2*3 + delay) / 1000 + v*v / (2*brake)
    return reference, budget


def observe(rows, delay, brake):
    history = deque(maxlen=4)
    last = None
    for r in rows:
        t, at, mm = r['ms'], r['front_ms'], r['front']
        age = t-at
        new = at != last
        previous, last = last, at
        if (r['phase'] != 1 or r['on'] or r['tight'] or not r['powered_ms']
                or r['front_status'] != 0 or mm <= 0 or not 0 <= age < 220):
            history.clear()
            continue
        if new:
            if history and (not 0 < at-previous < 220 or
                                not 0 < history[-1]-mm <= 250):
                history.clear()
            history.append(mm)
        closing = len(history) == 4 and history[0]-mm >= 30
        ref, budget = limits(r['v_est'], age, delay, brake)
        yield t, new, mm <= ref, mm <= budget, closing


def count(name, rows):
    for delay, brake in SCENARIOS:
        found = list(observe(rows, delay, brake))
        def first(column, require_new=False, require_closing=False):
            return next((p[0] for p in found if p[column] and
                         (p[1] or not require_new) and (p[4] or not require_closing)), '-')
        print(name, delay, brake, len(found), sum(p[1] for p in found), first(2),
              first(3), first(3, True), first(3, True, True))


def synthetic(distances):
    # Four separate range arrivals, held between samples.
    for t in range(0, len(distances)*66, 3):
        yield dict(ms=t, phase=1, on=0, powered_ms=600, tight=0, v_est=800.,
                   front=distances[t//66], front_ms=t//66*66, front_status=0)


if __name__ == '__main__':
    print('case delay brake ticks samples reference budget new closing_new')
    # Number Forward entries causally, without looking at later exits.
    groups = [[], []]
    leg = 0
    prior = None
    for row in records():
        phase = row['phase']
        if phase == 1 and prior != 1:
            leg += 1
        prior = phase
        if leg > 2:
            break
        if phase == 1:
            groups[leg-1].append(row)
    for i, group in enumerate(groups, 1):
        count(f'forward{i}', group)
    for name, data in [('far', [2400,2393,2404,2394]),
                       ('fixed', [700]*4),
                       ('drift', [760,740,720,700]),
                       ('sudden', [2400,2400,2400,350]),
                       ('held', [650]*4)]:
        count(name, list(synthetic(data)))
