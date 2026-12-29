"""Offline only. Clock, owner selection, range and detector are all synthetic."""
import math
import unittest
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1] / "sim"))

from voice_summon import Approach, Selection

S, N = "a"*32, "b"*32
PICK = Selection(S, N, "selected")
COME = dict(v=1, intent="come", session=S, id=N, source="rover-voice", age_ms=200)
PERSON = dict(name="person", score=.9, degrees=0, metres=2.4, track="selected")


def frame(arm, t, people=None, **fields):
    data = dict(session=S, safe=True, linked=True, manual=False, front=2.4, rear=.9, clear=[2.]*3)
    data.update(fields)
    return arm.observe(t+280, t, [PERSON] if people is None else people, **data)


class Fixture:
    """Pure planner tests only. Cross-repository tests use the real evidence gate."""
    def __call__(self):
        return True

    def confirm(self, evidence, now, taken, corroborate):
        return True


def called():
    arm = Approach(PICK, permitted=Fixture())
    arm.command(COME, 0, S)
    return arm


class VoiceSummon(unittest.TestCase):
    def test_permit_mandatory_for_start_but_never_for_stop(self):
        for permit in (None, lambda: False, lambda: 1, lambda: True):
            arm = Approach(PICK, permitted=permit)
            self.assertTrue(arm.command(COME, 0, S).startswith("refused"))
        arm = called()
        arm.permitted = None
        self.assertEqual(arm.command(dict(intent="stop"), 0, None), "stopped")

    def test_latch_failure_of_observer(self):
        arm = called()
        frame(arm, 0)
        def fail(*args):
            raise RuntimeError("observer failed")
        arm.permitted.confirm = fail
        self.assertEqual(frame(arm, 200)["state"], "stopped")
        arm.permitted = Fixture()
        self.assertEqual(frame(arm, 400)["way"], "stand")

    def test_exact_one_time_order_and_independent_selection(self):
        for pick, order, session in [(None, COME, S), (Selection(S, N, ""), COME, S), (PICK, COME, "c"*32)] + [
                (PICK, dict(COME, **diff), S) for diff in (dict(id="f"*32), dict(session="c"*32),
                dict(age_ms=3000), dict(age_ms=-1), dict(v=True), dict(source="talk"), dict(track="injected"))]:
            arm = Approach(pick, permitted=Fixture())
            self.assertTrue(arm.command(order, 0, session).startswith("refused"))
            self.assertFalse(arm.plan.active())
        arm = called()
        self.assertEqual(arm.command(COME, 1, S), "refused:spent")
        self.assertEqual(frame(arm, 0)["way"], "stand")
        self.assertEqual(frame(arm, 200)["way"], "ahead")
        self.assertEqual(arm.command({"intent": "stop"}, 500, None), "stopped")
        self.assertEqual(arm.command(COME, 600, S), "refused:spent")
        self.assertEqual(frame(arm, 700)["way"], "stand")

    def test_never_switch_tracks_or_search_in_reverse(self):
        for people in ([], [dict(PERSON, track="other")], [PERSON, dict(PERSON, track="other", metres=.7)],
                       [PERSON, dict(PERSON, track="other", metres=4)], [dict(PERSON, degrees=None)],
                       [dict(PERSON, metres=.8)], [dict(PERSON, score=.2)], [dict(PERSON, degrees=31)],
                       [dict(PERSON, metres=math.nan)], [PERSON, dict(name="dog", metres=.8)]):
            arm = called()
            frame(arm, 0)
            self.assertEqual(frame(arm, 200)["way"], "ahead")
            self.assertEqual(frame(arm, 400, people)["way"], "stand")
            self.assertEqual(frame(arm, 600)["state"], "stopped")
        sharp = [dict(PERSON, degrees=30, metres=1.4)]
        arm = called()
        frame(arm, 0, sharp)
        self.assertEqual(frame(arm, 200, sharp)["state"], "stopped")

    def test_interlocks_are_latched(self):
        for change in (dict(linked=False), dict(manual=True), dict(safe=False), dict(front=None),
                       dict(front=.8), dict(rear=math.inf), dict(clear=[2., .4, 2.]), dict(session="c"*32)):
            arm = called()
            frame(arm, 0)
            self.assertEqual(frame(arm, 200)["way"], "ahead")
            self.assertEqual(frame(arm, 400, **change)["way"], "stand")
            self.assertEqual(frame(arm, 600)["state"], "stopped")
        for t in (0, 420):
            arm = called()
            frame(arm, 0)
            self.assertEqual(frame(arm, t)["state"], "stopped")

    def test_first_frame_cannot_extend_an_expired_deadline(self):
        # frame() delivers after 280 ms. 699 is in time, 700 is already stale.
        arm = called()
        self.assertEqual(frame(arm, 419)["state"], "waiting")
        self.assertEqual(frame(arm, 619)["way"], "ahead")
        for t in (420, 30000):
            arm = called()
            self.assertEqual(frame(arm, t)["why"], "stale")
            self.assertEqual(frame(arm, t + 200)["state"], "stopped")
            self.assertEqual(frame(arm, t + 400)["way"], "stand")
        from voice_summon_demo import drive
        got = drive(called(), camera=False)
        self.assertEqual((got["state"], got["reason"], got["ms"], got["peak"]), ("stopped", "stale", 700, 0))

    def test_require_confirmation_before_arrival(self):
        arm = called()
        near = [dict(PERSON, metres=.97)]
        self.assertEqual(frame(arm, 0, near, front=1.)["state"], "waiting")
        self.assertEqual(frame(arm, 200, near, front=.94)["state"], "arrived")
        self.assertEqual(frame(arm, 400)["way"], "stand")

    def test_simulated_approach_and_coast_to_rest(self):
        from voice_summon_demo import drive
        for angle in (.22, 0., -.22):
            got = drive(called(), angle)
            self.assertEqual(got["state"], "arrived")
            self.assertTrue(.60 <= got["gap"] <= 1.2)
            self.assertTrue(0 < got["peak"] <= .4)
        for interrupt in (lambda arm, people, data: people.clear(),
                          lambda arm, people, data: data.update(manual=True),
                          lambda arm, people, data: data.update(linked=False),
                          lambda arm, people, data: data.update(safe=False),
                          lambda arm, people, data: data.update(front=.5),
                          lambda arm, people, data: arm.command(dict(intent="stop"), 1800, S)):
            got = drive(called(), interrupt=interrupt)
            self.assertEqual(got["state"], "stopped")
            self.assertTrue(got["peak"] > 0 and got["gap"] > 1.2)
