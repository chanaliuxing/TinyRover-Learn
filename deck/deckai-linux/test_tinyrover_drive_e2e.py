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


def host(manual=False):
    if manual not in _HOST:
        _HOST.setdefault("tmp", []).append(H.tmpdir())
        _HOST[manual] = H.prepare_host(_HOST["tmp"][-1].name, manual)
    return _HOST[manual]


def env_ready():
    if not DEPS:
        return "aiohttp, numpy and pillow are needed (the station's venv)"
    if not os.environ.get("TINYROVER_HOST") and H.learn_repo() is None:
        return "no TINYROVER_HOST and no local TinyRover-Learn clone"
    return None


SKIP = env_ready()


def tearDownModule():
    for tmp in _HOST.get("tmp", ()):
        tmp.cleanup()


@unittest.skipIf(SKIP, SKIP or "")
class E2E(unittest.TestCase):
    MANUAL = False
    SPLIT = "bench"
    MODEL = None
    S3 = {}

    def setUp(self):
        self.tmp = H.tmpdir()
        self.st = H.Station(host(self.MANUAL), Path(self.tmp.name) / "store", manual=self.MANUAL, split=self.SPLIT,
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

    def test_inverted_mount_matches_live_and_recorded_orientation(self):
        self.assertEqual(self.st.state()["camera_rotation"], 0)
        manifest = json.loads((self.st.runs()[-1] / "run.json").read_text())
        self.assertEqual(manifest["device"]["camera_mount"], "inverted")
        self.assertEqual(self.s3.ops("HOLD", "MOVE"), [])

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
        # The manual build's station ends a gesture with no hold for 150 ms itself (REL + STOP), before
        # the S3's own 200 ms hold timeout would (the S3 then says released, stop or, after the next
        # heartbeat, ready).
        self.assertIn(self.s3.snapshot()["why"], ("hold_timeout", "stop", "released", "ready"))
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
        self.assertIn("REL", ops[-2:])          # the manual build's station sends REL then STOP
        serials = [c["serial"] for c in self.s3.ops()]
        self.assertEqual(serials, sorted(serials))

    def test_firmware_bench_hold_has_no_range_check_so_the_deck_must(self):
        """Gate::holdWeb at 25ab6d7 accepts F in WEB_BENCH with the front at 200 mm and no IMU (the fake S3 models
        it; Codex confirmed). So the Deck refuses: once the car reports the fault, the manual build's station answers
        409 and no HOLD reaches the car. The UI side: UiDrive.test_refuses_hold_when_range_or_imu_is_stale_or_missing."""
        self.s3.fault.front_close = True
        self.s3.fault.imu_stale = True
        time.sleep(0.5)                                         # the station has the car's own report of it
        d = H.DriveClient(self.st)
        self.assertEqual(d.press("F"), 409)
        time.sleep(0.3)
        self.assertEqual(self.s3.ops("HOLD"), [])
        self.assertEqual(self.s3.moving(), "STOP")

    def test_station_alone_relays_holds_through_a_camera_stall_so_the_deck_must_stop(self):
        """The pinned station alone keeps relaying holds while no frame arrives (state packets keep last_rx fresh).
        The manual build's station stops instead (frame_stale, Codex rule 3): REL + STOP, the gesture is dead, and
        nothing of it is relayed when the camera is back. The Drive's own stop: UiDrive.test_stops_on_camera_stall."""
        d = H.DriveClient(self.st)
        d.press("F")
        self.assertTrue(H.wait_for(lambda: self.s3.moving() == "F", 1))
        self.s3.fault.camera_stall = True
        self.assertTrue(H.wait_for(lambda: self.s3.moving() == "STOP", 0.8))
        stopped = [t for t, _ms, a in self.s3.motor if a == "STOP"][-1]
        self.assertTrue(H.wait_for(lambda: self.st.state()["camera"] == "stalled", 3))
        self.s3.fault.camera_stall = False
        time.sleep(0.8)
        self.assertEqual(self.s3.moving(), "STOP")
        self.assertEqual([c for c in self.s3.ops("HOLD") if c["applied_ns"] > stopped], [])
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

    def drive(self, plan, refused_ok=()):
        """plan: (action, seconds) steps; STOP = release and wait. refused_ok: words a press may be refused with
        (the manual build's station refuses a press on stale frames: Codex 12-24 rule 2)."""
        for action, seconds in plan:
            if action == "STOP":
                time.sleep(seconds)
                continue
            self.st.wait_live()
            d = H.DriveClient(self.st)
            status = d.press(action)
            if status == 409 and getattr(d, "last_body", b"").decode() in refused_ok:
                time.sleep(seconds)
                continue
            self.assertEqual(status, 200, getattr(d, "last_body", None))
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
        # A frame waits 100 ms before its header is made. (At 150 ms the station's own freshness rule, 280 ms with
        # the clock uncertainty, marks many frames not fresh and the manual build then refuses the press: Codex
        # 12-24 rule 2. 100 ms still puts a gate change between capture and header.)
        self.s3.fault.send_delay_ms = 100
        self.drive_until(lambda m: m[1] == "STOP" and m[2] == "F", "F")
        events, labels, session = self.check_against_truth(self.finish())
        late = [e["seq"] for e in events if e.get("type") == "frame" and e["active"] != "STOP"
                and self.s3.captured[(session, e["seq"])]["active"] == "STOP"]
        self.assertTrue(late, "the fault made no late frame")
        self.assertTrue(all(s not in labels for s in late))

    def test_frame_captured_before_stop_is_not_labelled_stop(self):
        self.s3.fault.send_delay_ms = 100                       # see the test above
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
        self.drive([("F", 1.0)], refused_ok=("frame_stale",))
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
try:
    MENU = importlib.util.find_spec("tinyrover_menu") is not None
except (ImportError, AttributeError, ValueError):
    MENU = False
if not ADAPTER and PANEL:
    ADAPTER = __name__ + (":MenuAdapter" if MENU else ":PanelAdapter")


@unittest.skipUnless(INTAKE, "human-drive intake not merged: set TINYROVER_DRIVE_INTAKE=module:function")
class DriveIntake(CaptureLabels):
    def test_intake_labels_equal_the_oracle(self):
        """Every label the intake stores is the oracle's label for that picture (and so the S3's true state at
        capture). The intake keeps fewer: only confirmed human holds and the STOP within 1 s after each (not idle
        bench frames), nothing captured in the same ms as a start or end (Codex 12-24 rule 1), and at most one
        picture every 300 ms (docs/tinyrover-manual-drive.md section 4)."""
        self.s3.fault.send_delay_ms = 100
        self.drive([("F", 0.8), ("STOP", 0.5), ("BR", 0.8)])
        run = self.finish()
        got, oracle = load(INTAKE)(run), H.oracle_labels(self.st.events(run))
        self.assertTrue(got)
        self.assertEqual({seq: oracle.get(seq) for seq in got}, got)
        self.assertTrue({"F", "BR", "STOP"} <= set(got.values()), got)
        self.check_against_truth(run)

    def test_intake_excludes_stale_frames(self):
        self.s3.fault.stale_ms = 400
        self.drive([("F", 1.0)], refused_ok=("frame_stale",))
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
            # The build is the station's: the opt-in manual build runs the station with --manual-hold and packs
            # tinyrover_drive_build.MANUAL_DRIVE = True; the default build has neither.
            import tinyrover_drive_build
            from unittest import mock
            with mock.patch.object(tinyrover_drive_build, "MANUAL_DRIVE", "--manual-hold" in self.st.argv):
                self.panel = self.drive.open(str(self.st.root), talk_busy=lambda: False, preview=None,
                                             console=self.drive.Console(self.st.root), read_input=False)
        return True

    def start_recording(self):
        raise unittest.SkipTest("Learn entry: no adapter for it")

    def cell(self, direction):
        for box, (_kind, name) in self.panel.controls():
            if name == direction:
                x, y, w, h = box
                return x + w // 2, y + h // 2
        if not self.panel.enabled:          # the default build draws no pad: touch where its cell would be
            for r, row in enumerate(self.drive.GRID):
                if direction in row:
                    c = row.index(direction)
                    return (self.drive.PAD_X + c * self.drive.CELL + self.drive.CELL // 2,
                            self.drive.PAD_Y + r * self.drive.CELL + self.drive.CELL // 2)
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


class MenuAdapter(PanelAdapter):
    """UiAdapter over the real 小车 page (tinyrover_menu.RoverMenu, observe-entries 089a875) with the real Learn
    page (learn_panel.LearnPanel + tinyrover_learn.Learner), the real Observe page (tinyrover_observe.ObservePanel)
    and the real Drive panel, all on this harness's station. Injected, as each module allows for tests: the Drive
    panel's console and talk_busy (no Talk here), no evdev reader (the harness feeds handle_input), the Observe
    page's worker (tinyrover_live.run on this host, a model that always says F) instead of the systemd unit, no
    screen hold, and a systemctl that reports the watcher unit inactive."""

    def __init__(self, station, s3):
        super().__init__(station, s3)
        import learn_panel
        import subprocess as sp
        import tinyrover_learn
        import tinyrover_live as L
        import tinyrover_menu
        import tinyrover_observe
        self.L, self.root = L, Path(station.root)
        self.live = self.root / "tmp" / "live"
        self.live.mkdir(parents=True, exist_ok=True)
        self.worker = None
        self.manual = "--manual-hold" in station.argv

        def no_units(*args, **kw):
            return sp.CompletedProcess(args[0] if args else [], 0, stdout="ActiveState=inactive\nSubState=dead\n",
                                       stderr="")
        learner = tinyrover_learn.Learner(str(self.root), store=lambda: self.root, run=no_units,
                                          talking=lambda: False)
        self.learn = learn_panel.LearnPanel(str(self.root), learner=learner)

        def observe_panel():
            return tinyrover_observe.ObservePanel(str(self.root), read=lambda: L.read(self.live), start=self.start,
                                                  publish=lambda: None, awake=lambda on: None,
                                                  log=lambda text: None)
        drive, adapter = self.drive, self

        class Drive:                        # the module the menu loads, with the harness's own wiring
            available = staticmethod(drive.available)

            @staticmethod
            def open(home, *, talk_busy=None, preview=None):
                import tinyrover_drive_build
                from unittest import mock
                with mock.patch.object(tinyrover_drive_build, "MANUAL_DRIVE", adapter.manual):
                    return drive.open(str(adapter.root), talk_busy=lambda: False, preview=preview,
                                      console=drive.Console(adapter.root), read_input=False)

        def loader(home):
            import tinyrover_drive_build
            from unittest import mock
            with mock.patch.object(tinyrover_drive_build, "MANUAL_DRIVE", adapter.manual):
                module, why = tinyrover_menu.load_drive(home)
            return (Drive if module else None), why
        self.menu = tinyrover_menu.RoverMenu(str(self.root), self.learn, observe=observe_panel(),
                                             drive_loader=loader, feeder=observe_panel)
        self.menu.show()

    WORKER = ("import sys; sys.path.insert(0, sys.argv[1]); import tinyrover_live as L; "
              "L.run(sys.argv[2], sys.argv[3], sys.argv[4], float(sys.argv[5]), "
              "predict=lambda jpeg: [0.0, 0.99] + [0.01 / 7] * 7, model_sha='f' * 64, allowed=())")

    def start(self):
        """The Observe page's worker: tinyrover_live.run on this host in a process of its own, as its unit runs it
        on the Deck (in this process its inference would hold the GIL against the Drive sender)."""
        import subprocess as sp
        if self.worker is None or self.worker.poll() is not None:
            self.L.touch(self.live)
            self.worker = sp.Popen([sys.executable, "-c", self.WORKER, str(HERE), str(host(self.manual)), H.CONSOLE,
                                    str(self.live), str(OBSERVE_SECONDS + 30)],
                                   stdout=sp.DEVNULL, stderr=sp.DEVNULL, stdin=sp.DEVNULL,
                                   preexec_fn=lambda: os.nice(19))     # as its unit: Nice 19
            self.st.children = getattr(self.st, "children", []) + [self.worker]
        return None

    def close(self):
        if self.worker is not None and self.worker.poll() is None:
            self.worker.terminate()
            try:
                self.worker.wait(5)
            except Exception:       # noqa: BLE001
                self.worker.kill()

    @property
    def panel(self):
        return getattr(self, "menu", None) and self.menu.drive

    @panel.setter
    def panel(self, value):
        pass                                # the menu owns the Drive panel

    def open(self, entry):
        page = self.menu.page()
        if page == entry:
            return True                     # already on that page (the Drive panel keeps its state)
        if page == "learn":
            self.learn.leave()
        elif page == "observe":
            self.menu.observe.leave()
        elif page == "drive":
            self.menu.close_drive("exit")
        self.menu.act(("go", entry), time.monotonic(), local=True)
        return self.menu.page() == entry

    def start_recording(self):
        """A Learn route begun and left unfinished (tinyrover_learn do_begin)."""
        self.learn.learner.ask("begin")
        H.wait_for(lambda: not self.learn.learner.busy, 10)
        if not (self.learn.learner.last or (False,))[0]:
            raise AssertionError(f"Learn begin failed: {self.learn.learner.last}")

    def exit(self):
        self.menu.close_drive("exit")

    def pump(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.L.touch(self.live)
            self.menu.poll(time.monotonic())
            time.sleep(0.016)

    def observe_view(self):
        import learn_panel
        live = self.menu.observe.live or {}
        meta = live.get("meta") or {}
        mark = learn_panel.live_marker(live)
        return {"judgement": meta.get("shown"), "confidence": meta.get("conf"), "seq": meta.get("seq"),
                "frame": mark == "live" and bool(live.get("pixels")), "model": meta.get("model_sha256"),
                "error": self.menu.observe.error or (None if mark == "live" else mark)}


@unittest.skipUnless(ADAPTER, "Drive / Observe UI not merged: set TINYROVER_UI_ADAPTER=module:factory")
class UiDrive(E2E):
    MANUAL = True

    def setUp(self):
        super().setUp()
        self.ui = load(ADAPTER)(self.st, self.s3)
        self.addCleanup(getattr(self.ui, "close", lambda: None))

    def wait_drive_live(self, timeout=5.0):
        """The Drive page refuses every hold until its live picture is fresh (Codex 12-24: no blind driving), as a
        person sees the picture before pressing; a cold open starts the worker, which takes a moment."""
        import tinyrover_drive_panel
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.ui.pump(0.05)
            panel = self.ui.panel
            if panel is None or not getattr(panel, "enabled", False):
                break
            if tinyrover_drive_panel.preview_live(panel.picture):
                break
        self.ui.pump(0.1)

    def press(self, direction, keys=None):
        self.assertTrue(self.ui.open("drive"))
        self.wait_drive_live()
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
        self.assertEqual(self.s3.motor[-1][2], "F", [e for e in self.st.events() if e.get("type") in (
            "drive_end", "drive_refused")] + [self.ui.panel and self.ui.panel.controller.last_stop])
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
        self.addCleanup(getattr(ui, "close", lambda: None))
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
