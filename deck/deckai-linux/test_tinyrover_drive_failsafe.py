"""The Drive page fails closed (Codex 12-24 review of 50d5001): SYN_DROPPED, a vanished pad, a frozen or dead input
reader, stale queued events, a frozen UI loop and no live preview each STOP the car, send no further hold and need a
fresh DOWN; a cold Drive open starts the live preview worker."""
import struct
import threading
import time
import unittest
from unittest import mock

import tinyrover_drive_build
import tinyrover_drive_input as I
import tinyrover_drive_panel as P
from test_tinyrover_drive_panel import Clock, FakeConsole

EV = struct.Struct("@llHHi")
NOW = 1000.0


def ev(kind, code, value, t=NOW):
    return EV.pack(int(t), int(round((t - int(t)) * 1e6)), kind, code, value)


def syn():
    return ev(0, 0, 0)


class Base(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.console = FakeConsole(self.clock)
        self.c = P.Controller(self.console, mono=self.clock, clock_ns=lambda: 5)
        self.inputs = P.Inputs(self.c)

    def run_for(self, seconds, step=0.01, renew=()):
        end = self.clock.t + seconds
        while self.clock.t < end:
            for name in renew:
                self.c.renew(name)
            self.c.step()
            self.clock.t += step

    def holds(self):
        return self.console.ops().count("hold")


class RawEvents(Base):
    def test_syn_dropped_mid_hold_stops_and_needs_a_fresh_down(self):
        pad = I.DrivePad()
        pad.mono[7] = True
        got = list(pad.events(7, ev(1, 103, 1) + syn(), now_mono=NOW))
        self.assertEqual(got, [{"type": "key", "code": 103, "value": 1}])
        for e in got:
            self.inputs.key(e["code"], e["value"])
        self.run_for(0.3)
        self.assertEqual(self.c.holding(), "F")
        # The kernel dropped events: blur at once, and what follows up to the next SYN_REPORT is not trusted.
        got = list(pad.events(7, ev(0, 3, 0) + ev(1, 103, 1) + syn() + ev(1, 103, 2), now_mono=NOW))
        # the DOWN inside the dropped report is skipped; the autorepeat after it passes (and is no DOWN)
        self.assertEqual(got, [{"type": "blur", "why": "syn_dropped"}, {"type": "key", "code": 103, "value": 2}])
        got = got[:1]
        P.DrivePanel.handle_input(mock.Mock(enabled=True, inputs=self.inputs), got[0])
        held = self.holds()
        self.run_for(0.5)
        self.assertIsNone(self.c.holding())
        self.assertEqual(self.c.last_stop[0], "syn_dropped")
        self.assertEqual(self.holds(), held)
        self.inputs.key(103, 2)                 # autorepeat of the key still down: not a DOWN
        self.run_for(0.3)
        self.assertEqual(self.holds(), held)
        self.inputs.key(103, 1)                 # a fresh DOWN
        self.run_for(0.2)
        self.assertEqual(self.c.holding(), "F")

    def test_stale_queued_events_are_never_acted_on(self):
        pad = I.DrivePad()
        pad.mono[7] = True
        old = NOW - 0.4
        got = list(pad.events(7, ev(1, 103, 1, old) + syn() + ev(1, 105, 1, NOW), now_mono=NOW))
        self.assertEqual(got, [{"type": "blur", "why": "stale_input"}])
        # realtime stamps (no EVIOCSCLOCKID) are judged against the wall clock
        pad.mono[8] = False
        self.assertEqual(list(pad.events(8, ev(1, 103, 1, 5000.0), now_wall=5000.05)),
                         [{"type": "key", "code": 103, "value": 1}])
        self.assertEqual(list(pad.events(8, ev(1, 103, 1, 5000.0), now_wall=5000.5)),
                         [{"type": "blur", "why": "stale_input"}])

    def test_stale_touch_events_cancel_the_finger(self):
        panel = mock.Mock()
        reader = I.InputThread(panel)
        reader.tracker, reader.touch_mono, reader.touch_map = I.HoldTracker(True, ((0, 100), (0, 100))), True, \
            (lambda x, y: (x, y))
        reader.touch_events(ev(3, 57, 1) + ev(3, 53, 50) + ev(3, 54, 50) + syn(), now_mono=NOW)
        reader.touch_events(ev(3, 53, 60, NOW - 1), now_mono=NOW)
        kinds = [c.args[0]["type"] for c in panel.handle_input.call_args_list]
        self.assertEqual(kinds, ["touch_down", "blur"])
        self.assertEqual(panel.handle_input.call_args_list[-1].args[0]["why"], "stale_input")
        reader.touch_events(ev(3, 53, 70) + syn(), now_mono=NOW)        # the finger is forgotten: no move
        self.assertEqual(len(panel.handle_input.call_args_list), 2)

    def test_pad_removed_mid_hold_blurs(self):
        pad = I.DrivePad()
        pad.devices["/dev/input/event9"] = 9
        pad.mono[9] = True
        with mock.patch.object(I.Path, "glob", return_value=[]), mock.patch.object(I.os, "close"):
            self.assertEqual(pad.refresh(), [{"type": "blur", "why": "pad_removed"}])
        self.assertEqual(pad.devices, {})
        with mock.patch.object(I.os, "read", return_value=b""), mock.patch.object(I.os, "close"):
            pad.devices["/dev/input/event9"] = 9
            self.assertEqual(list(pad.read({9})), [{"type": "blur", "why": "pad_removed"}])


class Leases(Base):
    def test_reader_frozen_after_down_stops_within_the_bound(self):
        self.c.lease("input", I.INPUT_LEASE)
        self.inputs.key(103, 1)
        self.run_for(0.3, renew=("input",))
        self.assertEqual(self.c.holding(), "F")
        frozen = self.clock.t
        held = self.holds()
        self.run_for(1.0)                                   # the reader stops renewing: frozen after the DOWN
        stops = [t for t, p in self.console.posts if "op=release" in p]
        self.assertTrue(stops)
        self.assertLess(stops[0] - frozen, I.INPUT_LEASE + 0.02)
        self.assertEqual(self.c.last_stop[0], "input_stale")
        self.assertLessEqual(self.holds() - held, 5)        # nothing after the lease ran out
        self.assertTrue(all(t < frozen + I.INPUT_LEASE + 0.01 for t, p in self.console.posts if "op=hold" in p))
        self.run_for(0.3, renew=("input",))                 # it reads again, the key is still down: nothing
        self.assertIsNone(self.c.holding())
        self.inputs.key(103, 1)                             # a fresh DOWN drives
        self.run_for(0.2, renew=("input",))
        self.assertEqual(self.c.holding(), "F")

    def test_revoked_lease_never_comes_back(self):
        self.c.lease("input", I.INPUT_LEASE)
        self.c.revoke("input")
        self.c.renew("input")
        self.inputs.key(103, 1)
        self.run_for(0.3)
        self.assertNotIn("begin", self.console.ops())

    def test_frozen_ui_loop_stops(self):
        self.c.lease("ui", P.UI_LEASE)
        self.inputs.key(103, 1)
        self.run_for(0.4, renew=("ui",))
        self.assertEqual(self.c.holding(), "F")
        self.run_for(P.UI_LEASE + 0.1)
        self.assertIsNone(self.c.holding())
        self.assertEqual(self.c.last_stop[0], "ui_stale")

    def test_no_hold_without_a_live_preview(self):
        self.c.lease("preview", P.PREVIEW_LEASE)
        self.run_for(P.PREVIEW_LEASE + 0.05)                # the preview never was live
        self.inputs.key(103, 1)
        self.run_for(0.5)
        self.assertNotIn("begin", self.console.ops())
        self.assertNotIn("hold", self.console.ops())
        self.assertEqual(self.c.last_stop[0], "preview_stale")

    def test_preview_live_rule(self):
        good = {"meta": {"status": "live", "frame_age_ms": 120}, "age": 0.2, "pixels": b"x"}
        self.assertTrue(P.preview_live(good))
        for bad in ({"missing": True}, {"loading": True}, None,
                    dict(good, age=1.0), dict(good, meta={"status": "stale", "frame_age_ms": 120}),
                    dict(good, meta={"status": "live", "frame_age_ms": 900}),
                    dict(good, meta={"status": "live", "frame_age_ms": None}),
                    dict(good, meta={"status": "live", "frame_age_ms": 100, "ended": True})):
            self.assertFalse(P.preview_live(bad), bad)


class ReaderThread(unittest.TestCase):
    def panel(self):
        clock = Clock()
        console = FakeConsole(clock)
        controller = P.Controller(console, mono=time.monotonic, clock_ns=lambda: 5)
        return mock.Mock(controller=controller), controller

    def test_reader_exception_and_exit_fail_closed(self):
        panel, controller = self.panel()
        reader = I.InputThread(panel)
        with mock.patch.object(I, "DrivePad", side_effect=RuntimeError("boom")):
            reader.start()
            reader.thread.join(2)
        whys = [c.args[0].get("why") for c in panel.handle_input.call_args_list]
        self.assertEqual(whys, ["input_error", "input_exit"])
        self.assertEqual(controller.leases["input"][0], float("-inf"))

    def test_reader_that_ends_normally_still_revokes(self):
        panel, controller = self.panel()
        reader = I.InputThread(panel)
        fake = mock.Mock()
        fake.refresh.return_value, fake.fds.return_value, fake.read.return_value = [], [], []
        with mock.patch.object(I, "DrivePad", return_value=fake), mock.patch.object(I.Touch, "open", return_value=None):
            reader.start()
            time.sleep(0.1)
            self.assertNotEqual(controller.leases["input"][0], float("-inf"))
            reader.stop()
        self.assertEqual(controller.leases["input"][0], float("-inf"))
        self.assertEqual(panel.handle_input.call_args_list[-1].args[0]["why"], "input_exit")


class ColdOpen(unittest.TestCase):
    def test_cold_drive_open_starts_the_live_worker_and_drives_only_on_a_live_picture(self):
        clock = Clock()
        console = FakeConsole(clock)
        feeder = mock.Mock(live={"missing": True})
        with mock.patch.object(tinyrover_drive_build, "MANUAL_DRIVE", True), \
                mock.patch("tinyrover_observe.ObservePanel", return_value=feeder) as made:
            panel = P.DrivePanel("/home", console=console, preview=None, read_input=False)
        try:
            made.assert_called_once()
            feeder.show.assert_called_once()                # the worker is started (Observe's Starter), not just read
            panel.poll(time.monotonic())
            panel.handle_input({"type": "key", "code": 103, "value": 1})
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                panel.poll(time.monotonic())
                time.sleep(0.02)
            self.assertNotIn("hold", console.ops())         # no live picture: no hold
            self.assertNotIn("begin", console.ops())
            self.assertEqual(panel.controller.last_stop[0], "preview_stale")
            panel.handle_input({"type": "key", "code": 103, "value": 0})
            feeder.live = {"meta": {"status": "live", "frame_age_ms": 100}, "age": 0.1, "pixels": b""}
            for _ in range(8):                              # the page sees the live picture first
                panel.poll(time.monotonic())
                time.sleep(0.02)
            panel.handle_input({"type": "key", "code": 103, "value": 1})
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and "hold" not in console.ops():
                panel.poll(time.monotonic())
                time.sleep(0.02)
            self.assertIn("hold", console.ops())
        finally:
            panel.close()
        feeder.leave.assert_called_once()


if __name__ == "__main__":
    unittest.main()
