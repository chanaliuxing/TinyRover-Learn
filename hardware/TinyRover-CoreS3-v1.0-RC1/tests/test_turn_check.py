"""Turn training against the real Gate and a simulated steering car. Loopback only."""
import asyncio
import contextlib
import math
import random
import time

import test_mac_controls as fixture
from real_gate import RealRover
from drive_steps import solid, DriveSteps, least, plan, room
from turn_check import LEFT, TurnCheck


class TurnCheckTest(fixture.DriveFixture):
    dual, hello_extra = True, dict(step=300)

    async def check(self, front=1000, rear=800, speed=.55, dead_ms=100, radius=(420, 520), steer=1,
                    wall=4, state_ms=50, surprise=None, steps=None, jump=200, bump=None, open_ahead=False, wild_rear=False, held=False, step_in=None, stall=None, halt=None, status=2, early=None, stray=False, shaky=False, shaky_front=False, floor=False, thing=0, reach=9999, shake=False, make=None):
        """A flat wall ahead, `wall` degrees off square. Speed in mm/ms after dead_ms."""
        rover = RealRover(self, one_way=.004)
        car = dict(x=0., y=0., turn=0., number=0, start=0, end=0, pressed=None, seen=[], held=0, moved=0, far=0., back=0., most=0.)
        tilt, dice = math.radians(wall), random.Random(7)

        def ranges():
            c = math.cos(car["turn"] + tilt)
            gap = (front + 100) * math.cos(tilt) - (car["x"] * math.cos(tilt) - car["y"] * math.sin(tilt))
            shown = gap / c - 100
            if surprise and rover.g.number() >= surprise:
                shown += jump
            return round(shown), round(rear + car["x"])

        async def physics():
            last = time.monotonic()
            while True:
                await asyncio.sleep(.004)
                now, a = time.monotonic(), rover.g.active().decode()
                if rover.g.number() != car["number"]:
                    car.update(number=rover.g.number(), start=rover.ms(), end=rover.ms())
                f, r = ranges()
                rover.g.range(-1 if open_ahead else f, r, rover.ms())
                if a == "STOP":
                    car["pressed"] = None
                else:
                    if not car["pressed"]:
                        car["seen"].append(a)
                    car["pressed"] = car["pressed"] or now
                    if halt == a and now - car["pressed"] > .1:
                        rover.g.halt(rover.ms())
                    car["end"] = rover.ms()
                    car["held"] = (now - car["pressed"]) * 1000 if a not in "LR" else 0
                    if (now - car["pressed"]) * 1000 > dead_ms and a[0] in "FB":
                        d = speed * (now - last) * 1000 * (1 if a[0] == "F" else -1)
                        car["moved"] += abs(d)
                        if len(a) == 2:
                            car["turn"] += steer * abs(d) * LEFT[a] / radius[a[1] == "R"]
                        car["x"] += d * math.cos(car["turn"])
                        car["y"] += d * math.sin(car["turn"])
                        car["far"], car["back"] = max(car["far"], car["x"]), min(car["back"], car["x"])
                        car["most"] = max(car["most"], abs(car["turn"]))
                last = now

        def a_stop():
            return rover.g.active() == b"STOP"

        async def telemetry():
            sent, turn, past = rover.ms(), 0., []
            while True:
                ms = rover.ms()
                rate = math.degrees(car["turn"] - turn) / max(1, ms - sent) * 1000
                turn = car["turn"]
                rate += 40 * bool(shake and rover.g.active() in (b"L", b"R"))
                # Every 15 ms like the rover, whose rows carry all samples since the last one.
                imu = [[t, 0, 1, 0, 0, rate, 0] for t in (*range(sent, ms - 1, 15), ms - 1)]
                sent = ms
                f, r = ranges()
                if stall and car["held"] > stall:     # the link delivers, but late
                    old = [x for x in past if ms - x[0] >= 600]
                    ms, f, r = old[-1] if old else (ms, f, r)
                else:
                    past.append((ms, f, r))
                f = -1 if open_ahead else 380 if step_in and car["held"] > step_in else f
                r -= 300 if wild_rear and int(ms / 50) % 3 == 0 else 0
                f += 60 * (int(ms / 50) % 2) * bool(shaky_front and rover.g.number() and not car["held"])
                if shaky:           # something real, but the readings jump by 300 mm
                    r += 300 * (int(ms / 50) % 2)
                r = r if r < reach else -1
                if stray:           # rare, scattered echoes with nothing there
                    r = {0: 170, 4: 355, 7: 240}.get(int(ms / 50) % 11, -1)
                if floor and r > 400 or floor and r < 0:     # as recorded: the floor answers, the wall is far
                    r = dice.choice((-1, *range(190, 371, 9), *range(190, 371, 9))) if f < 850 else -1      # none further from the wall
                    r = -1 if dice.random() < .2 else r
                if shake and car["seen"] and car["seen"][-1] in "LR" and rover.ms() - car["start"] < 900:
                    r = 208 + dice.randint(-6, 6)     # and the range behind is not free after all
                if thing and car["far"] > 100:        # someone steps in behind after it went forward
                    r = round(thing + car["x"] - car["far"] + dice.randint(-6, 6))
                await self.emit(type="state", seq=0, capture_us=0, arm=rover.g.arm(),
                                mode=rover.g.mode().decode(), active=rover.g.active().decode(),
                                id=car["number"], imu_ok=1, hit=0, tilt=0, front=[f, ms], rear=[r, ms],
                                sonar=[-1, 0], front_status=0 if f > 0 else status, rear_status=11 if r > 0 else 4, ms=ms, imu=imu, why=rover.g.why().decode(),
                                hit_ms=int(bool(bump and rover.g.number() >= bump and a_stop())), tilt_ms=0,
                                start=car["start"], end=car["end"], battery=[90, 3900], charging=0, vbus=0)
                await asyncio.sleep(state_ms / 1000)

        jobs = [asyncio.create_task(x()) for x in (rover.receive, rover.apply, rover.safety, physics, telemetry)]
        jobs.append(asyncio.create_task(self.s.watchdog()))
        try:
            await asyncio.sleep(.6)
            args = self.client.port, self.s.args.data, lambda x: None
            tool = make(car, ranges, *args) if make else DriveSteps(plan(steps), *args) if steps else TurnCheck(*args)
            if early:       # someone presses STOP while the tool is still getting ready
                asyncio.get_running_loop().call_later(early, lambda: rover.g.halt(rover.ms()))
            result = await asyncio.to_thread(tool.run, True)
            await asyncio.sleep(.3)
            self.assertEqual(rover.g.active(), b"STOP")
            if not held:
                self.assertNotIn("HOLD", rover.ops)
            return result, car
        finally:
            for j in jobs:
                j.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.gather(*jobs, return_exceptions=True)

    async def learns(self, **car_is):
        result, car = await self.check(**car_is)
        self.assertTrue(result["ok"], result)
        self.assertLess(car["far"], 450)
        self.assertGreater(car["back"], -90)
        self.assertLess(math.degrees(car["most"]), 32)
        return result

    async def test_learns_turns_and_radius(self):
        result = await self.learns(state_ms=210)        # the rover's own slow rate
        for a, mm in dict(FL=420, BL=420, FR=520, BR=520).items():
            self.assertAlmostEqual(result["radius_mm"][a], mm, delta=.15 * mm, msg=result)

    async def test_weak_battery(self):
        await self.learns(speed=.25)

    async def test_tight_steering(self):
        await self.learns(radius=(300, 300), wall=-6)

    async def test_reversed_steering_stops_at_once(self):
        result, _ = await self.check(steer=-1)
        self.assertEqual(result["why"], "turned the wrong way")

    async def test_no_steering(self):
        result, car = await self.check(steer=0)
        self.assertIn(result["why"], ("no turn: check the steering, or charge the drive battery",
                                      "not enough room ahead"))
        self.assertLess(car["far"], 450)

    async def test_something_moves_in_front(self):
        for first in (4, 5, 6):         # whichever way it happens to be going
            result, _ = await self.check(surprise=first)
            self.assertEqual(result.get("why"), "the front range disagrees: did something move in front?")

    async def test_needs_room(self):
        for space in (dict(front=700), dict(rear=250)):
            result, car = await self.check(**space)
            self.assertFalse(result["ok"])
            self.assertEqual(car["moved"], 0, result)

    async def test_drives_the_chosen_steps(self):
        result, car = await self.check(steps=["F:200", "FL:250", "B:200"])
        self.assertTrue(result["ok"], result)
        self.assertEqual([s["action"] for s in result["steps"]], ["F", "FL", "B"])
        self.assertGreater(car["far"], 60)

    async def test_chosen_steps_stop_without_room(self):
        result, car = await self.check(front=700, steps=["F:300"] * 4)
        self.assertIn("mm ahead", result["why"])
        self.assertLess(car["far"], 260)
        result, car = await self.check(rear=420, steps=["B:200"])
        self.assertFalse(result["ok"])
        self.assertEqual(car["moved"], 0)

    async def test_chosen_steps_stop_at_a_surprise(self):
        result, _ = await self.check(steps=["F:200", "F:200", "F:200"], surprise=2)
        self.assertIn("disagrees", result["why"])
        self.assertLessEqual(len(result["steps"]), 2)

    async def test_chosen_steps_stop_when_something_comes_close(self):
        result, _ = await self.check(front=1400, steps=["F:200", "FL:200", "F:200"], surprise=2, jump=-500)
        self.assertIn("disagrees", result["why"])
        self.assertEqual(len(result["steps"]), 2)

    async def test_chosen_steps_stop_after_a_bump_that_has_faded(self):
        result, _ = await self.check(steps=["F:200", "F:200"], bump=1)
        self.assertEqual(result["why"], "impact or tilt during the last step")

    async def test_open_room_allows_backward_only(self):
        result, car = await self.check(rear=900, open_ahead=True, steps=["B:150", "BL:250"])
        self.assertTrue(result["ok"], result)
        self.assertLess(car["back"], -60)
        result, car = await self.check(open_ahead=True, steps=["F:200"])
        self.assertIn("refuses short steps", result["why"])
        self.assertEqual(car["moved"], 0)

    async def test_backward_believes_the_nearest_rear_reading(self):
        result, car = await self.check(rear=800, open_ahead=True, wild_rear=True, steps=["B:250"])
        self.assertIn("mm behind", result["why"])
        self.assertEqual(car["moved"], 0)

    async def test_held_turn(self):
        result, car = await self.check(front=1700, radius=(900, 900), steps=["F:100", "FL:900"], held=True)
        self.assertTrue(result["ok"], result)
        self.assertGreater(result["steps"][-1]["yaw_deg"], 15)
        self.assertEqual(car["seen"], ["F", "L", "FL"])
        self.assertLess(abs(result["steps"][-1]["driven_ms"] - 900), 100)

    async def test_held_turn_needs_room_and_watches_it(self):
        result, car = await self.check(front=1000, steps=["FL:900"], held=True)
        self.assertIn("needs", result["why"])
        self.assertEqual(car["moved"], 0)
        result, car = await self.check(front=1700, steps=["FL:900"], held=True, step_in=250)
        self.assertIn("close or old", result["why"])
        self.assertLess(car["held"], 750)
        result, car = await self.check(front=2000, radius=(900, 900), steps=["FL:900"], held=True, stall=250)
        self.assertIn("close or old", result["why"])       # old ranges are not believed
        self.assertLess(car["held"], 750)
        result, car = await self.check(front=2000, steps=["FL:900"], held=True, halt="L")
        self.assertIn("intervened", result["why"])
        self.assertEqual((car["seen"], car["moved"]), (["L"], 0))
        result, car = await self.check(rear=1000, steps=["BL:900"], held=True)
        self.assertIn("needs", result["why"])
        self.assertEqual(car["moved"], 0)

    async def test_held_press_drives_in_the_open(self):
        result, car = await self.check(open_ahead=True, radius=(900, 900), steps=["F:600"], held=True)
        self.assertTrue(result["ok"], result)
        self.assertGreater(car["far"], 150)
        self.assertEqual(car["seen"], ["F"])

    async def test_stop_while_getting_ready_is_final(self):
        for steps in (["F:200"], ["F:600"]):
            result, car = await self.check(front=2000, steps=steps, held=True, early=1.2)
            self.assertIn("intervened", result["why"])
            self.assertEqual(car["moved"], 0)

    async def test_held_press_does_not_trust_a_faulty_sensor(self):
        for status in (-1, 0, 5):
            result, car = await self.check(open_ahead=True, status=status, steps=["F:600"], held=True)
            self.assertIn("needs", result["why"])
            self.assertEqual(car["moved"], 0)

    async def test_held_press_backward_tells_stray_echoes_from_a_box(self):
        result, car = await self.check(open_ahead=True, stray=True, steps=["B:600"], held=True)
        self.assertTrue(result["ok"], result)
        self.assertLess(car["back"], -150)
        result, car = await self.check(open_ahead=True, rear=500, steps=["B:600"], held=True)
        self.assertIn("needs", result["why"])
        self.assertEqual(car["moved"], 0)

    async def test_held_press_backward_sees_a_wall_as_it_nears_it(self):
        for ms in (80, 210):            # the wall comes into the sensor's reach on the way
            result, car = await self.check(open_ahead=True, rear=900, reach=880, state_ms=ms, steps=["B:900"], held=True)
            self.assertIn("close or old", result["why"])
            self.assertLess(result["steps"][-1]["driven_ms"], 860)

    async def test_held_press_backward_refuses_a_shaky_object(self):
        result, car = await self.check(open_ahead=True, rear=400, shaky=True, steps=["B:600"], held=True)
        self.assertIn("needs", result["why"])
        self.assertEqual(car["moved"], 0)

    async def test_long_press_backward_lets_go_once_it_moves(self):
        for dead in (1200, 300):        # weak and strong
            result, car = await self.check(front=1200, stray=True, dead_ms=dead, radius=(1500, 1500), steps=["BR:1600"], held=True)
            self.assertTrue(result["ok"], result)
            self.assertTrue(dead < result["steps"][-1]["driven_ms"] < dead + 400, result)
            self.assertTrue(-350 < car["back"] < -60, car["back"])

    async def test_long_press_backward_lets_go_on_a_turn_alone(self):
        # The nose swings toward a slanted wall: the range barely changes while it drives.
        result, car = await self.check(front=1200, wall=-35, stray=True, dead_ms=300, radius=(900, 900), steps=["BR:1600"], held=True)
        self.assertTrue(result["ok"], result)
        self.assertLess(result["steps"][-1]["driven_ms"], 650)

    async def test_long_press_backward_needs_the_front_range_and_an_empty_rear(self):
        result, car = await self.check(open_ahead=True, stray=True, steps=["B:1600"], held=True)
        self.assertIn("at most 1 s", result["why"])
        self.assertEqual(car["moved"], 0)
        result, car = await self.check(front=1200, rear=1500, steps=["B:1600"], held=True)
        self.assertIn("needs", result["why"])
        self.assertEqual(car["moved"], 0)

    async def test_held_turn_the_wrong_way_is_not_ok(self):
        result, _ = await self.check(front=2000, radius=(900, 900), steer=-1, steps=["FL:800"], held=True)
        self.assertIn("wrong way", result["why"])

    async def test_held_press_cut_short_is_still_measured(self):
        result, _ = await self.check(front=1700, radius=(900, 900), steps=["FL:900"], held=True, step_in=300)
        self.assertIn("close or old", result["why"])
        self.assertEqual(len(result["steps"]), 1)

    def test_a_thing_is_told_from_the_floor(self):
        dice = random.Random(3)
        floor = [[dice.randint(190, 370) for _ in range(5)] for _ in range(500)]
        self.assertLess(sum(map(solid, floor)), 25)
        for gone in (0, 15, 40):        # standing, or coming nearer by this much each reading
            self.assertTrue(all(solid([400 - gone * i + dice.randint(-8, 8) for i in range(5)]) for _ in range(200)))
        self.assertTrue(solid([-1, -1, 300, 140, 120]))
        self.assertFalse(solid([300, 300, -1, 300, 300]))

    def test_room_covers_what_was_measured(self):
        for ms, went, after in ((599, 170, 124), (906, 676, 450)):
            self.assertGreater(room(ms), went + 100)
            self.assertGreater(least(ms, 300), after + 100)
        self.assertGreater(room(900), 1400)

    def test_plan_rejects_anything_else(self):
        for bad in (["L:200"], ["FL:1001"], ["F:1600"], ["BR:1601"], ["FL:900", "F:100"], ["F:20"], ["F"], ["F:200"] * 5, [], ["STOP:100"]):
            with self.assertRaises(ValueError):
                plan(bad)


if __name__ == "__main__":
    fixture.unittest.main()
