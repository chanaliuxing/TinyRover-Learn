"""The driver's decisions and its memory. No network, no simulator, no hardware."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
from autopilot import MAX_WAITS, Autopilot                  # noqa: E402
from freespace import COLUMNS                               # noqa: E402


def telemetry(front=2500, rear=2500):
    return dict(front=[front, 0], rear=[rear, 0])


def view(metres=2.5, **columns):
    ahead = np.full(COLUMNS, float(metres))
    for key, value in columns.items():
        part = dict(left=slice(0, 8), right=slice(12, None), middle=slice(6, 14))[key]
        ahead[part] = value
    return ahead


class AutopilotTest(unittest.TestCase):
    def test_open_floor_goes_straight(self):
        action, ms, why = Autopilot().decide(view(), telemetry())
        self.assertEqual((action, why), ("F", "clear"))
        self.assertLessEqual(ms, 300)

    def test_turns_away_from_the_blocked_side(self):
        self.assertEqual(Autopilot().decide(view(right=.3, middle=.5), telemetry(600))[0], "FL")
        self.assertEqual(Autopilot().decide(view(left=.3, middle=.5), telemetry(600))[0], "FR")

    def test_backs_up_when_the_front_is_close(self):
        self.assertIn(Autopilot().decide(view(.25), telemetry(250))[0], ("BL", "BR"))

    def test_never_forward_or_back_against_the_range_limits(self):
        # Whatever the camera claims, a close or missing range reading wins.
        for front, rear in ((340, 290), (-1, -1), (200, -1), (-1, 200)):
            self.assertEqual(Autopilot().decide(view(), telemetry(front, rear))[0], "STOP", (front, rear))
        for front in (-1, 0, 100, 350):
            self.assertNotIn(Autopilot().decide(view(), telemetry(front))[0], ("F", "FL", "FR"), front)

    def test_boxed_in_calls_for_help_instead_of_pushing(self):
        pilot = Autopilot()
        said = [pilot.decide(view(.2), telemetry(200, 200)) for _ in range(MAX_WAITS + 1)]
        self.assertTrue(all(a == "STOP" and ms == 0 for a, ms, _ in said))
        self.assertEqual([why for *_, why in said], ["wait"] * MAX_WAITS + ["stuck"])

    def test_remembers_what_left_the_picture(self):
        pilot = Autopilot()
        pilot.see(view(right=.25), telemetry())
        for _ in range(4):
            pilot.last = "F", 2500
            pilot.moved(230, 0., telemetry(2440))
            pilot.see(view(), telemetry(2440))
        beside = pilot.map[(abs(pilot.map[:, 0]) < .12) & (pilot.map[:, 1] < 0)]
        self.assertTrue(len(beside))

    def test_does_not_steer_into_ground_it_never_saw(self):
        pilot = Autopilot()
        pilot.start = np.array([9., 9.])
        pilot.see(view(.1), telemetry())
        self.assertFalse(pilot.shown("FL"))
        self.assertFalse(pilot.shown("BL"))

    def test_turn_moves_the_map_the_right_way(self):
        pilot = Autopilot()
        pilot.map = np.array([[1., 0., 0.]])
        pilot.last = "FL", 2500
        pilot.moved(110, np.pi / 2, telemetry())            # no distance, only a left turn
        self.assertLess(pilot.map[0, 1], -.8)               # straight ahead is now on the right


if __name__ == "__main__":
    unittest.main()
