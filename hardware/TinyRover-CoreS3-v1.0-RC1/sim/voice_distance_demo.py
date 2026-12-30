"""One synthetic voice turn in a straight, empty corridor. No hardware or sockets."""
import numpy as np

from synthetic_family import Scene
from voice_summon_demo import COAST, FASTEST, SESSION, STOP_M, TICK, drive, hear, roll
from world import Room, box

COME = "Jarvis，叫小车过来"
FORWARD = "Jarvis，叫小车往前走一米"
SAMPLE_MS = 60
TOLERANCE_MM = 30


def feedback(sample, t, brake, initial):
    if type(sample) is str and sample == "stop":
        return "cancelled", None
    if not isinstance(sample, tuple) or len(sample) != 3 or any(type(v) is not int for v in sample):
        return "range_lost", None
    front, rear, at = sample
    if not 0 <= t-at < SAMPLE_MS:
        return "stale", None
    if not (40 <= front <= 2500 and 40 <= rear <= 1300):
        return "range_lost", None
    if front <= STOP_M*1000 + brake + FASTEST*SAMPLE_MS:
        return "obstacle", None
    if initial is None:
        return None, 0.
    a, b = initial[0]-front, rear-initial[1]
    if abs(a-b) > 45:
        return "disagreement", None
    return None, (a+b)/2


def corridor(target, *, seed=4, limit=FASTEST, interrupt=None):
    """Fixed reference walls. Feedback is two noisy ranges, never pose or elapsed travel time.
    interrupt(t, sample) can replace a (front mm, rear mm, timestamp ms) tuple or request stop.
    """
    if type(target) is not int or not 1 <= target <= 1000 or not 0 < limit <= FASTEST:
        raise ValueError("invalid simulation")
    if target <= TOLERANCE_MM:
        return dict(state="stopped", reason="below_resolution", target_mm=target, measured_mm=0., peak=0.)
    room = Room(seed)
    room.s = np.array(box(1.125, 1., 1.125, 1., 0))
    start = .30
    pose = np.array([start, 1., 0.])
    speed = peak = run = 0.
    initial = cut = fault = estimate = None
    checkpoint = 0.
    for t in range(0, 10000, TICK):
        if t % SAMPLE_MS == 0:
            sample = (room.range_mm(pose, False, 2500), room.range_mm(pose, True, 1300), t)
            if interrupt and not fault:
                sample = interrupt(t, sample)
            if not fault:
                # Speed is the synthetic drivetrain state. Walls give measured progress.
                brake = speed**2 / (2*COAST) * 1000
                fault, estimate = feedback(sample, t, brake, initial)
                if not fault:
                    initial = initial or sample
                    if cut is None and estimate + brake + speed*SAMPLE_MS/2 >= target:
                        cut = t
                    if cut is None and t and t % 600 == 0:
                        if estimate - checkpoint < 20:
                            fault = "no_progress"
                        checkpoint = estimate
                if fault and cut is None:
                    cut = t
        # A hard ceiling cuts a failed run; it never reports successful distance.
        if cut is None and t >= 8000:
            cut, fault = t, "timeout"
        if cut is not None and not speed and t % SAMPLE_MS == 0:
            travelled = (pose[0]-start)*1000  # independent truth, scoring only
            if not fault and max(abs(estimate-target), abs(travelled-target)) > TOLERANCE_MM:
                fault = "off_target"
            return dict(state="stopped" if fault else "arrived", reason=fault or "distance",
                        target_mm=target, measured_mm=round(float(travelled), 1),
                        error_mm=round(float(travelled-target), 1), estimate_mm=estimate,
                        peak=peak, cut_ms=cut, ms=t)
        speed, run = roll(speed, run, cut is None, limit)
        peak = max(peak, speed)
        pose = room.move(pose, "F", speed*TICK/1000)
    raise AssertionError("did not settle")


def run(words, scene, *, corrupt=False, **options):
    """No persistent consumer. A new explicitly enabled synthetic scene per run."""
    events = []
    arm = hear(words, scene, corrupt=corrupt, motion_preview=events.append)
    if len(events) == 1:
        event = events[0]
        if event["intent"] == "come":
            return drive(arm, scene=scene)
        if event["intent"] == "forward":
            trial = scene.current()
            if (trial and trial.session == event["session"] == SESSION and trial.nonce == event["id"]
                    and scene.stopped is True and trial.issued_ns <= scene.now < trial.expires_ns
                    and trial.nonce not in scene.hints.seen):
                scene.hints.seen.add(trial.nonce)
                return corridor(event["distance_mm"], **options)
    return dict(state="stopped", reason="no_order", peak=0., measured_mm=0.)


if __name__ == "__main__":
    for words in (COME, FORWARD):
        print(words, run(words, Scene(simulate=True, marked=True)))
