"""Distances from a made-up depth picture, and the choice of button. No model, no network."""
import math
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
from depth_view import EYE, FOCAL, INVERSE, PITCH, choose, clear, distances, possible    # noqa: E402
from drive_steps import room                                                    # noqa: E402
from freespace import COLUMNS, FAR                                              # noqa: E402

INF = math.inf


def scene(*things, scale=7., shift=2.):
    """Floor, plus upright things (first column, last column, metres), as relative depth."""
    d = np.repeat(np.maximum(INVERSE, .1)[:, None], 320, 1)
    for a, b, m in things:
        foot = int(120 + FOCAL * math.tan(math.atan(EYE / m) - PITCH))
        d[:foot, a:b] = np.maximum(d[:foot, a:b], 1 / (m * math.cos(PITCH) + EYE * math.sin(PITCH)))
    return scale * d + shift


def view(metres=FAR, **parts):
    v = np.full(COLUMNS, float(metres))
    for k, m in parts.items():
        v[dict(left=slice(0, 8), middle=slice(8, 12), right=slice(12, 20))[k]] = m
    return v


class DepthViewTest(unittest.TestCase):
    def test_measures_things_on_the_floor(self):
        for m in (.5, .8, 1.2):
            ahead, rough = distances(scene((160, 320, m)))
            self.assertLess(rough, .02)
            self.assertTrue((ahead[:9] == FAR).all(), ahead)
            np.testing.assert_allclose(ahead[11:], m, rtol=.2)

    def test_a_low_thing_is_not_taken_for_what_is_behind_it(self):
        for m, wall in ((.5, FAR), (.8, FAR), (.8, 3), (1., 3)):
            d, behind = scene((0, 320, m)), scene((0, 320, wall)) if wall < FAR else scene()
            foot = int(120 + FOCAL * math.tan(math.atan(EYE / m) - PITCH))
            top = int(120 + FOCAL * math.tan(math.atan((EYE - .05) / m) - PITCH))      # 5 cm high
            d[:top] = behind[:top]
            self.assertLess(top, foot - 6)
            np.testing.assert_allclose(distances(d)[0], m, rtol=.2)

    def test_picture_without_floor_is_not_trusted(self):
        flat = np.full((240, 320), 3.) + np.linspace(1, 0, 240)[:, None]    # nearer at the top
        noise = np.random.default_rng(1).normal(5, 1, (240, 320))
        for d in (flat, noise):
            for front in (.7, INF):
                self.assertEqual(choose(*distances(d), front, INF), ("STOP", 0, "cannot judge the picture"))
            # Something close fills the view: two presses back, and only with room behind.
            self.assertEqual(set(possible(*distances(d), .3, INF, 1)), {"BL", "BR"})
            self.assertEqual(possible(*distances(d), .3, INF, 4), {})
            self.assertEqual(possible(*distances(d), .3, .4), {})

    def test_a_floor_that_leans_is_still_flat(self):
        d = scene()
        ahead, rough = distances(d + 7 * .3 * np.linspace(1, -1, 320))
        self.assertGreater(ahead.min(), 2)
        self.assertLess(rough, .05)
        ahead, rough = distances(d + 7 * 1.5 * np.linspace(1, -1, 320))     # no floor leans that much
        self.assertTrue(rough > .05 or ahead.min() < .5)

    def test_straight_on_when_open(self):
        self.assertEqual(choose(view(), .01, INF, INF), ("F", 900, "open"))

    def test_turns_to_the_open_side(self):
        self.assertEqual(choose(view(1.7, right=1.), .01, INF, INF)[0], "FL")
        self.assertEqual(choose(view(1.7, left=1.), .01, INF, INF)[0], "FR")

    def test_backs_so_that_the_nose_turns_to_the_open_side(self):
        self.assertEqual(choose(view(.5, left=1.), .01, .5, INF)[0], "BR")
        self.assertEqual(choose(view(.5, right=1.), .01, .5, INF)[0], "BL")

    def test_the_range_sensor_wins(self):
        for front in (.3, .6, .8):
            self.assertIn(choose(view(), .01, front, INF)[0], ("BL", "BR"))
            self.assertEqual(choose(view(), .01, front, .4)[0], "STOP")

    def test_a_fault_is_not_open_space(self):
        self.assertEqual(choose(view(), .01, None, INF)[0], "STOP")
        self.assertEqual(choose(view(), .01, INF, None)[0], "STOP")

    def test_nothing_learned_can_add_a_press_without_room(self):
        for favourite in ("F", "FL", "FR", "BL", "BR"):
            wish = lambda x: {a: float(a == favourite) for a in ("F", "FL", "FR", "BL", "BR")}
            for m in np.arange(.3, 3, .1):
                action, ms, _ = choose(view(m), .01, INF, .3, None, wish)
                if action != "STOP":
                    self.assertIn(action, ("F", "FL", "FR"))
                    self.assertLessEqual(room(ms), clear(view(m), action) * 1000)

    def test_not_backward_for_ever(self):
        wish = lambda x: dict(F=0, FL=0, FR=0, BL=0, BR=1)
        for lessons in (None, wish):
            self.assertEqual(choose(view(.5), .01, .5, INF, "BR", lessons, 1)[0], "BR")
            self.assertEqual(choose(view(.5), .01, .5, INF, "BR", lessons, 4), ("STOP", 0, "no room"))
            self.assertIn(choose(view(), .01, INF, INF, "BR", lessons, 4)[0], ("F", "FL", "FR"))

    def test_a_thin_leg_in_the_way_blocks(self):
        v = view()
        v[10] = .7
        self.assertLessEqual(clear(v, "F"), .7)
        self.assertNotIn("F", possible(v, .01, INF, INF))

    def test_keeps_turning_the_same_way(self):
        v = view(1.6, left=1.5)
        self.assertEqual(choose(v, .01, INF, INF)[0], "FR")
        self.assertEqual(choose(v, .01, INF, INF, "FL")[0], "FL")


if __name__ == "__main__":
    unittest.main()
