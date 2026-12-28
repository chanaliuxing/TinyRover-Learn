"""The summons: when it goes, when it stands, when it gives up. Pure logic, no vehicle."""
import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "host"))
from summon import CALL_MS, FRESH_MS, LOST_MS, MOST_MS, NEAR_M, STOP_M, Summon    # noqa: E402

OPEN = math.inf


def person(deg, metres):
    return dict(name="person", degrees=deg, metres=metres)


def called():
    s = Summon()
    s.session = "s"
    return s


def call(key="a", age=200, intent="come", session="s"):
    return dict(v=1, id=key, session=session, intent=intent, age_ms=age)


class Orders(unittest.TestCase):
    def test_once_and_only_when_new(self):
        s = called()
        self.assertEqual(s.command(call(age=CALL_MS), 0), "refused:stale")
        self.assertEqual(s.command(call(age=-1), 0), "refused:stale")
        self.assertEqual(s.command(call(), 0), "accepted")
        self.assertEqual(s.command(call("b"), 0), "refused:busy")
        s.command(call(intent="stop", age=10**9), 0)                                  # however old
        self.assertEqual(s.state, "stopped")
        self.assertEqual(s.command(call(), 0), "refused:repeated")
        self.assertEqual(s.command(call("b"), 0), "accepted")

    def test_only_from_the_present_session(self):
        s = called()
        self.assertEqual(s.command(call(session="old"), 0), "refused:session")
        s.session = None                                                            # the voice is gone
        self.assertEqual(s.command(call(), 0), "refused:session")
        self.assertEqual(s.command(call(session=None), 0), "refused:session")
        s.session = "s"
        self.assertEqual(s.command(call(), 0), "accepted")
        s.command(call(intent="stop", session="old"), 0)
        self.assertEqual(s.state, "stopped")

    def test_odd_orders(self):
        for order in ({}, call(intent="dance"), call(key=None), call(key=""), call(age="now"), call(age=True), dict(call(), v=2)):
            s = called()
            self.assertTrue(s.command(order, 0).startswith("refused"), order)
            self.assertFalse(s.active())

    def test_stopped_stays_stopped(self):
        s = called()
        s.command(call(), 0)
        s.command(call(intent="stop"), 10)
        for t in range(100, 2000, 200):
            s.picture(t, [person(0, 2)])
            self.assertEqual(s.step(t, OPEN, OPEN)["way"], "stand")


class Going(unittest.TestCase):
    def setUp(self):
        self.s = called()
        self.s.command(call(), 0)

    def see(self, *where, start=200, every=200, front=OPEN, rear=OPEN, free=None):
        for i, w in enumerate(where):
            t = start + i * every
            self.s.picture(t, w if isinstance(w, list) else [person(*w)])
            out = self.s.step(t + 100, front, rear, free)
        return out

    def test_nobody_no_move_then_gives_up(self):
        for t in range(100, LOST_MS, 200):
            self.s.picture(t, [])
            out = self.s.step(t, OPEN, OPEN)
            self.assertEqual((out["way"], out["state"]), ("stand", "searching"))
        self.assertEqual(self.s.step(LOST_MS, OPEN, OPEN)["state"], "lost")

    def test_one_sighting_is_not_enough(self):
        self.assertEqual(self.see((0, 2.5))["way"], "stand")
        self.assertEqual(self.see((0, 2.5), start=400)["way"], "ahead")

    def test_sides(self):
        for deg, steer in ((0, 0), (15, 1), (-15, -1)):
            self.setUp()
            out = self.see((deg, 3), (deg, 3))
            self.assertEqual((out["state"], out["way"], out["steer"]), ("coming", "ahead", steer))

    def test_too_sharp_swings_backward_only_with_room(self):
        self.assertEqual({k: v for k, v in self.see((30, 1.5), (30, 1.5)).items() if k in ("way", "steer")}, dict(way="back", steer=1))
        self.setUp()
        self.assertEqual(self.see((30, 1.5), (30, 1.5), rear=.5)["way"], "stand")

    def test_stops_at_the_person_with_room_to_roll_out(self):
        self.assertGreater(NEAR_M, STOP_M + .4 * .85)
        out = self.see((0, NEAR_M - .05), (0, NEAR_M - .05))
        self.assertEqual((out["state"], out["way"]), ("arrived", "stand"))

    def test_the_laser_ends_it_when_the_shoes_are_not_seen(self):
        self.see((0, 1.4), (0, 1.3))
        self.assertEqual(self.s.step(600, .95, OPEN)["state"], "arrived")

    def test_a_thing_in_the_way_is_not_the_person(self):
        out = self.see((0, 2.6), (0, 2.6), front=.9)
        self.assertEqual((out["state"], out["why"]), ("waiting", "blocked"))

    def test_another_person_near_stands_it(self):
        out = self.see([person(0, 2.5)], [person(0, 2.5)], [person(-25, .9), person(0, 2.5)])
        self.assertEqual((out["way"], out["why"]), ("stand", "person_near"))

    def test_out_of_sight_never_goes_ahead(self):
        self.see((0, 3), (0, 3))
        for t in range(400 + FRESH_MS, 9000, 100):
            self.assertNotEqual(self.s.step(t, OPEN, OPEN)["way"], "ahead")

    def test_a_person_who_walks_makes_it_wait(self):
        out = self.see((-20, 3), (-10, 2.6), (5, 2.2), (20, 1.8))
        self.assertEqual((out["way"], out["why"]), ("stand", "moving"))

    def test_somebody_else_is_not_followed(self):
        self.see((-20, 3), (-20, 3))
        self.s.picture(600, [person(25, 1.6)])
        self.assertEqual(self.s.track[-1][1], -20)

    def test_no_range_no_move(self):
        self.see((0, 3), (0, 3))
        self.assertEqual(self.s.step(500, None, OPEN)["way"], "stand")
        self.assertEqual(self.s.step(500, OPEN, None)["way"], "stand")

    def test_goes_round_a_thing_or_waits(self):
        self.assertEqual(self.see((0, 3), (0, 3), free=[2, .5, 1.5])["steer"], 1)
        self.setUp()
        self.assertNotEqual(self.see((0, 3), (0, 3), free=[.4, .5, .4])["way"], "ahead")

    def test_swings_are_few(self):
        self.see((25, 3), (25, 3))
        back = [self.s.step(t, OPEN, OPEN)["way"] == "back" for t in range(1200, 15000, 100)]
        starts = sum(b and not a for a, b in zip([False] + back, back))
        self.assertTrue(1 <= starts <= 4)

    def test_it_always_ends(self):
        for t in range(200, MOST_MS + 400, 200):
            self.s.picture(t, [person(0, 3)])
            out = self.s.step(t, OPEN, OPEN)
        self.assertEqual((out["state"], out["why"]), ("lost", "time"))


if __name__ == "__main__":
    unittest.main()
