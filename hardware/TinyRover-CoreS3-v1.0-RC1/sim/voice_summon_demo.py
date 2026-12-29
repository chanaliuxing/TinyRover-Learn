"""Synthetic Deck-to-rover integration. See docs/Voice-Summon.md. No hardware, real audio or network."""
from argparse import Namespace
import hashlib
import io
import json
import math
from pathlib import Path
import tempfile
from unittest.mock import patch
import wave

import numpy as np
from summon_rooms import FASTEST, HALF_LONG, LATE, PICTURE, TICK, Person, in_view
from world import Room, box
from spotter import FOCAL, GROUND, place
from summon import FRESH_MS, STOP_M
from voice_summon import Approach, Selection

SESSION, NONCE, POLICY = "a"*32, "b"*32, "c"*64


def hear(words, *, corrupt=False):
    """Use the real order/file gate, rover ASR result consumer and outbound projection.
    Stub speech recognition and reply playback only. No credentials or recognizer required.
    """
    from avatar import conversation, rover_turn
    arm = Approach(Selection(SESSION, NONCE, "selected"))
    clip = io.BytesIO()
    with wave.open(clip, "wb") as f:
        f.setparams((1, 2, 16000, 0, "NONE", ""))
        f.writeframes(bytes(32000))
    data = clip.getvalue()
    order = dict(v=1, session=SESSION, turn=1, nonce=NONCE, policy=POLICY,
                 sha256=hashlib.sha256(data).hexdigest(), expires=100+rover_turn.HOME_ORDER_SECONDS)
    with tempfile.TemporaryDirectory() as tmp:
        live = Path(tmp)
        rover_turn.write_private(live / rover_turn.QUESTION, data + (b"x" if corrupt else b""))
        rover_turn.write_private(live / rover_turn.ORDER, json.dumps(order).encode())

        def preview(intent):
            event = rover_turn.summon_order(intent, order, POLICY, 100.2, 200)
            arm.command(event, 0, SESSION)

        def worker(root):
            with patch.object(conversation, "transcribe", return_value=words), patch.object(conversation.session, "worker"):
                conversation.rover_answer(Namespace(language="auto"), root, summon_preview=preview)

        turns = rover_turn.Turns(live, live, POLICY, worker, lambda: True, lambda: None, wall=lambda: 100.)
        turns.take()
    return arm


def drive(arm, angle=0., interrupt=None):
    """Known track in an empty synthetic room. 5 Hz frames, delayed 280 ms.
    Same acceleration, coasting and turn model as summon_rooms. Never reverse.
    """
    room = Room(4)
    room.s = np.array(box(3, 2, 3, 2, 0))
    pose = np.array([1., 2., angle])
    owner = Person([3.55, 2.])
    speed = run = peak = 0.
    pending = None
    frames = []
    wish = arm.plan.wish()
    for t in range(0, 65000, TICK):
        if t % PICTURE == 0:
            view = in_view(room, pose, owner)
            things = []
            if view:
                deg, m = view
                x = 160 - FOCAL * math.tan(math.radians(deg))
                bottom = int(np.argmin(abs(GROUND - m)))
                found = place(("person", .95, x-10, 0, x+10, bottom))
                things.append(dict(found, track="selected"))
            # Keep the delayed queue ordered even when delay exceeds a frame period.
            frames.append((t, things))
        gap = math.dist(owner.at, pose[:2] + HALF_LONG * np.array([math.cos(pose[2]), math.sin(pose[2])])) - .05
        if frames and t - frames[0][0] >= LATE:
            at, things = frames.pop(0)
            data = dict(session=SESSION, linked=True, manual=False, safe=True,
                        front=gap, rear=.85, clear=[2., 2., 2.])
            if interrupt and t >= 1800:
                interrupt(arm, things, data)
            wish = arm.observe(t, at, things, **data)
            pending = at
        if pending is not None and t - pending >= FRESH_MS:
            wish = arm.cancel("timeout")
        if wish["way"] == "ahead" and arm.plan.active() and gap > STOP_M + speed * .98:
            run += TICK
            if run > 150:
                speed = min(FASTEST, speed + .65 * TICK / 1000)
        else:
            run = 0
            speed = max(0., speed - .47 * TICK / 1000)
        peak = max(speed, peak)
        if not speed and not arm.plan.active():
            return dict(state=arm.plan.state, reason=arm.plan.why, gap=round(gap, 3), peak=peak, ms=t)
        action = {0: "F", 1: "FL", -1: "FR"}[wish["steer"]]
        pose = room.move(pose, action, speed * TICK / 1000, 1.8)
    raise AssertionError("did not settle")


if __name__ == "__main__":
    for phrase in ("到我这里来", "过来", "come here", "Hey Jarvis, come to me"):
        result = drive(hear(phrase))
        print(phrase, result)
        if result["state"] != "arrived" or not STOP_M <= result["gap"] <= 1.2 or not 0 < result["peak"] <= FASTEST:
            raise SystemExit("did not arrive safely")
    for phrase in ("不要过来", "他说过来", "don't come here", "she said come to me"):
        if drive(hear(phrase))["peak"]:
            raise SystemExit("unexpected movement")
    if drive(hear("过来", corrupt=True))["peak"]:
        raise SystemExit("bad audio digest accepted")
