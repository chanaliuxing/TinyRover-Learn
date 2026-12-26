"""Look, decide, take one short step, look again. No network and no hardware here.

The rover's own Gate still times every step and enforces the range limits.
"""
from body import Body
from policy import ACTIONS, allowed

SURE = .5               # below this the picture is unclear
STEP_MM = 60
FIRST_MS = 150          # press length until the body model has a fit
MAX_REFUSALS = 4        # then stop and call a person


class Autopilot:
    def __init__(self, limit_ms=300):
        self.body, self.limit, self.refusals = Body(), limit_ms, 0
        self.last = None        # (action, front mm before the step)

    def moved(self, ms, telemetry):
        """Correct the body model from a straight step, using the front range."""
        if self.last and self.last[0] == "F" and ms:
            before, after = self.last[1], telemetry["front"][0]
            if 0 < before < 2000 and 0 < after < 2000 and -10 <= before - after <= 200:
                self.body.add("F", ms, before - after)
        self.last = None

    def press(self, action, mm=STEP_MM):
        # Backward has no straight steps to learn from, so it borrows forward.
        if "F" not in self.body.fit:
            return FIRST_MS
        return max(60, self.body.press_for("F", mm, self.limit) or self.limit)

    def decide(self, probabilities, telemetry):
        """(action, press ms, why). STOP with why "stuck" means a person must help."""
        ranked = dict(zip(ACTIONS, map(float, probabilities)))
        action = max(ranked, key=ranked.get)
        why = "model"
        if action != "STOP" and (ranked[action] < SURE or not allowed(action, telemetry)):
            # Unsure, or the way is blocked: give ground on the side the model prefers.
            why = "unsure" if ranked[action] < SURE else "blocked"
            back = max(("BL", "BR"), key=ranked.get)
            action = back if allowed(back, telemetry) else "STOP"
        self.refusals = 0 if why == "model" and action != "STOP" else self.refusals + 1
        if self.refusals > MAX_REFUSALS:
            action, why = "STOP", "stuck"
        if action == "STOP":
            self.last = None
            return "STOP", 0, why
        self.last = action, telemetry["front"][0]
        return action, self.press(action), why
