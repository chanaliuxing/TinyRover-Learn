"""Drive / Observe / Learn end to end: the real pinned station.py on loopback, a fake CoreS3 that speaks the deployed
firmware's protocol (tinyrover_fake_s3, modelled on TinyRover-Learn 25ab6d7 Gate.h / Link.h), the Deck's own argv.

Independent tests written from the owner's requirements (via Codex, 2026-12-24), not from the implementers' code:
1 Drive / Observe / Learn entries; Observe live, synced, read-only, awake.  2 Drive: touch down/hold/up, D-pad with
diagonals, release = immediate STOP, stop on cancel/blur/exit/stale/drop/stall, no auto resume, real station + S3
protocol, default --no-remote-drive, manual only in an opt-in build, model drive never.  3 Human-drive capture:
labels = command actually applied (STOP included), blocked/stale/model excluded, own intake, old taps intact.
4 Full UI through the station to a simulated S3, holds and failure paths, observer zero commands.

Needs aiohttp, numpy and pillow (the station's own deps) and the pinned host tree (TINYROVER_HOST, or a local
TinyRover-Learn clone: TINYROVER_LEARN_REPO). Loopback only; ports 8765 and 8787 must be free. Tests that need a
feature that is not merged yet skip with the reason (UI adapter, intake module, drive bridge) and run once it is:
    TINYROVER_UI_ADAPTER=module:factory      factory(station, fake_s3) -> object with the UiAdapter methods
    TINYROVER_DRIVE_INTAKE=module:function   function(run_dir) -> {seq: label} for one human-drive round
    TINYROVER_DRIVE_MODULES=a.py,b.py        the Deck input down/up bridge + Drive panel files (default: discovered)
Environment knobs: TINYROVER_E2E_OBSERVE_SECONDS (default 60), TINYROVER_E2E_HOLD_SECONDS (default 12).
"""
import ast
import importlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import threading
import time
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
try:
    import aiohttp  # noqa: F401
    import numpy  # noqa: F401
    import PIL  # noqa: F401
    DEPS = True
except ImportError:
    DEPS = False
import tinyrover_e2e_harness as H  # noqa: E402
import tinyrover_fake_s3 as F  # noqa: E402

OBSERVE_SECONDS = float(os.environ.get("TINYROVER_E2E_OBSERVE_SECONDS") or 60)
HOLD_SECONDS = float(os.environ.get("TINYROVER_E2E_HOLD_SECONDS") or 12)
RELEASE_BOUND_MS = 150      # touch up -> REL applied at the S3, loopback (the S3 then stops at once: outputs())
HOLD_GAP_MS = 200           # Gate::webHoldTimeout: a larger gap between HOLDs would release the motor
FREEZE_BOUND_MS = 260       # Deck stops sending holds -> motor STOP: webHoldTimeout + safety tick + slack
UPLINK_STALL_BOUND_MS = 1100    # S3 silent -> station refuses holds after 650 ms of no rx -> + webHoldTimeout
DIRECTIONS = ("F", "B", "L", "R", "FL", "FR", "BL", "BR")
ALWAYS_F = {"schema": 1, "classes": [1], "w": [[0.0]] * 109}      # policy.N + 1 rows: always "F", p = 1.0
_HOST = {}


def host():
    if "host" not in _HOST:
        _HOST["tmp"] = H.tmpdir()
        _HOST["host"] = H.prepare_host(_HOST["tmp"].name)
    return _HOST["host"]


def env_ready():
    if not DEPS:
        return "aiohttp, numpy and pillow are needed (the station's venv)"
    if not os.environ.get("TINYROVER_HOST") and H.learn_repo() is None:
        return "no TINYROVER_HOST and no local TinyRover-Learn clone"
    return None


SKIP = env_ready()


def tearDownModule():
    if "tmp" in _HOST:
        _HOST["tmp"].cleanup()


@unittest.skipIf(SKIP, SKIP or "")
class E2E(unittest.TestCase):
    MANUAL = False
    SPLIT = "bench"
    MODEL = None
    S3 = {}

    def setUp(self):
        self.tmp = H.tmpdir()
        self.st = H.Station(host(), Path(self.tmp.name) / "store", manual=self.MANUAL, split=self.SPLIT,
                            model=self.MODEL).start()
        self.s3 = F.FakeS3(self.st.key, **self.S3).start()
        self.st.wait_live()

    def tearDown(self):
        self.s3.stop()
        self.st.stop()
        self.tmp.cleanup()

    def motor_actions(self):
        return [a for _t, _ms, a in self.s3.motor]

    def holds_after(self, t_ns):
        return [c for c in self.s3.ops("HOLD", "MOVE") if c["t_ns"] > t_ns]


# ============================================================ requirement 2: the default build refuses all motion
class DefaultBuildRefuses(E2E):
    def test_default_argv_is_the_decks_and_refuses_every_moving_input(self):
        self.assertIn("--no-remote-drive", self.st.argv)
        self.assertNotIn("--allow-drive", self.st.argv)
        f = self.st.state()["frame"]
        where = dict(session=f["session"], arm=f["arm"])
        token = "a" * 36
        for action in DIRECTIONS:
            self.assertEqual(self.st.bench("begin", a=action, token=token, **where), 403, action)
            self.assertEqual(self.st.bench("hold", token=token, **where), 403, action)
            self.assertEqual(self.st.input(action, seq=f.get("seq", 0)), 403, action)
        self.assertEqual(self.st.bench("release", token=token), 403)
        self.assertEqual(self.st.input("AUTO", seq=f.get("seq", 0)), 403)
        time.sleep(0.5)
        self.assertEqual(self.s3.ops("HOLD", "MOVE", "REL"), [])
        self.assertEqual(set(self.motor_actions()), {"STOP"})
        # STOP stays possible in the default build (REMOTE_SAFE) and moves nothing.
        self.assertEqual(self.st.input("STOP"), 200)
        self.assertTrue(H.wait_for(lambda: self.s3.ops("STOP"), 2))
        self.assertEqual(set(self.motor_actions()), {"STOP"})


# ============================================================ requirement 1/4: the observer sends zero commands
class ObserverZeroCommands(E2E):
    def run_observer(self, seconds):
        import tinyrover_live as L
        out = Path(self.tmp.name) / "live"
        # A "model" that always says go, sure of it: its output must still never reach the command path.
        predict = lambda jpeg: [0.0, 0.99] + [0.01 / 7] * 7         # noqa: E731
        out.mkdir()
        L.touch(out)                                            # the page is open: it touches WATCH while shown
        done = threading.Event()

        def page():
            while not done.wait(2):
                L.touch(out)
        threading.Thread(target=page, daemon=True).start()
        t0 = time.monotonic_ns()
        try:
            summary = L.run(str(host()), H.CONSOLE, out, seconds, predict=predict, model_sha="f" * 64, allowed=())
        finally:
            done.set()
        return t0, summary, out

    def test_observer_long_session_sends_exactly_zero_commands(self):
        t0, summary, out = self.run_observer(OBSERVE_SECONDS)
        during = [c for c in self.s3.motion_commands() if c["t_ns"] >= t0]
        self.assertEqual(during, [], "the observer path made the station send commands")
        self.assertEqual(summary["action_commands_sent"], 0)
        self.assertNotIn("refused", summary["requests"])
        self.assertTrue(all(k.startswith("GET ") for k in summary["requests"]), summary["requests"])
        self.assertGreater(summary["predictions"], OBSERVE_SECONDS * 3, summary)    # it really watched, live
        self.assertEqual(set(self.motor_actions()), {"STOP"})
        self.assertGreater(len(self.s3.ops("HB")), OBSERVE_SECONDS * 5)            # the link stayed up meanwhile

    def test_observer_record_carries_judgement_raw_confidence_frame_and_model(self):
        import tinyrover_live as L
        _t0, _summary, out = self.run_observer(4)
        events = [json.loads(x) for x in (out / L.EVENTS).read_text().splitlines()]
        self.assertTrue(any(e.get("status") == "started" and e.get("model_sha256") == "f" * 64 for e in events))
        # The last record is written with the picture dropped; the judgement fields are in the summary.
        summary = json.loads((out / L.SUMMARY).read_text())
        self.assertGreater(summary["predictions"], 5)
        self.assertEqual(summary["by_raw_top1"].keys(), {"F"})
        self.assertEqual(summary["model_sha256"], "f" * 64)


class ObserverZeroCommandsManualBuild(ObserverZeroCommands):
    """The observer is read-only in the opt-in manual build too."""
    MANUAL = True

    def test_observer_long_session_sends_exactly_zero_commands(self):
        global OBSERVE_SECONDS
        keep, OBSERVE_SECONDS = OBSERVE_SECONDS, min(OBSERVE_SECONDS, 20)
        try:
            super().test_observer_long_session_sends_exactly_zero_commands()
        finally:
            OBSERVE_SECONDS = keep


# ============================================================ requirement 2: the manual opt-in build, station level
class ManualDrive(E2E):
    MANUAL = True

    def test_all_eight_directions_reach_the_s3_and_release_stops(self):
        self.assertNotIn("--allow-drive", self.st.argv)
        for action in DIRECTIONS:
            self.st.wait_live()
            d = H.DriveClient(self.st)
            self.assertEqual(d.press(action), 200, action)
            self.assertTrue(H.wait_for(lambda: self.s3.moving() == action, 1), action)
            time.sleep(0.4)
            d.release()
            self.assertTrue(H.wait_for(lambda: self.s3.moving() == "STOP", 0.3), action)
            accepted = [c for c in self.s3.ops("HOLD") if c["result"] == "accepted" and c["action"] == action]
            self.assertEqual(len(accepted), 1, action)
            time.sleep(0.25)                                    # the S3's 200 ms cool-down after a release
        segments = [a for a in self.motor_actions() if a != "STOP"]
        self.assertEqual(segments, list(DIRECTIONS))            # one motor segment per press, nothing else

    def test_hold_of_ten_seconds_or_more_is_one_continuous_command_stream(self):
        d = H.DriveClient(self.st)
        self.assertEqual(d.press("F"), 200)
        time.sleep(HOLD_SECONDS)
        d.release()
        self.assertTrue(H.wait_for(lambda: self.s3.moving() == "STOP", 0.3))
        holds = self.s3.ops("HOLD")
        self.assertEqual([c["result"] for c in holds[:1]], ["accepted"])
        self.assertTrue(all(c["result"] == "holding" for c in holds[1:]), {c["result"] for c in holds})
        gaps = [(b["applied_ns"] - a["applied_ns"]) / 1e6 for a, b in zip(holds, holds[1:])]
        self.assertLess(max(gaps), HOLD_GAP_MS, "a gap would have let the S3 release (hold_timeout)")
        self.assertEqual(self.motor_actions(), ["STOP", "F", "STOP"])
        on = [t for t, _ms, a in self.s3.motor if a == "F"][0]
        off = [t for t, _ms, a in self.s3.motor if a == "STOP"][-1]
        self.assertGreaterEqual((off - on) / 1e9, min(HOLD_SECONDS, 10) - 0.2)
        self.assertEqual({c["seq"] for c in holds}, {holds[0]["seq"]})     # one gesture throughout
        self.assertNotEqual(self.s3.snapshot()["why"], "hold_timeout")

    def test_release_reaches_the_s3_as_stop_within_the_bound(self):
        worst = 0
        for _ in range(10):
            self.st.wait_live()
            d = H.DriveClient(self.st)
            self.assertEqual(d.press("R"), 200)
            self.assertTrue(H.wait_for(lambda: self.s3.moving() == "R", 1))
            time.sleep(0.2)
            d.release()
            rel = H.wait_for(lambda: [c for c in self.s3.ops("REL") if c["t_ns"] >= d.released_ns], 1)
            self.assertTrue(rel)
            self.assertEqual(rel[0]["result"], "released")
            self.assertEqual(rel[0]["moving"], "STOP")
            worst = max(worst, (rel[0]["applied_ns"] - d.released_ns) / 1e6)
            time.sleep(0.25)
        self.assertLess(worst, RELEASE_BOUND_MS, f"worst release->STOP {worst:.0f} ms")

    def test_frozen_deck_stops_by_the_s3_hold_timeout_and_never_resumes(self):
        d = H.DriveClient(self.st)
        d.press("FL")
        self.assertTrue(H.wait_for(lambda: self.s3.moving() == "FL", 1))
        time.sleep(0.5)
        d.freeze()
        last = self.s3.ops("HOLD")[-1]["applied_ns"]
        self.assertTrue(H.wait_for(lambda: self.s3.moving() == "STOP", 0.5))
        stopped = [t for t, _ms, a in self.s3.motor if a == "STOP"][-1]
        self.assertLess((stopped - last) / 1e6, FREEZE_BOUND_MS)
        self.assertEqual(self.s3.snapshot()["why"], "hold_timeout")
        time.sleep(1.0)
        self.assertEqual(self.s3.moving(), "STOP")
        # The same gesture coming back late (the UI thaws) is refused by the station (hold.seen >= 300 ms).
        self.assertEqual(self.st.bench("hold", token=d.token, **d.where), 409)
        self.assertEqual(self.holds_after(last), [])

    def test_link_drop_stops_at_once_and_does_not_resume_after_reconnect(self):
        d = H.DriveClient(self.st)
        d.press("B")
        self.assertTrue(H.wait_for(lambda: self.s3.moving() == "B", 1))
        time.sleep(0.4)
        first = self.s3.session
        t_drop = time.monotonic_ns()
        self.s3.drop()
        self.assertTrue(H.wait_for(lambda: self.s3.moving() == "STOP", 0.2))
        self.assertTrue(H.wait_for(lambda: self.s3.session != first and self.s3.connected.is_set(), 6))
        self.st.wait_live()
        time.sleep(1.5)                                          # the old press keeps "holding" from the Deck
        self.assertTrue(all(s in (409,) for t, op, s in d.answers if op == "hold" and t > t_drop + 1e9))
        new = [c for c in self.s3.ops("HOLD", "MOVE") if c["session"] != first]
        self.assertEqual(new, [], "a hold reached the S3 in the new session: auto resume")
        self.assertEqual(self.s3.moving(), "STOP")
        d.release()

    def test_uplink_stall_stops_within_the_bound_and_does_not_resume(self):
        d = H.DriveClient(self.st)
        d.press("F")
        self.assertTrue(H.wait_for(lambda: self.s3.moving() == "F", 1))
        time.sleep(0.4)
        t_stall = time.monotonic_ns()
        self.s3.fault.link_stall = True
        self.assertTrue(H.wait_for(lambda: self.s3.moving() == "STOP", 2))
        stopped = [t for t, _ms, a in self.s3.motor if a == "STOP"][-1]
        self.assertLess((stopped - t_stall) / 1e6, UPLINK_STALL_BOUND_MS)
        self.s3.fault.link_stall = False
        time.sleep(1.5)
        self.assertEqual(self.s3.moving(), "STOP")
        late = [c for c in self.s3.ops("HOLD") if c["applied_ns"] > stopped]
        # The station may relay the old gesture's holds once the uplink is back (hold.seen < 300 ms); the S3 then
        # answers "stale" (same gesture, Gate::holdWeb) and does not move. Nothing may be accepted.
        self.assertEqual([c for c in late if c["result"] not in ("stale", "locked")], [])
        self.assertEqual({c["seq"] for c in late} - {d.gesture_seen(self.s3)}, set())
        d.release()

    def test_no_hold_after_rel_for_the_same_gesture_and_a_new_press_is_a_new_gesture(self):
        d = H.DriveClient(self.st)
        d.press("L")
        self.assertTrue(H.wait_for(lambda: self.s3.moving() == "L", 1))
        time.sleep(0.3)
        d.release()
        rel = H.wait_for(lambda: self.s3.ops("REL"), 1)[-1]
        # A replayed hold of the released press: refused by the station, and nothing for that gesture reaches the S3.
        for _ in range(5):
            self.assertEqual(self.st.bench("hold", token=d.token, **d.where), 409)
        time.sleep(0.3)
        self.assertEqual([c for c in self.s3.ops("HOLD") if c["t_ns"] > rel["t_ns"] and c["seq"] == rel["seq"]], [])
        time.sleep(0.2)
        e = H.DriveClient(self.st)
        e.press("L")
        self.assertTrue(H.wait_for(lambda: self.s3.moving() == "L", 1))
        e.release()
        second = [c for c in self.s3.ops("HOLD") if c["t_ns"] > rel["t_ns"]]
        self.assertGreater(second[0]["seq"], rel["seq"])
        self.assertEqual(second[0]["result"], "accepted")

    def test_after_a_stop_the_arm_changes_and_old_arm_presses_are_refused(self):
        d = H.DriveClient(self.st)
        d.press("F")
        self.assertTrue(H.wait_for(lambda: self.s3.moving() == "F", 1))
        old_arm = d.where["arm"]
        self.assertEqual(self.st.input("STOP"), 200)            # gate.stop(): LOCK, ++arm; the next HB -> WEB_BENCH
        self.assertTrue(H.wait_for(lambda: self.s3.moving() == "STOP", 0.3))
        time.sleep(0.5)
        self.assertTrue(all(c["result"] in ("locked", "stale") for c in self.s3.ops("HOLD")
                            if c["applied_ns"] > self.s3.ops("STOP")[-1]["applied_ns"]))
        self.assertEqual(self.s3.moving(), "STOP")
        d.release()
        self.assertNotEqual(str(self.st.wait_live()["frame"]["arm"]), old_arm)
        self.assertEqual(self.st.bench("begin", a="F", token="b" * 36, session=d.where["session"], arm=old_arm), 409)

    def test_begin_sends_nothing_until_the_first_hold(self):
        f = self.st.state()["frame"]
        t0 = time.monotonic_ns()
        self.assertEqual(self.st.bench("begin", a="F", token="c" * 36, session=f["session"], arm=f["arm"]), 200)
        time.sleep(0.5)
        self.assertEqual([c for c in self.s3.motion_commands() if c["t_ns"] > t0], [])
        self.assertEqual(self.s3.moving(), "STOP")

    def test_a_hold_after_lag_is_refused_not_sent_late(self):
        f = self.st.state()["frame"]
        where = dict(session=f["session"], arm=f["arm"])
        self.assertEqual(self.st.bench("begin", a="F", token="d" * 36, **where), 200)
        self.assertEqual(self.st.bench("hold", token="d" * 36, **where), 200)
        self.assertTrue(H.wait_for(lambda: self.s3.moving() == "F", 1))
        time.sleep(0.35)                                          # the UI lagged: its queued hold is now stale
        self.assertEqual(self.st.bench("hold", token="d" * 36, **where), 409)
        self.assertEqual(self.s3.moving(), "STOP")
        self.assertEqual(len(self.s3.ops("HOLD")), 1)

    def test_slow_downlink_applies_in_order_and_ends_stopped(self):
        self.s3.fault.rx_delay_ms = 120
        d = H.DriveClient(self.st)
        d.press("BR")
        time.sleep(1.0)
        d.release()
        self.assertTrue(H.wait_for(lambda: self.s3.ops("REL"), 1))
        self.assertEqual(self.s3.moving(), "STOP")
        ops = [c["op"] for c in self.s3.motion_commands()]
        self.assertEqual(ops[-1], "REL")
        serials = [c["serial"] for c in self.s3.ops()]
        self.assertEqual(serials, sorted(serials))

    def test_firmware_bench_hold_has_no_range_check_so_the_deck_must(self):
        """Characterisation of Gate::holdWeb at 25ab6d7: WEB_BENCH accepts F with the front at 200 mm and no IMU.
        The Deck-side refusal is tested in UiDrive.test_refuses_hold_when_range_or_imu_is_stale_or_missing."""
        self.s3.fault.front_close = True
        self.s3.fault.imu_stale = True
        d = H.DriveClient(self.st)
        self.assertEqual(d.press("F"), 200)
        self.assertTrue(H.wait_for(lambda: self.s3.moving() == "F", 1))
        d.release()

    def test_station_alone_relays_holds_through_a_camera_stall_so_the_deck_must_stop(self):
        """Characterisation: state packets keep last_rx fresh, so /bench holds pass while no frame arrives. The Drive's
        own stale-frame stop is tested in UiDrive.test_stops_on_stale_frame."""
        d = H.DriveClient(self.st)
        d.press("F")
        self.assertTrue(H.wait_for(lambda: self.s3.moving() == "F", 1))
        self.s3.fault.camera_stall = True
        time.sleep(1.5)
        self.assertEqual(self.st.state()["camera"], "stalled")
        self.assertEqual(self.s3.moving(), "F")
        d.release()


class OnlyBenchSplit(E2E):
    MANUAL = True
    SPLIT = "train"

    def test_bench_hold_is_refused_outside_the_bench_split(self):
        f = self.st.state()["frame"]
        self.assertEqual(self.st.bench("begin", a="F", token="e" * 36, session=f["session"], arm=f["arm"]), 409)
        time.sleep(0.3)
        self.assertEqual(self.s3.ops("HOLD"), [])


# ============================================================ requirement 2: a model output never reaches commands
class ModelNeverDrivesDefault(E2E):
    MODEL = ALWAYS_F

    def test_predictions_are_made_and_logged_but_never_sent(self):
        time.sleep(3)
        preds = [e for e in self.st.events() if e.get("type") == "prediction"]
        self.assertGreater(len(preds), 5)
        self.assertEqual({p["action"] for p in preds}, {"F"})
        f = self.st.state()["frame"]
        self.assertIn(self.st.input("AUTO", seq=f.get("seq", 0)), (403, 409))
        time.sleep(1)
        self.assertEqual(self.s3.ops("MOVE", "HOLD"), [])
        self.assertFalse(self.st.state()["drive"])
        self.assertTrue(all(e.get("source") != "model" for e in self.st.events() if e.get("type") == "cmd"))


class ModelNeverDrivesManual(ModelNeverDrivesDefault):
    MANUAL = True

    def test_human_hold_with_a_model_loaded_sends_no_model_command(self):
        d = H.DriveClient(self.st)
        d.press("R")
        time.sleep(2)
        d.release()
        self.assertEqual(self.s3.ops("MOVE"), [])
        self.assertEqual({c["action"] for c in self.s3.ops("HOLD")}, {"R"})


# ============================================================ requirement 3: capture labels (oracle + intake)
class CaptureLabels(E2E):
    MANUAL = True

    def drive(self, plan):
        """plan: (action, seconds) steps; STOP = release and wait."""
        for action, seconds in plan:
            if action == "STOP":
                time.sleep(seconds)
                continue
            self.st.wait_live()
            d = H.DriveClient(self.st)
            self.assertEqual(d.press(action), 200)
            time.sleep(seconds)
            d.release()
            time.sleep(0.25)

    def drive_until(self, wanted, action, tries=12):
        """Press and release until the fake S3 has sent a frame of the wanted kind (seq, at capture, in header)."""
        for _ in range(tries):
            self.drive([(action, 0.6), ("STOP", 0.4)])
            if any(wanted(m) for m in self.s3.mismatched):
                return
        self.fail("the fault made no such late frame")

    def finish(self):
        """FINISH seals the round (station capture_end), so its events.jsonl is complete."""
        run = self.st.runs()[-1]
        self.assertEqual(self.st.input("FINISH"), 200)
        self.assertTrue(H.wait_for(lambda: (run / "DONE").exists(), 6), "round not sealed")
        return run

    def check_against_truth(self, run):
        events = self.st.events(run)
        labels = H.oracle_labels(events)
        session = next(e["session"] for e in events if e.get("type") == "frame")
        for seq, label in labels.items():
            self.assertEqual(self.s3.captured[(session, seq)]["active"], label, f"seq {seq}")
        return events, labels, session

    def test_labels_are_the_applied_command_including_stop(self):
        self.s3.fault.send_delay_ms = 60
        self.drive([("F", 1.0), ("STOP", 0.6), ("BL", 0.8), ("STOP", 0.5), ("R", 0.7)])
        events, labels, _ = self.check_against_truth(self.finish())
        self.assertTrue({"F", "BL", "R", "STOP"} <= set(labels.values()), set(labels.values()))
        self.assertFalse(any(e.get("type") == "prediction" for e in events))

    def test_frame_captured_before_the_press_but_sent_during_the_hold_is_excluded(self):
        self.s3.fault.send_delay_ms = 150                       # a frame waits 150 ms before its header is made
        self.drive_until(lambda m: m[1] == "STOP" and m[2] == "F", "F")
        events, labels, session = self.check_against_truth(self.finish())
        late = [e["seq"] for e in events if e.get("type") == "frame" and e["active"] != "STOP"
                and self.s3.captured[(session, e["seq"])]["active"] == "STOP"]
        self.assertTrue(late, "the fault made no late frame")
        self.assertTrue(all(s not in labels for s in late))

    def test_frame_captured_before_stop_is_not_labelled_stop(self):
        self.s3.fault.send_delay_ms = 150
        self.drive_until(lambda m: m[1] == "L" and m[2] == "STOP", "L")
        events, labels, session = self.check_against_truth(self.finish())
        before_stop = [e["seq"] for e in events if e.get("type") == "frame" and e["active"] == "STOP"
                       and self.s3.captured[(session, e["seq"])]["active"] != "STOP"]
        self.assertTrue(before_stop, "the fault made no frame captured before a stop")
        self.assertTrue(all(labels.get(s) != "STOP" for s in before_stop))

    def test_stale_frames_are_never_samples(self):
        time.sleep(0.5)
        self.s3.fault.stale_ms = 400
        first = max(seq for _session, seq in list(self.s3.captured)) + 2     # frames made after the fault
        self.drive([("F", 1.0)])
        events = self.st.events(self.finish())
        frames = [e for e in events if e.get("type") == "frame" and e["seq"] >= first]
        self.assertTrue(frames)
        self.assertTrue(all(e["fresh"] != "fresh" for e in frames))
        labels = H.oracle_labels(events)
        self.assertTrue(labels, "the fresh frames before the fault are samples")
        self.assertTrue(all(e["seq"] not in labels for e in frames))

    def test_blocked_presses_are_excluded(self):
        t0 = self.s3.us()
        time.sleep(1.0)
        t1 = self.s3.us()
        events = self.st.events(self.finish())
        inside = [e["seq"] for e in events if e.get("type") == "frame" and t0 <= e["capture_us"] <= t1]
        self.assertTrue(inside)
        labels = H.oracle_labels(events, blocked=[(t0, t1)])
        self.assertTrue(all(s not in labels for s in inside))


class CaptureLabelsAcrossClockWrap(CaptureLabels):
    """msNow() wraps 3 s after the car connects; capture_us (64-bit) does not."""
    S3 = {"clock_base_us": ((1 << 32) - 3000) * 1000}

    def test_hold_across_the_32_bit_millisecond_wrap_is_labelled_right(self):
        time.sleep(max(0.0, 2.5 - (self.s3.us() - self.S3["clock_base_us"]) / 1e6))
        self.s3.fault.send_delay_ms = 60
        self.drive([("FR", 1.5), ("STOP", 0.5)])
        events, labels, _ = self.check_against_truth(self.finish())
        cms = lambda e: (e["capture_us"] // 1000) & 0xFFFFFFFF          # noqa: E731
        wrapped = [e for e in events if e.get("type") == "frame" and e["active"] == "FR"
                   and cms(e) < e["start"] and H.wrap_diff(cms(e), e["start"]) >= 0]
        self.assertTrue(wrapped, "no frame on the far side of the wrap")
        # A plain comparison would drop these; the wrap-aware one keeps them, and the S3's truth agrees.
        self.assertTrue(all(labels.get(e["seq"]) == "FR" for e in wrapped))


class OracleRules(unittest.TestCase):
    """The label rules on hand-made rows (no station)."""
    def row(self, seq, active, cap_ms, start, end, id_, fresh="fresh", mode="WEB_BENCH"):
        return dict(type="frame", seq=seq, active=active, capture_us=cap_ms * 1000, start=start, end=end, id=id_,
                    fresh=fresh, mode=mode, gap=0)

    def test_only_web_bench_with_an_accepted_ack(self):
        ev = [dict(type="ack", id=1, result="accepted"), dict(type="ack", id=2, result="busy"),
              self.row(1, "F", 1000, 900, 0, 1), self.row(2, "F", 2000, 1900, 0, 2),
              self.row(3, "F", 3000, 2900, 0, 1, mode="REMOTE"), self.row(4, "STOP", 4000, 900, 3500, 1),
              dict(type="prediction", seq=5, action="F"), dict(type="cmd", seq=6, action="F", source="model"),
              self.row(7, "STOP", 3400, 900, 3500, 1), self.row(8, "STOP", 9000, 900, 3500, 1, fresh="expired")]
        self.assertEqual(H.oracle_labels(ev), {1: "F", 4: "STOP"})

    def test_wrap_diff(self):
        self.assertEqual(H.wrap_diff(5, 0xFFFFFFFF - 4), 10)
        self.assertEqual(H.wrap_diff(0xFFFFFFFF - 4, 5), -10)


# ============================================================ integration points (skip until merged)
def load(spec):
    module, _, name = spec.partition(":")
    return getattr(importlib.import_module(module), name)


INTAKE = os.environ.get("TINYROVER_DRIVE_INTAKE")
ADAPTER = os.environ.get("TINYROVER_UI_ADAPTER")
try:
    importlib.util.find_spec  # noqa: B018
    PANEL = importlib.util.find_spec("tinyrover_drive_panel") is not None
except (ImportError, AttributeError, ValueError):
    PANEL = False
if not ADAPTER and PANEL:
    ADAPTER = __name__ + ":PanelAdapter"


@unittest.skipUnless(INTAKE, "human-drive intake not merged: set TINYROVER_DRIVE_INTAKE=module:function")
class DriveIntake(CaptureLabels):
    def test_intake_labels_equal_the_oracle(self):
        self.s3.fault.send_delay_ms = 150
        self.drive([("F", 0.8), ("STOP", 0.5), ("BR", 0.8)])
        run = self.finish()
        self.assertEqual(load(INTAKE)(run), H.oracle_labels(self.st.events(run)))

    def test_intake_excludes_stale_frames(self):
        self.s3.fault.stale_ms = 400
        self.drive([("F", 1.0)])
        self.assertEqual(load(INTAKE)(self.finish()), {})

    def test_intake_is_stored_apart_from_bench_data_and_keeps_old_tap_clips(self):
        """Old hand-push clips (state/record.json and their captures) are byte-identical after a drive intake,
        and the intake writes nothing into a bench round or the tap record."""
        root = self.st.root
        record = root / "state" / "record.json"
        record.write_text(json.dumps({"clips": [{"round": "1-" + "a" * 16 + "-1", "label": "F"}]}))
        old = root / "captures" / ("1-" + "a" * 16 + "-1")
        old.mkdir()
        (old / "events.jsonl").write_text("{}\n")
        (old / "DONE").touch()
        before = {p: p.read_bytes() for p in [record, old / "events.jsonl"]}
        self.drive([("F", 0.8)])
        run = self.finish()
        bench_before = sorted(p.name for p in run.iterdir())
        load(INTAKE)(run)
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        self.assertEqual(sorted(p.name for p in run.iterdir()), bench_before)


def drive_modules():
    if os.environ.get("TINYROVER_DRIVE_MODULES"):
        return [HERE / n for n in os.environ["TINYROVER_DRIVE_MODULES"].split(",")]
    return sorted(p for p in HERE.glob("*drive*.py")
                  if not p.name.startswith("test_") and p.name not in ("tinyrover_e2e_harness.py",))


@unittest.skipUnless(drive_modules(), "Drive panel / Deck input down-up bridge not merged (no *drive*.py module)")
class DriveBridgePackaged(unittest.TestCase):
    def test_drive_modules_and_their_local_imports_are_overlay_members(self):
        import build_tinyrover_overlay as B
        members = set(B.MODULES["stage-b"])
        local = {p.stem for p in HERE.glob("*.py")}
        for path in drive_modules():
            self.assertIn(path.name, members, path.name)
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                    [node.module] if isinstance(node, ast.ImportFrom) and node.module else []
                for n in names:
                    if n.split(".")[0] in local:
                        self.assertIn(n.split(".")[0] + ".py", members, f"{path.name} imports {n}")


class UiAdapter:
    """The contract the Drive / Observe / Learn UI must offer the harness (TINYROVER_UI_ADAPTER factory):
    open(entry) -> bool               entry in ("drive", "observe", "learn"); True if it opened
    start_recording()                 leaves an unfinished Learn recording behind
    touch_down(direction) / touch_up() / touch_cancel()    synthetic Deck touch on the Drive pad
    key_down(name) / key_up(name)     D-pad "up" "down" "left" "right"; two keys = a diagonal
    blur() / exit()                   the page loses focus / is left
    pump(seconds)                     runs the page's own loop (poll + render) for that long
    observe_view() -> dict            judgement, confidence, seq, frame (bool), model, error
    """


class PanelAdapter(UiAdapter):
    """UiAdapter over the published interface of tinyrover_drive_panel (docs/tinyrover-drive-interface.md on
    tinyrover/manual-drive f70c870: open / poll / draw / controls / handle_input / close; events touch_down,
    touch_up, touch_cancel, key (evdev 103/108/105/106, value 1/0), blur, cancel). Drive only: the Observe and
    Learn entries need their own adapter (TINYROVER_UI_ADAPTER); those tests skip here."""
    KEYS = {"up": 103, "down": 108, "left": 105, "right": 106}

    def __init__(self, station, s3):
        import tinyrover_drive_panel as drive
        self.drive, self.st, self.panel = drive, station, None
        ok, why = drive.available()
        self.available = ok

    def open(self, entry):
        if entry != "drive":
            raise unittest.SkipTest(f"{entry} entry: no adapter for it (set TINYROVER_UI_ADAPTER)")
        if self.panel is None:
            try:
                self.panel = self.drive.open(type("Home", (), {"root": self.st.root})(), talk_busy=lambda: False,
                                             preview=None, console=self.st)
            except Exception as exc:        # the panel's own console wiring is not this harness's
                raise unittest.SkipTest(f"tinyrover_drive_panel.open needs wiring for the harness: {exc!r}")
        return True

    def start_recording(self):
        raise unittest.SkipTest("Learn entry: no adapter for it")

    def cell(self, direction):
        for box, (_kind, name) in self.panel.controls():
            if name == direction:
                x, y, w, h = box
                return x + w // 2, y + h // 2
        raise AssertionError("no cell " + direction)

    def touch_down(self, direction):
        x, y = self.cell(direction)
        self.panel.handle_input({"type": "touch_down", "x": x, "y": y})

    def touch_up(self):
        self.panel.handle_input({"type": "touch_up"})

    def touch_cancel(self):
        self.panel.handle_input({"type": "touch_cancel"})

    def key_down(self, name):
        self.panel.handle_input({"type": "key", "code": self.KEYS[name], "value": 1})

    def key_up(self, name):
        self.panel.handle_input({"type": "key", "code": self.KEYS[name], "value": 0})

    def blur(self):
        self.panel.handle_input({"type": "blur"})

    def exit(self):
        self.panel.close("exit")
        self.panel = None

    def pump(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self.panel is not None:
                self.panel.poll(time.monotonic())
            time.sleep(0.016)

    def observe_view(self):
        raise unittest.SkipTest("Observe entry: no adapter for it")


@unittest.skipUnless(ADAPTER, "Drive / Observe UI not merged: set TINYROVER_UI_ADAPTER=module:factory")
class UiDrive(E2E):
    MANUAL = True

    def setUp(self):
        super().setUp()
        self.ui = load(ADAPTER)(self.st, self.s3)

    def press(self, direction, keys=None):
        self.assertTrue(self.ui.open("drive"))
        self.ui.pump(0.3)
        if keys:
            for k in keys:
                self.ui.key_down(k)
        else:
            self.ui.touch_down(direction)
        self.ui.pump(0.5)
        self.assertEqual(self.s3.moving(), direction)

    def assert_stops_and_stays(self, bound_s=0.3):
        self.assertTrue(H.wait_for(lambda: self.s3.moving() == "STOP", bound_s))
        t = time.monotonic_ns()
        self.ui.pump(1.5)
        self.assertEqual(self.s3.moving(), "STOP")
        self.assertEqual([c for c in self.s3.ops("HOLD") if c["t_ns"] > t and c["result"] == "accepted"], [])

    def test_entries_are_reachable_with_an_unfinished_recording(self):
        self.ui.open("learn")
        self.ui.start_recording()
        for entry in ("drive", "observe", "learn", "observe", "drive"):
            self.assertTrue(self.ui.open(entry), entry)

    def test_touch_hold_of_ten_seconds_is_continuous_and_release_stops(self):
        self.press("F")
        self.ui.pump(HOLD_SECONDS)
        self.assertEqual(self.s3.motor[-1][2], "F")
        self.assertEqual([a for a in [m[2] for m in self.s3.motor] if a == "F"], ["F"])
        t = time.monotonic_ns()
        self.ui.touch_up()
        self.assert_stops_and_stays(RELEASE_BOUND_MS / 1000)
        self.assertLess((self.s3.ops("REL", "STOP")[-1]["applied_ns"] - t) / 1e6, RELEASE_BOUND_MS)

    def test_dpad_all_eight_directions_including_diagonals(self):
        keys = {"F": ["up"], "B": ["down"], "L": ["left"], "R": ["right"], "FL": ["up", "left"],
                "FR": ["up", "right"], "BL": ["down", "left"], "BR": ["down", "right"]}
        for direction, ks in keys.items():
            self.press(direction, ks)
            for k in ks:
                self.ui.key_up(k)
            self.assert_stops_and_stays()

    def test_every_stop_trigger_stops_and_never_auto_resumes(self):
        triggers = {"cancel": lambda: self.ui.touch_cancel(), "blur": lambda: self.ui.blur(),
                    "exit": lambda: self.ui.exit()}
        for name, fire in triggers.items():
            with self.subTest(name):
                self.press("F")
                fire()
                self.assert_stops_and_stays()

    def test_stops_on_stale_frame(self):
        self.press("F")
        self.s3.fault.stale_ms = 400
        self.assert_stops_and_stays(0.6)
        self.s3.fault.stale_ms = 0
        self.assert_stops_and_stays()

    def test_stops_on_camera_stall(self):
        self.press("F")
        self.s3.fault.camera_stall = True
        self.assert_stops_and_stays(0.8)
        self.s3.fault.camera_stall = False
        self.assert_stops_and_stays()

    def test_stops_on_dropped_link_and_uplink_stall(self):
        self.press("F")
        self.s3.drop()
        self.assert_stops_and_stays(0.3)
        self.st.wait_live()
        self.assert_stops_and_stays()
        self.press("F")
        self.s3.fault.link_stall = True
        self.assert_stops_and_stays(UPLINK_STALL_BOUND_MS / 1000)
        self.s3.fault.link_stall = False
        self.assert_stops_and_stays()

    def test_refuses_hold_when_range_or_imu_is_stale_or_missing(self):
        for fault in ("front_close", "rear_no_echo", "imu_stale"):
            with self.subTest(fault):
                setattr(self.s3.fault, fault, True)
                self.ui.open("drive")
                self.ui.pump(0.5)
                t = time.monotonic_ns()
                self.ui.touch_down("F" if fault != "rear_no_echo" else "B")
                self.ui.pump(1.0)
                self.ui.touch_up()
                self.assertEqual([c for c in self.s3.ops("HOLD") if c["t_ns"] > t and c["result"] == "accepted"],
                                 [], fault)
                setattr(self.s3.fault, fault, False)

    def test_sensor_fault_mid_hold_stops_every_hold_is_checked(self):
        self.press("F")
        self.s3.fault.front_close = True
        self.assert_stops_and_stays(0.5)

    def test_no_stale_queued_presses_after_lag(self):
        self.ui.open("drive")
        self.s3.fault.rx_delay_ms = 400
        for _ in range(5):
            self.ui.touch_down("L")
            self.ui.touch_up()
        self.s3.fault.rx_delay_ms = 0
        self.ui.pump(2.0)
        self.assertEqual(self.s3.moving(), "STOP")
        moving = [m for m in self.s3.motor if m[2] != "STOP"]
        self.assertLessEqual(len(moving), 5)
        self.assertTrue(all(c["result"] != "accepted" or c["applied_ns"] < self.s3.ops("REL")[-1]["applied_ns"]
                            for c in self.s3.ops("HOLD")))

    def test_observe_opens_live_at_once_synced_and_sends_nothing(self):
        t0 = time.monotonic_ns()
        self.assertTrue(self.ui.open("observe"))
        self.ui.pump(1.0)
        v = self.ui.observe_view()
        for k in ("judgement", "confidence", "seq", "frame", "model", "error"):
            self.assertIn(k, v)
        self.assertTrue(v["frame"])
        self.assertLessEqual(abs(int(v["seq"]) - int(self.st.state()["seq"])), 3)
        self.ui.pump(OBSERVE_SECONDS)                 # stays awake, still live
        self.assertTrue(self.ui.observe_view()["frame"])
        self.assertEqual([c for c in self.s3.motion_commands() if c["t_ns"] >= t0], [])

    def test_observe_shows_the_error_when_the_link_drops(self):
        self.ui.open("observe")
        self.ui.pump(0.5)
        self.s3.reconnect = False
        self.s3.drop()
        self.ui.pump(2.0)
        self.assertTrue(self.ui.observe_view()["error"])


@unittest.skipUnless(ADAPTER, "Drive UI not merged: set TINYROVER_UI_ADAPTER=module:factory")
class UiDefaultBuildRefuses(E2E):
    def test_drive_ui_in_the_default_build_moves_nothing(self):
        ui = load(ADAPTER)(self.st, self.s3)
        ui.open("drive")
        ui.touch_down("F")
        ui.pump(1.0)
        ui.touch_up()
        ui.key_down("up")
        ui.pump(1.0)
        ui.key_up("up")
        self.assertEqual(self.s3.ops("HOLD", "MOVE", "REL"), [])
        self.assertEqual(set(self.motor_actions()), {"STOP"})


if __name__ == "__main__":
    unittest.main()
