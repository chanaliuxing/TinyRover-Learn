"""Pictures of a standing car: the last seconds stay in memory, the disk gets them only when something happens.

While the car stands and nothing needs its pictures, each is held here for BACK seconds and then forgotten; one in
EVERY seconds is kept anyway (`due`). As soon as it moves, is knocked or leans, or the
link drops, `take` hands over what was held, so the seconds before it are never missing. The log always has the row of every
picture, with `held` when its file was not written at once. No file, no clock and no thread of its own.
"""
from collections import deque

from photo_kinds import ENDS

S = 1_000_000_000
BACK, AFTER, EVERY = 5 * S, 5 * S, 30 * S       # photo_kinds.py needs 3 s before and 1 s after; the car rolls out within 2.5


class Standing:
    def __init__(self):
        self.held, self.last = deque(), {}
        self.until = 0                  # everything is kept up to here
        self.kept = None                # the last picture that was

    def notice(self, row, now):
        """Anything the car says about itself. A lasting mark counts once, so a car that lies on its side can rest."""
        moving = row.get("active", "STOP") != "STOP" or row.get("mode") == "ROAM"
        for name in ("hit", "tilt", "hit_ms", "tilt_ms", "why"):
            if name not in row:
                continue
            new, old = row[name], self.last.get(name)
            self.last[name] = new
            if name == "why":
                moving |= new in ENDS and new != old
            elif name in ("hit", "tilt"):
                moving |= bool(new) and not old
            else:
                moving |= old is not None and new != old
        if moving:
            self.until = now + AFTER

    def due(self, now):
        return self.kept is None or now - self.kept >= EVERY

    def hold(self, now, path, jpeg):
        self.held.append((now, path, jpeg))
        while now - self.held[0][0] > BACK:
            self.held.popleft()

    def take(self):
        """[(path, jpeg)] to be written now."""
        out = [(path, jpeg) for _, path, jpeg in self.held]
        self.held.clear()
        return out


def save(pictures):
    """In a thread. A full disk costs these pictures and nothing else."""
    for path, jpeg in pictures:
        try:
            path.write_bytes(jpeg)
        except OSError as exc:
            print("standing pictures:", type(exc).__name__, flush=True)
            return
