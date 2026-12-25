"""tinyrover_drive_panel: the input state machine, the sender's rules and the default build (docs/tinyrover-manual-drive.md)."""
import ast
from pathlib import Path
import unittest
from unittest import mock

import tinyrover_drive_build
import tinyrover_drive_panel as P

HERE = Path(__file__).resolve().parent


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class FakeConsole:
    """The station's console as the panel sees it: /state, and /bench + /input posts that are recorded."""

    def __init__(self, clock):
        self.clock = clock
        self.posts = []
        self.answer = {}         # op -> (status, text)
        self.frame = {"type": "frame", "fresh": "fresh", "mode": "WEB_BENCH", "session": 7, "arm": 3, "seq": 1}
        self.camera = "live"
        self.fail_state = False

    def state(self):
        if self.fail_state:
            raise OSError("down")
        return {"frame": dict(self.frame), "camera": self.camera}

    def post(self, path):
        self.posts.append((self.clock(), path))
        op = "stop" if path.startswith("/input") else path.split("op=")[1].split("&")[0]
        return self.answer.get(op, (200, "ok"))

    def ops(self):
        return ["stop" if p.startswith("/input") else p.split("op=")[1].split("&")[0] for _t, p in self.posts]


class ControllerTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.console = FakeConsole(self.clock)
        self.talk = False
        self.c = P.Controller(self.console, talk_busy=lambda: self.talk, mono=self.clock, clock_ns=lambda: 5)
        self.inputs = P.Inputs(self.c)

    def run_for(self, seconds, step=0.01):
        end = self.clock.t + seconds
        while self.clock.t < end:
            self.c.step()
            self.clock.t += step

    def test_actions_for_held_directions(self):
        self.assertEqual(P.action_of({"UP"}), "F")
        self.assertEqual(P.action_of({"UP", "LEFT"}), "FL")
        self.assertEqual(P.action_of({"UP", "RIGHT"}), "FR")
        self.assertEqual(P.action_of({"DOWN", "LEFT"}), "BL")
        self.assertEqual(P.action_of({"DOWN", "RIGHT"}), "BR")
        self.assertIsNone(P.action_of({"UP", "DOWN"}))
        self.assertIsNone(P.action_of({"LEFT", "RIGHT"}))
        self.assertIsNone(P.action_of(set()))

    def test_hold_keeps_sending_then_release_stops_once(self):
        self.inputs.key(103, 1)
        self.run_for(1.0)
        ops = self.console.ops()
        self.assertEqual(ops[0], "begin")
        self.assertGreaterEqual(ops.count("hold"), 15)          # one every HOLD_EVERY for a second
        gaps = [b[0] - a[0] for a, b in zip(self.console.posts[1:], self.console.posts[2:])]
        self.assertLess(max(gaps), P.STALL_S)
        self.assertIn("a=F", self.console.posts[0][1])
        self.inputs.key(103, 2)                                  # autorepeat: still held, nothing changes
        self.assertEqual(self.c.want, "F")
        self.inputs.key(103, 0)
        n = len(self.console.posts)
        self.c.step()
        self.assertEqual(self.console.ops()[n:], ["release"])  # the station sends REL + STOP for it
        self.run_for(1.0)
        self.assertEqual(len(self.console.posts), n + 1, "nothing after the release")

    def test_diagonal_is_a_new_gesture(self):
        self.inputs.key(103, 1)
        self.run_for(0.2)
        first = self.c.gesture["token"]
        self.inputs.key(105, 1)
        self.run_for(0.2)
        self.assertEqual(self.c.holding(), "FL")
        self.assertNotEqual(self.c.gesture["token"], first)
        ops = self.console.ops()
        self.assertEqual(ops.count("begin"), 2)
        self.assertEqual(ops.count("release"), 1)
        self.assertLess(ops.index("release"), len(ops) - 1 - ops[::-1].index("begin"))

    def test_no_auto_resume_after_a_release_with_a_key_still_held(self):
        self.inputs.key(103, 1)
        self.inputs.key(105, 1)
        self.run_for(0.2)
        self.inputs.key(105, 0)                     # UP is still held
        self.run_for(1.0)
        self.assertIsNone(self.c.want)
        self.assertIsNone(self.c.holding())
        self.assertEqual(self.console.ops().count("begin"), 1)    # FL only; never F by itself after it
        self.inputs.key(105, 1)                     # a new down event: FL again
        self.run_for(0.1)
        self.assertEqual(self.c.holding(), "FL")

    def test_hat_dpad(self):
        self.inputs.hat(P.HAT_Y, -1)
        self.inputs.hat(P.HAT_X, 1)
        self.run_for(0.1)
        self.assertEqual(self.c.holding(), "FR")
        self.inputs.hat(P.HAT_X, 0)
        self.run_for(0.1)
        self.assertIsNone(self.c.holding())
        self.assertEqual(self.c.last_stop[0], "released")

    def test_opposites_stop(self):
        self.inputs.key(106, 1)
        self.run_for(0.1)
        self.inputs.key(105, 1)
        self.run_for(0.1)
        self.assertIsNone(self.c.holding())
        self.assertEqual(self.c.last_stop[0], "opposite")

    def test_touch(self):
        self.inputs.touch_down(P.cell_at(P.PAD_X + 5, P.PAD_Y + 5))
        self.run_for(0.1)
        self.assertEqual(self.c.holding(), "FL")
        self.inputs.touch_move(P.cell_at(P.PAD_X + 5, P.PAD_Y + 6))   # same cell: still held
        self.run_for(0.1)
        self.assertEqual(self.c.holding(), "FL")
        self.inputs.touch_move(P.cell_at(P.PAD_X + 200, P.PAD_Y + 5))
        self.run_for(0.1)
        self.assertIsNone(self.c.holding())
        self.inputs.touch_down("STOP")
        self.run_for(0.1)
        self.assertEqual(self.c.last_stop[0], "button")
        self.assertIsNone(P.cell_at(10, 10))

    def stops_on(self, trigger, why):
        self.inputs.key(108, 1)
        self.run_for(0.2)
        self.assertEqual(self.c.holding(), "B")
        n, t = len(self.console.posts), self.clock.t
        trigger()
        self.run_for(0.6)
        self.assertIsNone(self.c.holding())
        self.assertTrue(self.c.last_stop[0].startswith(why), self.c.last_stop)
        self.assertLess(self.c.last_stop[1] - t, P.STATE_STALE + 0.02, why)
        after = [p for at, p in self.console.posts[n:] if at > self.c.last_stop[1]]
        self.assertFalse([p for p in after if "op=hold" in p or "op=begin" in p], why)
        self.assertNotIn("begin", self.console.ops()[n:], why)

    def test_stop_triggers(self):
        cases = [
            (lambda: self.inputs.clear("cancel"), "cancel"),
            (lambda: self.inputs.clear("blur"), "blur"),
            (lambda: self.inputs.clear("exit"), "exit"),
            (lambda: setattr(self, "talk", True), "talk"),
            (lambda: setattr(self.console, "camera", "stalled"), "stale_frame"),
            (lambda: self.console.frame.update(fresh="expired"), "stale_frame"),
            (lambda: setattr(self.console, "fail_state", True), "link"),
            (lambda: self.console.frame.update(session=8), "session"),
            (lambda: self.console.frame.update(arm=4), "arm"),
            (lambda: self.console.answer.update(hold=(409, "front_close")), "refused:front_close"),
        ]
        for trigger, why in cases:
            with self.subTest(why=why):
                self.setUp()
                self.stops_on(trigger, why)

    def test_a_late_hold_is_never_sent(self):
        self.inputs.key(106, 1)
        self.run_for(0.2)
        n = len(self.console.posts)
        self.clock.t += P.STALL_S + 0.05            # the sender was stuck
        self.c.step()
        self.assertEqual(self.console.ops()[n:], [])
        self.assertEqual(self.c.last_stop[0], "stalled")
        self.c.step()
        self.assertEqual(self.console.ops()[n:], ["release"])
        self.run_for(0.5)
        self.assertEqual(self.console.ops()[n:], ["release"])

    def test_press_waits_briefly_then_is_dropped(self):
        self.console.frame.update(mode="LOCK")
        self.inputs.key(103, 1)
        self.run_for(P.BEGIN_WINDOW + 0.1)
        self.assertNotIn("begin", self.console.ops())
        self.assertEqual(self.c.last_stop[0], "not_ready")
        self.console.frame.update(mode="WEB_BENCH")
        self.run_for(0.5)
        self.assertNotIn("begin", self.console.ops(), "a dropped press does not come back")

    def test_not_ready_begin_retried_inside_the_window_only(self):
        self.console.answer["begin"] = (409, "arm_changed")
        self.inputs.key(103, 1)
        self.run_for(0.1)
        self.console.answer.pop("begin")
        self.run_for(0.1)
        self.assertEqual(self.c.holding(), "F")
        self.assertGreater(self.console.ops().count("begin"), 1)

    def test_refused_begin_stops(self):
        self.console.answer["begin"] = (409, "rear_no_echo")
        self.inputs.key(108, 1)
        self.run_for(0.3)
        self.assertEqual(self.console.ops().count("begin"), 1)
        self.assertEqual(self.c.last_stop[0], "refused:rear_no_echo")

    def test_cooldown_busy_is_never_a_delayed_start(self):
        """Codex 12-24 rule 5: "cooling" (the station) or "busy" (the CoreS3) is shown, not waited out; a key still
        held does not start later; only a new press does."""
        for word in ("cooling", "busy"):
            with self.subTest(word):
                self.setUp()
                self.console.answer["begin"] = (409, word)
                self.inputs.key(103, 1)
                self.run_for(0.2)
                self.console.answer.pop("begin")
                self.run_for(0.6)
                self.assertEqual(self.console.ops().count("begin"), 1)
                self.assertNotIn("hold", self.console.ops())
                self.assertEqual(self.c.last_stop[0], "busy")
                self.assertNotIn("stop", self.console.ops())        # nothing moved: no extra STOP (new arm)
                self.inputs.key(103, 0)
                self.inputs.key(103, 1)
                self.run_for(0.2)
                self.assertEqual(self.c.holding(), "F")

    def test_talk_refuses_presses(self):
        self.talk = True
        self.inputs.key(103, 1)
        self.run_for(0.3)
        self.assertNotIn("begin", self.console.ops())

    def test_every_hold_carries_its_own_time(self):
        self.inputs.key(103, 1)
        self.run_for(0.2)
        self.assertTrue(all("&t=5" in p for _t, p in self.console.posts if "op=hold" in p or "op=begin" in p))

    def test_sender_exit_sends_stop(self):
        import threading
        stopped = threading.Event()
        stopped.set()
        self.c.run(stopped)
        self.assertEqual(self.console.ops(), ["stop"])


class PanelTest(unittest.TestCase):
    def test_default_build_is_off_and_never_sends(self):
        self.assertIs(tinyrover_drive_build.MANUAL_DRIVE, False)
        self.assertIs(tinyrover_drive_build.MODEL_DRIVE, False)
        self.assertEqual(P.available(), (False, "manual_drive_off"))
        console = mock.Mock()
        panel = P.DrivePanel("/nonexistent", console=console, preview=None)
        for event in ({"type": "touch_down", "x": P.PAD_X + 5, "y": P.PAD_Y + 5}, {"type": "key", "code": 103, "value": 1},
                      {"type": "abs", "code": 17, "value": -1}, {"type": "touch_up"}, {"type": "blur"}):
            panel.handle_input(event)
        panel.poll(1.0)
        panel.close()
        self.assertIsNone(panel.thread)
        self.assertEqual(console.mock_calls, [])
        drawn = []
        panel.draw(lambda *a: drawn.append(a[2]), lambda *a: None, lambda k: k, len,
                   {"muted": b"", "ink": b"", "red": b"", "green": b"", "soft": b""})
        self.assertIn(P.STRINGS["drive_off"]["en"], drawn)

    def test_manual_build_panel_routes_events(self):
        clock = Clock()
        console = FakeConsole(clock)
        with mock.patch.object(tinyrover_drive_build, "MANUAL_DRIVE", True):
            panel = P.DrivePanel("/nonexistent", console=console, preview=None, mono=clock, start=False)
        self.assertTrue(panel.enabled)
        self.assertTrue(panel.handle_input({"type": "touch_down", "x": P.PAD_X + P.CELL + 5, "y": P.PAD_Y + 5}))
        self.assertEqual(panel.controller.want, "F")
        self.assertTrue(panel.handle_input({"type": "touch_up"}))
        self.assertIsNone(panel.controller.want)
        self.assertFalse(panel.handle_input({"type": "touch_down", "x": 5, "y": 5}))
        panel.handle_input({"type": "key", "code": 544, "value": 1})
        self.assertEqual(panel.controller.want, "F")
        panel.handle_input({"type": "blur"})
        self.assertIsNone(panel.controller.want)
        self.assertEqual(len(panel.controls()), 10)

    def test_strings_have_both_languages(self):
        for key, text in P.STRINGS.items():
            self.assertEqual(set(text), {"zh", "en"}, key)
            text["zh"].encode("gb2312")         # the Home's caption fonts


class NoModelPathTest(unittest.TestCase):
    """A model's output must never reach the command path: nothing that predicts may import or call the sender."""

    def test_only_inputs_call_press(self):
        tree = ast.parse((HERE / "tinyrover_drive_panel.py").read_text(encoding="utf-8"))
        callers = set()
        for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
            for node in ast.walk(cls):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "press":
                    callers.add(cls.name)
        self.assertEqual(callers, {"Inputs"})
        source = (HERE / "tinyrover_drive_panel.py").read_text(encoding="utf-8")
        for word in ("predict", "infer", "donkey", "shadow", "tinyrover_live.read(", "model"):
            if word == "model":
                self.assertNotIn("import model", source)
                continue
            self.assertNotIn(word, source.replace("tinyrover_live.read(folder)", ""), word)

    def test_no_model_module_reaches_the_drive_or_bench(self):
        """The modules that run or read a model (live judgement, shadow, learn, pipeline) never import the sender, post
        a hold, a MOVE or an AUTO; and no Deck module ever asks the station for --allow-drive."""
        for name in ("tinyrover_live.py", "tinyrover_shadow_diag.py", "tinyrover_shadow_order.py", "tinyrover_learn.py",
                     "tinyrover_pipeline.py", "tinyrover_drive_capture.py", "tinyrover_still.py"):
            text = (HERE / name).read_text(encoding="utf-8")
            for word in ("tinyrover_drive_panel", "/bench", "a=AUTO", "a=MOVE", "op=hold", "op=begin"):
                self.assertNotIn(word, text, (name, word))
        for path in HERE.glob("*.py"):
            if not path.name.startswith("test_"):
                text = path.read_text(encoding="utf-8", errors="replace")
                self.assertNotIn('"--allow-drive",', text, path.name)      # never an argument we pass
        import tinyrover_station as S
        with mock.patch.object(S, "runtime", return_value=(Path("/py"), Path("/host"))), \
                mock.patch.object(S, "bind_address", return_value="192.168.1.2"):
            for manual in (False, True):
                argv = S.station_command(Path("/store"), {}, "192.168.1.2", manual=manual)
                self.assertIn("--no-remote-drive", argv)
                self.assertNotIn("--allow-drive", argv)
                self.assertNotIn("--shadow", argv)
                self.assertNotIn("--teacher", argv)
                self.assertEqual("--manual-hold" in argv, manual)
            self.assertNotIn("--manual-hold", S.station_command(Path("/store"), {}, "192.168.1.2"))  # default build


class HoldTrackerTest(unittest.TestCase):
    """The touchscreen as down / move / up from raw multitouch evdev (the Deck's FTS3528 is MT type B)."""

    def feed(self, tracker, *events):
        out = []
        for kind, code, value in events:
            out += tracker.feed(kind, code, value)
        return out

    def test_down_move_up(self):
        t = P.HoldTracker(True, ((0, 1000), (0, 2000)))
        self.assertEqual(self.feed(t, (3, 57, 5), (3, 53, 500), (3, 54, 1000), (0, 0, 0)), [("down", 0.5, 0.5)])
        self.assertEqual(self.feed(t, (3, 53, 600), (0, 0, 0)), [("move", 0.6, 0.5)])
        self.assertEqual(self.feed(t, (3, 57, -1), (0, 0, 0)), [("up",)])
        self.assertEqual(self.feed(t, (3, 53, 700), (0, 0, 0)), [])

    def test_second_finger_and_dropped_cancel(self):
        t = P.HoldTracker(True, ((0, 1000), (0, 1000)))
        self.feed(t, (3, 57, 1), (3, 53, 10), (3, 54, 10), (0, 0, 0))
        self.assertEqual(self.feed(t, (3, 47, 1), (3, 57, 2), (0, 0, 0)), [("cancel",)])
        t = P.HoldTracker(True, ((0, 1000), (0, 1000)))
        self.feed(t, (3, 57, 1), (3, 53, 10), (3, 54, 10), (0, 0, 0))
        self.assertEqual(self.feed(t, (0, 3, 0)), [("cancel",)])
        self.assertEqual(self.feed(t, (3, 53, 20), (0, 0, 0)), [])

    def test_single_touch_device(self):
        t = P.HoldTracker(False, ((0, 100), (0, 100)))
        self.assertEqual(self.feed(t, (1, 330, 1), (3, 0, 25), (3, 1, 75), (0, 0, 0)), [("down", 0.25, 0.75)])
        self.assertEqual(self.feed(t, (1, 330, 0), (0, 0, 0)), [("up",)])

    def test_panel_takes_touch_events_to_stop(self):
        clock = Clock()
        console = FakeConsole(clock)
        with mock.patch.object(tinyrover_drive_build, "MANUAL_DRIVE", True):
            panel = P.DrivePanel("/nonexistent", console=console, preview=None, mono=clock, start=False)
        panel.handle_input({"type": "touch_down", "x": P.PAD_X + 5, "y": P.PAD_Y + 5})
        self.assertEqual(panel.controller.want, "FL")
        panel.handle_input({"type": "touch_cancel"})
        self.assertIsNone(panel.controller.want)
        self.assertEqual(panel.controller.last_stop[0], "cancel")


if __name__ == "__main__":
    unittest.main()
