import unittest
from body import Body


class BodyTest(unittest.TestCase):
    def test_follows_a_battery_that_fades(self):
        car = lambda ms, speed: speed * max(0, ms - 100)
        body = Body(("F", ms, car(ms, .4)) for ms in (110, 150, 200, 250, 300) * 2)
        self.assertAlmostEqual(body.predict("F", 220), 48, delta=2)
        self.assertAlmostEqual(body.press_for("F", 40), 200, delta=5)
        for ms in (150, 200, 250, 300) * 4:
            body.add("F", ms, car(ms, .2))
        self.assertAlmostEqual(body.predict("F", 220), 24, delta=4)

    def test_no_guess_without_data_or_movement(self):
        body = Body([("F", 150, 0)] * 5)
        self.assertIsNone(body.predict("F", 200))
        self.assertIsNone(body.press_for("B", 30))
        self.assertIsNone(Body([("F", 300, 5)] * 4).press_for("F", 100))


if __name__ == "__main__":
    unittest.main()
