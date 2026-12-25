"""tinyrover_restart: one signed order restarts the station once, with proof, or refuses and stops nothing.

systemd, the CoreS3 and the console are simulated here; the receipts are real files.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import tinyrover_overlay as O
import tinyrover_restart as R
import tinyrover_service as T
import tinyrover_station as S
from test_tinyrover_station import BIND, ENV, KEY, SNAP, UI, FakeSystemd, full_pass

RUNKEY = T.run_key(ENV, SNAP)
BOOT, NONCE, RELEASE = "b00700000001", "c0ffee01", "a" * 64
LINE = re.compile(r"DECKAI_ROVER_RESTART \S.*")


def picture(seq):
    """A header-valid 320x240 grayscale JPEG, different for every seq (the station decoded the real one)."""
    sof = bytes([8]) + (240).to_bytes(2, "big") + (320).to_bytes(2, "big") + b"\1\1\x11\0"
    return b"\xff\xd8\xff\xe0\0\x06" + seq.to_bytes(4, "big") + b"\xff\xc0" + (len(sof) + 2).to_bytes(2, "big") + sof \
        + b"\xff\xda\0\2x\xff\xd9"


class Systemd(FakeSystemd):
    """Adds a monotonic start time, and what the world does when the station stops and starts."""

    def __init__(self, world):
        super().__init__()
        self.world, self.fail_start, self.ignore_stop, self.reuse = world, False, False, None

    def __call__(self, cmd, **kw):
        if "stop" in cmd[:3] and self.ignore_stop:
            self.calls.append(list(cmd))
            return None
        if cmd[0].endswith("systemd-run") and self.fail_start:
            self.calls.append(list(cmd))
            raise OSError("no start")
        out = super().__call__(cmd, **kw)
        if cmd[0].endswith("systemd-run"):
            unit = self.units[cmd[cmd.index("--unit") + 1]]
            unit["ExecMainStartTimestampMonotonic"] = str(int(self.world.t * 1e6))
            if S.STATION_UNIT in cmd:
                unit["MainPID"] = str(self.reuse or unit["MainPID"])
                self.world.args[int(unit["MainPID"])] = cmd[cmd.index("--") + 1:]
                self.world.started += 1
        return out

    def stops(self):
        return [c[3] for c in self.calls if len(c) > 3 and c[2] == "stop"]


class World:
    """Clock, console and rover: `sessions` by station start (1, 2), `fault` changes a frame or its image."""

    def __init__(self):
        self.t, self.args, self.started = 100.0, {}, 0
        self.sessions = {1: 70, 2: 80}
        self.fault = lambda frame, image: (frame, image)
        self.quiet = False

    def sleep(self, seconds):
        self.t += max(seconds, 0.01)

    def get(self, path, ui):
        assert ui == UI and path in ("/state", "/image"), path
        self.t += 0.01
        session = self.sessions.get(self.started)
        if callable(session):
            session = session(self)
        if self.quiet or session is None:
            return {}, b'{"frame": {}}'
        seq = int(self.t * 2)               # two frames a second
        data = picture(seq)
        frame = {"type": "frame", "session": session, "epoch": "0123456789abcdef", "seq": seq, "active": "STOP",
                 "fresh": "fresh", "age_upper_ns": 40_000_000, "sha256": hashlib.sha256(data).hexdigest()}
        frame, data = self.fault(frame, data)
        if path == "/image":
            return {"X-Frame": str(seq)}, data
        return {}, json.dumps({"frame": frame}).encode()


class Log:
    def __init__(self, world):
        self.world, self.lines, self.drained = world, [], True

    def __call__(self, text, gap=12):
        self.lines.append((text, gap))

    def drain(self, _seconds):
        self.world.t += 40
        return self.drained


@unittest.skipUnless(os.name == "posix", "real private files and directory fsync")
class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home, self.root = Path(tmp.name) / "home", Path(tmp.name) / "tinyrover"
        (self.home / ".deckai-managed").mkdir(parents=True)
        for d in ("state/keys", "tmp", "captures", "models", f"env/{ENV}/bin", f"src/{SNAP}/{T.PACKAGE}/host"):
            (self.root / d).mkdir(parents=True)
        for name in ("station.py", "donkey_queue.py"):
            (self.root / "src" / SNAP / T.PACKAGE / "host" / name).write_text("# pinned")
        os.chmod(self.root / "state/keys", 0o700)
        with os.fdopen(os.open(S.key_path(self.root), os.O_WRONLY | os.O_CREAT, 0o600), "w") as f:
            f.write(KEY)
        self.write("env.json", {"env_id": ENV, "env": ENV, "snapshot": SNAP})
        self.write(f"acceptance-{RUNKEY}.json", full_pass())
        (self.root / "state/ui-token").write_text(UI)
        self.managed(RELEASE)
        self.launcher = Path(tmp.name) / "app.pyz"
        self.pack({"nonce": NONCE, "boot": BOOT})
        self.boot, self.gated = BOOT, None
        for item in (patch.object(T, "store", lambda _h: self.root), patch.object(T, "next_step", lambda *a: ("done", RUNKEY)),
                     patch.object(T, "current", lambda *a: ("done", RUNKEY, {"env_id": ENV, "env": ENV, "snapshot": SNAP})),
                     patch.object(S, "boot_id", lambda: self.boot), patch.object(S, "port_busy", lambda **k: False),
                     patch.object(S, "sync_gate", lambda *a: self.gated), patch.object(S, "watch_gate", lambda *a: self.gated)):
            item.start()
            self.addCleanup(item.stop)
        S._SHOWN.clear()
        S._COLLECTORS.clear()
        self.world = World()
        self.run = Systemd(self.world)
        self.sync()                     # the station and watcher an earlier Home of this boot started
        self.world.t += 500
        self.first = json.dumps(self.run.units, sort_keys=True)
        self.old = dict(self.run.units[S.STATION_UNIT])
        self.watcher = dict(self.run.units[S.WATCH_UNIT])
        self.run.calls.clear()

    def write(self, name, data):
        (self.root / "state" / name).write_text(json.dumps(data))

    def managed(self, current, pending=None):
        (self.home / R.RELEASES).write_text(json.dumps({"current": current, "previous": None, "pending": pending}))

    def pack(self, wish):
        with zipfile.ZipFile(self.launcher, "w") as app:
            app.writestr("__main__.py", "")
            if wish is not None:
                app.writestr(R.MEMBER, json.dumps(wish))

    def sync(self, **kw):
        return S.sync(self.home, self.launcher, RELEASE, run=self.run, now=lambda: 1_797_900_000 + self.world.t,
                      mono=lambda: self.world.t, address=lambda: BIND, emit=lambda _t: None, start_thread=False, block={}, **kw)

    def go(self):
        self.log = Log(self.world)
        self.word = R.Restart(self.home, self.launcher, RELEASE, self.log, run=self.run, get=self.world.get,
                              now=lambda: 1_797_900_000 + self.world.t, mono=lambda: self.world.t, sleep=self.world.sleep,
                              args_of=lambda pid: self.world.args[pid], address=lambda: BIND).run()
        self.lines = [text for text, _gap in self.log.lines if not text.endswith(" again=1")]
        for text, _gap in self.log.lines:
            self.assertRegex(text, LINE)
            self.assertLess(len(text) + len(" logged=00:00:00Z"), 250)
            for secret in (KEY, UI):
                self.assertNotIn(secret, text)
        self.assertEqual([t for t, _g in self.log.lines], self.lines + [t + " again=1" for t in self.lines]
                         if self.word in ("PASS", "FAIL", "REFUSED") and len(self.log.lines) > 1 else self.lines)
        return self.word

    def kept(self, nonce=NONCE):
        return json.loads((self.root / f"state/stage-b/restart-{nonce}.json").read_text())

    def refused(self, reason, recorded=True):
        self.assertEqual(self.go(), "REFUSED", self.lines)
        self.assertIn(f"VERDICT REFUSED:{reason}", self.lines[-1])
        self.assertIn("stopped=no", self.lines[-1])
        self.assertEqual(self.run.stops(), [])
        self.assertEqual(self.run.started(), [])
        self.assertEqual(json.dumps(self.run.units, sort_keys=True), self.first)
        if recorded:                    # final: with everything in order again, the same nonce still does nothing
            self.assertTrue(self.kept()["state"].startswith("REFUSED:" + reason), self.kept()["state"])
            self.repair()
            self.assertEqual(self.go(), "ALREADY_USED")
            self.assertEqual(self.run.stops(), [])

    def repair(self):
        self.boot, self.gated, self.world.quiet = BOOT, None, False
        self.world.fault = lambda frame, image: (frame, image)

    def failed(self, reason, stops=1):
        self.assertEqual(self.go(), "FAIL", self.lines)
        self.assertIn(f"VERDICT FAIL:{reason}", self.lines[-1])
        self.assertEqual(self.run.stops().count(S.STATION_UNIT), stops)
        self.assertTrue(self.kept()["state"].startswith("FAIL:" + reason))


class Pass(Base):
    def test_one_stop_a_new_session_and_three_frames(self):
        self.assertEqual(self.go(), "PASS", self.lines)
        self.assertEqual(self.run.stops(), [S.STATION_UNIT])
        self.assertEqual(self.run.started(), [S.STATION_UNIT])
        self.assertEqual(self.run.units[S.WATCH_UNIT], self.watcher)
        new = self.run.units[S.STATION_UNIT]
        self.assertNotEqual(new["MainPID"], self.old["MainPID"])
        kinds = [text.split()[1] for text in self.lines]
        self.assertEqual(kinds, ["CLAIMED", "OLD", "OLD", "STOP", "NEW", "NEW", "NEW", "NEW", "VERDICT"])
        self.assertIn(f"OLD boot={BOOT} home={os.getpid()} station={self.old['MainPID']} started=", self.lines[1])
        self.assertIn(" no_remote_drive=yes ", self.lines[1])
        self.assertIn("OLD session=70 epoch=0123456789abcdef seq=", self.lines[2])
        self.assertLessEqual(sum(len(t) + len(" logged=00:00:00Z\n") for t in self.lines[1:3]), 384)   # both stay
        self.assertRegex(self.lines[3], rf"STOP station={self.old['MainPID']} asked=\S+Z stopped=\S+Z up=\S+Z$")
        self.assertIn(f"NEW boot={BOOT} home={os.getpid()} station={new['MainPID']} ", self.lines[4])
        frames = [re.search(r"NEW frame=(\d) session=(\d+) seq=(\d+) sha256=([0-9a-f]{64}) metadata=equal active=STOP "
                            r"at=\d\d:\d\d:\d\dZ$", text).groups() for text in self.lines[5:8]]
        self.assertEqual([(n, s) for n, s, _q, _h in frames], [("1", "80"), ("2", "80"), ("3", "80")])
        seqs = [int(q) for _n, _s, q, _h in frames]
        self.assertEqual(seqs, sorted(set(seqs)))
        self.assertEqual([h for *_r, h in frames], [hashlib.sha256(picture(q)).hexdigest() for q in seqs])
        self.assertEqual({gap for text, gap in self.log.lines if text.endswith("again=1")}, {R.AGAIN_GAP})
        kept = self.kept()
        self.assertEqual((kept["state"], kept["old"]["frame"]["session"], len(kept["new"]["frames"])), ("PASS", 70, 3))
        self.assertEqual((self.root / f"state/stage-b/restart-{NONCE}.json").stat().st_mode & 0o777, 0o600)

    def test_a_second_home_start_a_reinstall_and_a_reboot_do_nothing(self):
        self.go()
        units = json.dumps(self.run.units, sort_keys=True)
        for boot in (BOOT, BOOT, "b00700000002"):
            self.run.calls.clear()
            self.boot = boot
            self.assertEqual(self.go(), "ALREADY_USED")
            self.assertEqual((self.run.calls, self.lines[0].split(" ", 1)[1]),
                             ([], f"ALREADY_USED nonce={NONCE} state=PASS"))
            self.assertEqual(json.dumps(self.run.units, sort_keys=True), units)

    def test_a_package_without_an_order_does_nothing_at_all(self):
        self.pack(None)
        self.assertIsNone(self.go())
        self.assertEqual((self.log.lines, self.run.calls), ([], []))
        self.assertFalse((self.root / "state/stage-b").exists())

    def test_a_session_that_changes_twice_counts_only_the_last_one(self):
        def session(world):
            since = world.t - (int(self.run.units[S.STATION_UNIT]["ExecMainStartTimestampMonotonic"]) / 1e6)
            return 80 if since < 0.9 else 90
        self.world.sessions[2] = session
        self.assertEqual(self.go(), "PASS", self.lines)
        self.assertEqual({s for s in re.findall(r"frame=\d session=(\d+)", " ".join(self.lines))}, {"90"})
        self.assertEqual([s for s, _e in self.kept()["new"]["sessions"]], ["80", "90"])

    def test_bad_frames_are_not_counted(self):
        def fault(frame, image):
            if self.world.started == 2 and frame["seq"] % 3 == 0:
                frame = dict(frame, sha256="0" * 64)        # the station's hash is of other bytes
            return frame, image
        self.world.fault = fault
        self.assertEqual(self.go(), "PASS", self.lines)
        self.assertTrue(all(f["seq"] % 3 and f["image_sha256"] == f["station_sha256"] for f in self.kept()["new"]["frames"]))


class Refusals(Base):
    def test_wrong_boot(self):
        self.boot = "b00700000009"
        self.refused("wrong_boot")

    def test_every_gate(self):
        for number, gate in enumerate(("talk_active", "safe_mode", "thermal_over_limit", "not_enough_space")):
            with self.subTest(gate=gate):
                (self.root / f"state/stage-b/restart-{NONCE}.json").unlink(missing_ok=True)
                self.gated = gate
                self.refused("gate_" + gate)

    def test_acceptance_missing(self):
        (self.root / f"state/acceptance-{RUNKEY}.json").unlink()
        self.refused("gate_acceptance_missing")

    def test_station_not_active(self):
        self.run.units[S.STATION_UNIT]["ActiveState"] = "failed"
        self.first = json.dumps(self.run.units, sort_keys=True)
        self.refused("station_not_active")

    def test_no_live_rover(self):
        self.world.quiet = True
        self.refused("no_live_frame_no_session")

    def test_stale_moving_or_mismatched_old_frames(self):
        for word, change in (("stale", {"fresh": "expired"}), ("stale", {"age_upper_ns": 300_000_000}),
                             ("active_not_stop", {"active": "F"}), ("sha_mismatch", {"sha256": "0" * 64})):
            with self.subTest(change=change):
                (self.root / f"state/stage-b/restart-{NONCE}.json").unlink(missing_ok=True)
                self.world.fault = lambda frame, image: (dict(frame, **change), image)
                self.refused("no_live_frame_" + word)

    def test_console_unreadable(self):
        (self.root / "state/ui-token").unlink()
        self.refused("no_live_frame_no_session")

    def test_a_reused_pid_is_not_the_station(self):
        self.world.args[int(self.old["MainPID"])] = ["/usr/bin/other"]
        self.refused("station_argv_differs")

    def test_remote_drive_in_the_running_argv(self):
        pid = int(self.old["MainPID"])
        self.world.args[pid] = [a for a in self.world.args[pid] if a != "--no-remote-drive"]
        self.refused("station_argv_differs")

    def test_a_pid_the_evidence_does_not_know(self):
        self.write("station-evidence.json", {"pid": 1, "boot": BOOT})
        self.refused("station_pid_not_in_evidence")

    def test_a_record_of_another_address_or_boot(self):
        memo = json.loads((self.root / "state/station.json").read_text())
        self.write("station.json", dict(memo, boot="b00700000000"))
        self.refused("station_record_differs")

    def test_a_change_while_the_old_lines_stand(self):
        for word, change in (("session_changed", lambda: self.world.sessions.update({1: 71})),
                             ("station_changed", lambda: self.run.units[S.STATION_UNIT].update(
                                 ExecMainStartTimestampMonotonic="7000000")),
                             ("gate_talk_active", lambda: setattr(self, "gated", "talk_active"))):
            with self.subTest(word=word):
                (self.root / f"state/stage-b/restart-{NONCE}.json").unlink(missing_ok=True)
                with patch.object(Log, "drain", lambda _log, _s: change() or True):
                    self.assertEqual(self.go(), "REFUSED", self.lines)
                self.assertIn("VERDICT REFUSED:" + word, self.lines[-1])
                self.assertEqual(self.run.stops(), [])
                self.gated = None

    def test_talk_that_starts_during_the_last_frame_check(self):
        real, seen = R.Restart.observe, []

        def observe(step, boot):
            result = real(step, boot)
            seen.append(1)
            if len(seen) == 2:
                self.gated = "talk_active"
            return result
        with patch.object(R.Restart, "observe", observe):
            self.refused("gate_talk_active")

    def test_old_lines_not_printed(self):
        with patch.object(Log, "drain", lambda *_a: False):
            self.refused("not_printed")

    def test_the_claim_or_the_old_receipt_cannot_be_written(self):
        real = os.open

        def no_claim(path, flags, *mode, **kw):
            if "restart-" in str(path) and flags & os.O_EXCL:
                raise OSError(28, "no space")
            return real(path, flags, *mode, **kw)
        with patch.object(R.os, "open", no_claim):
            self.refused("claim_failed", recorded=False)
        self.assertIn("recorded=no", self.lines[-1])
        with patch.object(R.T, "private_write", side_effect=OSError(28, "no space")):
            self.assertEqual(self.go(), "REFUSED")
        self.assertEqual((self.run.stops(), self.kept()["state"]), ([], "claimed"))     # still final
        self.assertEqual(self.go(), "ALREADY_USED")

    def test_no_store(self):
        with patch.object(T, "store", side_effect=T.Stop("ssd_absent")):
            self.refused("store_unavailable", recorded=False)

    def test_a_home_the_installer_has_not_kept(self):
        self.managed("f" * 64, {"target": RELEASE, "phase": "trial", "boot": "0" * 32})
        self.assertEqual(self.go(), "REFUSED")
        self.assertIn("install_not_settled", self.lines[-1])
        self.assertEqual(self.run.calls, [])                # not even looked at, so a rollback finds all as it was
        self.assertGreaterEqual(self.world.t, 600 + R.SETTLE)

    def test_a_crash_after_the_claim_is_final(self):
        class Crash(BaseException):
            pass
        with patch.object(R.Restart, "observe", side_effect=Crash), self.assertRaises(Crash):
            self.go()
        self.assertEqual(self.kept()["state"], "claimed")
        self.assertEqual(self.go(), "ALREADY_USED")
        self.assertEqual(self.lines, [f"DECKAI_ROVER_RESTART ALREADY_USED nonce={NONCE} state=claimed"])
        self.assertEqual(self.run.stops(), [])
        self.pack({"nonce": "c0ffee02", "boot": BOOT})
        with patch.object(R.Restart, "restart", side_effect=Crash), self.assertRaises(Crash):
            self.go()                                       # after the last record before the stop
        self.assertEqual(self.go(), "ALREADY_USED")
        self.assertEqual(self.kept("c0ffee02")["state"], "stopping")

    def test_invalid_orders(self):
        for bad in ({}, {"nonce": NONCE}, {"nonce": "x", "boot": BOOT}, {"nonce": NONCE, "boot": "b007"}, [],
                    {"nonce": NONCE, "boot": BOOT, "x": "1"}, {"nonce": 1, "boot": BOOT}, {"restart_station": NONCE}):
            self.pack(bad)
            self.assertEqual(self.go(), "REFUSED")
            self.assertEqual((self.lines, self.run.calls), (["DECKAI_ROVER_RESTART REFUSED:invalid_order"], []))
        self.assertFalse((self.root / "state/stage-b").exists())


class Failures(Base):
    def test_the_old_session_again(self):
        self.world.sessions[2] = 70
        self.failed("old_session_again")

    def test_an_old_session_after_a_new_one(self):
        self.world.sessions[2] = lambda w: 80 if len(self.log.lines) and w.t % 2 < 1 else 70
        self.failed("old_session_again")

    def test_no_rover_comes_back(self):
        self.world.sessions[2] = None
        self.failed("timeout_no_session")
        self.assertLess(self.world.t, 600 + 40 + R.HOLD + R.PROOF + 60)

    def test_hash_never_matches(self):
        self.world.fault = lambda frame, image: (
            dict(frame, sha256="0" * 64) if self.world.started == 2 else frame, image)
        self.failed("timeout_frames_0_sha_mismatch")

    def test_seq_never_increases(self):
        def fault(frame, image):
            if self.world.started != 2:
                return frame, image
            return dict(frame, seq=5, capture_us=self.world.t), image
        self.world.fault = fault
        with patch.object(World, "get", lambda w, path, ui, real=World.get: (
                ({"X-Frame": "5"}, real(w, path, ui)[1]) if path == "/image" and w.started == 2 else real(w, path, ui))):
            self.assertEqual(self.go(), "FAIL", self.lines)
        self.assertRegex(self.lines[-1], r"VERDICT FAIL:timeout_frames_[01]_")

    def test_the_check_itself_refuses_a_seq_that_does_not_increase(self):
        step = R.Restart(self.home, self.launcher, RELEASE, print, get=self.world.get)
        step.root = self.root
        _ui, before = step.frame()
        reason, _frame = step.check(UI, before, ["70", "0123456789abcdef"], before["seq"])
        self.assertEqual(reason, "seq_not_increasing")

    def test_the_new_station_has_the_old_pid(self):
        self.run.reuse = self.old["MainPID"]
        self.failed("same_station_pid")

    def test_the_station_does_not_stop(self):
        self.run.ignore_stop = True
        self.failed("station_did_not_stop")             # asked once, never again
        self.assertEqual(self.run.started(), [])

    def test_the_station_does_not_start_and_the_watcher_stays(self):
        self.run.fail_start = True
        self.failed("station_did_not_start_")
        self.assertEqual(self.run.units[S.WATCH_UNIT], self.watcher)
        self.run.fail_start = False
        self.world.t += 100
        self.assertEqual(self.sync(), "station:started")     # the normal sync brings it back

    def test_talk_starts_right_after_the_stop(self):
        real = self.run.__class__.__call__

        def call(run, cmd, **kw):
            out = real(run, cmd, **kw)
            if cmd[2:4] == ["stop", S.STATION_UNIT]:
                self.gated = "talk_active"
            return out
        with patch.object(Systemd, "__call__", call):
            self.failed("gate_talk_active")
        self.assertNotIn(S.WATCH_UNIT, self.run.units)       # Talk always wins, as today

    def test_the_watcher_ends_by_itself(self):
        self.world.sessions[2] = lambda _w: self.run.units.pop(S.WATCH_UNIT, None) and 80 or 80
        self.failed("watcher_changed")


class Wiring(Base):
    def test_the_overlay_runs_it_before_its_first_sync_and_goes_on_after_any_result(self):
        for result in ("PASS", "REFUSED", None):
            order = []
            with patch.object(R.Restart, "run", lambda _s: order.append("restart") or result), \
                 patch.object(S, "sync", lambda *a, **k: order.append(("sync", k["block"]))), \
                 patch.object(S, "receipt_lines", return_value=[]), patch.object(S, "pairing_ready", return_value=False):
                O.station_loop(self.home, self.launcher, RELEASE, lambda _t: None, lambda s: order.append(s), 1)
            self.assertEqual(order, [60, "restart", ("sync", {}), 30])

    def test_real_lines_through_the_real_paced_log_and_a_384_byte_tail(self):
        clock, printed = [0.0], []

        def sleep(seconds):
            clock[0] += seconds
        paced = O.PacedLog(lambda: clock[0], sleep, lambda text: printed.append((clock[0], text)))
        self.go()
        for text, gap in self.log.lines:
            paced(text, gap=gap)
        paced(None)
        paced.run()
        seen = {text: 0 for _at, text in printed}
        for tick in range(0, int(clock[0]) + 30, 2):
            tail = "".join(text + "\n" for at, text in printed if at <= tick)[-384:]
            for text in seen:
                seen[text] += text in tail
        self.assertGreaterEqual(min(seen.values()), 5, seen)
        self.assertLess(max(map(len, seen)), 250)


if __name__ == "__main__":
    unittest.main()
