"""What one press does to this rover right now.

A press does nothing for a start-up time, then travel grows with its length.
The speed changes with the battery, so recent steps count most and every new
step corrects the model.
"""
FORGET = .85            # weight of a step, per later step in the same direction
STARTUP_MS = range(60, 181, 10)
MAX_PRESS_MS = 400


class Body:
    def __init__(self, steps=(), actions=("F", "B")):
        self.steps = {a: [] for a in actions}
        self.fit = {}
        for a, ms, mm in steps:
            self.add(a, ms, mm)

    def add(self, action, ms, mm):
        rows = self.steps[action]
        rows.append((ms, mm))
        del rows[:-30]
        best = None
        for start in STARTUP_MS:
            pairs = [(max(0, t - start), d, FORGET ** (len(rows) - 1 - i)) for i, (t, d) in enumerate(rows)]
            square = sum(w * x * x for x, _, w in pairs)
            if not square:
                continue
            speed = sum(w * x * d for x, d, w in pairs) / square
            error = sum(w * (speed * x - d) ** 2 for x, d, w in pairs)
            if speed > 0 and (best is None or error < best[0]):
                best = error, start, speed
        if best and len(rows) >= 3:
            self.fit[action] = best[1:]
        else:
            self.fit.pop(action, None)

    def predict(self, action, ms):
        """Millimetres for a press of this length, or None before there is a fit."""
        if action not in self.fit:
            return None
        start, speed = self.fit[action]
        return speed * max(0, ms - start)

    def press_for(self, action, mm, limit=MAX_PRESS_MS):
        """Press length for a distance, or None when it is out of reach."""
        if action not in self.fit:
            return None
        start, speed = self.fit[action]
        ms = round(start + mm / speed)
        return ms if ms <= limit else None

    def summary(self):
        return {a: dict(startup_ms=s, mm_per_s=round(v * 1000), steps=len(self.steps[a]))
                for a, (s, v) in self.fit.items()}
