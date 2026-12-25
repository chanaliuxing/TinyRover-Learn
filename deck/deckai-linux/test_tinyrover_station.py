"""TinyRover Stage B: the acceptance gate, the station and watcher units, evidence lines, reboot, restart op.

No unit is started (fake systemd), no socket is opened (fake console and /proc/net).
"""
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import tinyrover_service as T
import tinyrover_station as S

HERE = Path(__file__).resolve().parent
KEY = "0123456789abcdef0123456789abcdef"
ENV = "e" * 64
SNAP = "fec654b0c8af-" + "1" * 12
RUNKEY = T.run_key(ENV, SNAP)
BIND = "192.168.1.50"
UI = "f" * 32


def full_pass(**change):
    record = {"schema": 1, "result": "PASS", "key": RUNKEY, "commit": T.COMMIT,
              "checks": {name: "PASS" for name in T.CHECKS}}
    record.update(change)
    return record


class FakeSystemd:
    """systemd-run / systemctl show|stop|reset-failed, and station.pair() for the key."""

    def __init__(self, pid=4000):
        self.units, self.calls, self.pid = {}, [], pid

    def __call__(self, cmd, **kw):
        self.calls.append(list(cmd))
        out = ""
        if cmd[0].endswith("systemd-run"):
            self.pid += 1
            self.units[cmd[cmd.index("--unit") + 1]] = {
                "ActiveState": "active", "MainPID": str(self.pid), "ExecMainStartTimestampMonotonic": "5000000"}
        elif "-c" in cmd:  # station.pair(path): O_EXCL 0600, 32 hex
            fd = os.open(cmd[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(KEY)
        elif cmd[2] == "show":
            props = self.units.get(cmd[3], {"ActiveState": "inactive", "MainPID": "0"})
            out = "".join(f"{k}={v}\n" for k, v in props.items())
        elif cmd[2] == "stop":
            self.units.pop(cmd[3], None)
        return Mock(stdout=out, returncode=0)

    def started(self):
        return [c[c.index("--unit") + 1] for c in self.calls if c[0].endswith("systemd-run")]


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"
        self.home.mkdir()
        self.root = Path(tmp.name) / "tinyrover"
        for d in ("state", "tmp", "captures", "models", f"env/{ENV}/bin", f"src/{SNAP}/{T.PACKAGE}/host"):
            (self.root / d).mkdir(parents=True)
        host = self.root / "src" / SNAP / T.PACKAGE / "host"
        (host / "station.py").write_text("# pinned")
        (host / "donkey_queue.py").write_text("# pinned")
        self.write("env.json", {"env_id": ENV, "env": ENV, "snapshot": SNAP})
        self.pinned = {"env_id": ENV, "env": ENV, "snapshot": SNAP}    # T.current: what this build's key accepts
        self.proc = Path(tmp.name) / "proc"
        self.proc.mkdir()
        self.launcher = Path(tmp.name) / "app.pyz"
        self.launcher.write_bytes(b"zip")
        self.release = "a" * 64
        self.lines = []
        S._SHOWN.clear()
        S._COLLECTORS.clear()
        self.addCleanup(S._SHOWN.clear)
        self.addCleanup(S._COLLECTORS.clear)

    def write(self, name, data):
        (self.root / "state" / name).write_text(json.dumps(data))

    def sync(self, run, *, gates=lambda h, r: None, wgates=lambda h, r: None, address=lambda: BIND,
             boot="b00700000001", now=1000.0, block={}):
        with patch.object(T, "store", return_value=self.root), \
             patch.object(T, "current", return_value=("done", RUNKEY, dict(self.pinned))), \
             patch.object(T, "private_write", side_effect=lambda p, d: Path(p).write_text(json.dumps(d))):
            return S.sync(self.home, self.launcher, self.release, run=run, now=lambda: now,
                          mono=lambda: 10.0 + now - 1000.0,
                          read=Mock(), gates=gates, wgates=wgates, address=address, proc=self.proc, boot=boot,
                          emit=self.lines.append, start_thread=False, block=block)

    def station_argv(self, run):
        return next(c for c in run.calls if c[0].endswith("systemd-run") and S.STATION_UNIT in c)


class Gate(Base):
    def test_missing_fail_or_partial_records_never_start_the_station(self):
        cases = [(None, "acceptance_missing"),
                 (full_pass(result="FAIL"), "acceptance_not_pass"),
                 (full_pass(result="ABORTED"), "acceptance_not_pass"),
                 (full_pass(checks={"infer9": "PASS", "two_rounds": "PASS", "restart_reuse": "PASS"}),
                  "acceptance_checks_incomplete"),
                 (full_pass(checks={**{n: "PASS" for n in T.CHECKS}, "stall_recovery": "FAIL"}),
                  "acceptance_checks_incomplete"),
                 (full_pass(checks=None), "acceptance_checks_incomplete"),
                 (full_pass(key="0" * 24), "acceptance_key_mismatch")]
        for record, reason in cases:
            with self.subTest(reason=reason, record=record):
                path = self.root / "state" / f"acceptance-{RUNKEY}.json"
                path.unlink(missing_ok=True)
                if record is not None:
                    path.write_text(json.dumps(record))
                self.assertEqual(S.station_gate(self.root, RUNKEY), reason)
                S._SHOWN.clear()
                run = FakeSystemd()
                run.units[S.WATCH_UNIT] = {"ActiveState": "active", "MainPID": "77"}
                said = self.sync(run)
                self.assertEqual(said, "station:blocked:" + reason)
                self.assertEqual(run.started(), [])
                self.assertNotIn(S.WATCH_UNIT, run.units)  # a running watcher is stopped too
                self.assertIn(f"unit=inactive pid=0 started=0 bind=none:8765 remote_drive=off gate={reason}",
                              self.lines[-2])

    def test_only_a_full_pass_starts_station_then_watcher(self):
        self.write(f"acceptance-{RUNKEY}.json", full_pass())
        self.assertIsNone(S.station_gate(self.root, RUNKEY))
        run = FakeSystemd()
        self.assertEqual(self.sync(run), "station:started")
        self.assertEqual(run.started(), [S.STATION_UNIT, S.WATCH_UNIT])

    def test_the_watcher_waits_for_the_recording_and_the_station_does_not(self):
        import tinyrover_learn
        self.write(f"acceptance-{RUNKEY}.json", full_pass())
        run = FakeSystemd()
        self.sync(run)
        self.assertIsNone(S._READY["watch"])
        self.assertEqual(S._READY["launch"], (self.launcher, self.release))
        with patch.object(tinyrover_learn, "hold", return_value="recording"):
            self.assertEqual(self.sync(run, now=1030.0), "station:up")
        self.assertNotIn(S.WATCH_UNIT, run.units)
        self.assertIn(S.STATION_UNIT, run.units)
        self.assertEqual((S._READY["watch"], S._READY["reason"]), ("recording", None))
        self.assertIn("gate=recording", self.lines[-1])

    def test_runtime_gates_stop_both_units_and_start_nothing(self):
        self.write(f"acceptance-{RUNKEY}.json", full_pass())
        run = FakeSystemd()
        self.sync(run)
        calls = len(run.calls)
        said = self.sync(run, gates=lambda h, r: "talk_active", now=2000.0)
        self.assertEqual(said, "station:waiting:talk_active")
        self.assertEqual(run.units, {})
        self.assertFalse(any(c[0].endswith("systemd-run") for c in run.calls[calls:]))

    def test_the_station_gates_skip_power_and_the_watcher_gates_keep_it(self):
        mods = {}
        with patch.object(T, "gate_reason", side_effect=lambda h, **kw: mods.setdefault("s" if not kw.get("power", True)
                                                                                     else "w", kw) and None):
            S.runtime_gate(self.home, self.root)
            S.watch_gate(self.home, self.root)
        self.assertEqual(mods["s"], {"root": self.root, "need": 1, "power": False})
        self.assertEqual(mods["w"], {"root": self.root, "need": 1, "parked_ok": True})     # learns beside a warm Talk
        mods.clear()
        with patch.object(T, "gate_reason", side_effect=lambda h, **kw: mods.setdefault("sync", kw) and None):
            S.sync_gate(self.home, self.root)
        # Lead decision 2026-12-23: the station runs beside a parked, idle Talk too (no power: capture).
        self.assertEqual(mods["sync"], {"root": self.root, "need": 1, "power": False, "parked_ok": True})

    def test_after_a_talk_pause_the_watcher_comes_back_at_once_but_a_failure_still_waits(self):
        self.write(f"acceptance-{RUNKEY}.json", full_pass())
        run = FakeSystemd()
        self.sync(run, now=1000.0)
        self.assertEqual(run.started(), [S.STATION_UNIT, S.WATCH_UNIT])
        self.sync(run, gates=lambda h, r: "talk_active", now=1030.0)     # Talk: the sync's gate stops both
        self.assertEqual(run.units, {})
        self.sync(run, now=1090.0)                                       # Talk over, 90 s after the start
        self.assertEqual(run.started().count(S.WATCH_UNIT), 2)
        self.assertNotIn("paused", json.loads((self.root / "state" / "watch.json").read_text()))
        run.units.pop(S.WATCH_UNIT)                                      # it fails on its own: the 300 s wait
        self.sync(run, now=1120.0)
        self.assertEqual(run.started().count(S.WATCH_UNIT), 2)
        self.assertIn("retry_later", self.lines[-1])
        with patch.object(T, "store", return_value=self.root), patch.object(T, "unit_running", return_value=True),                 patch.object(T, "private_write", side_effect=lambda p, d: Path(p).write_text(json.dumps(d))):
            T.yield_to_talk(self.home, run=run)                          # Talk stops the units itself
        self.sync(run, now=1150.0)
        self.assertEqual(run.started().count(S.WATCH_UNIT), 3)

    def test_a_watcher_an_older_release_started_is_renewed_once_and_at_once(self):
        self.write(f"acceptance-{RUNKEY}.json", full_pass())
        run = FakeSystemd()
        self.sync(run, now=1000.0)
        self.assertEqual(run.started(), [S.STATION_UNIT, S.WATCH_UNIT])
        self.assertEqual(json.loads((self.root / "state" / "watch.json").read_text())["version"], S.WATCH_VERSION)
        self.sync(run, now=1030.0)                                       # this release's own watcher: kept
        self.assertEqual(run.started().count(S.WATCH_UNIT), 1)
        self.write("watch.json", {"started_at": 990, "boot": "b"})       # as the older release wrote it
        S._SHOWN.clear()                                                 # the new release's Home: its first sync
        self.sync(run, now=1060.0)                                       # stopped and started again, no 300 s wait
        self.assertEqual(run.started(), [S.STATION_UNIT, S.WATCH_UNIT, S.WATCH_UNIT])
        self.assertTrue(any("DECKAI_TINYROVER_WATCHER_END" in x and "by=update" in x for x in self.lines))
        self.sync(run, now=1090.0)
        self.assertEqual(run.started().count(S.WATCH_UNIT), 2)           # once only; the station never restarted
        self.assertEqual(run.started().count(S.STATION_UNIT), 1)

    def test_watcher_waits_for_power_while_the_station_runs(self):
        self.write(f"acceptance-{RUNKEY}.json", full_pass())
        run = FakeSystemd()
        self.sync(run, wgates=lambda h, r: "external_power_required")
        self.assertEqual(run.started(), [S.STATION_UNIT])
        self.assertIn("gate=external_power_required", self.lines[1])


class Argv(Base):
    def setUp(self):
        super().setUp()
        self.write(f"acceptance-{RUNKEY}.json", full_pass())

    def test_station_argv_has_no_remote_drive_and_the_exact_bind(self):
        run = FakeSystemd()
        self.sync(run)
        argv = self.station_argv(run)
        self.assertIn("--no-remote-drive", argv)
        self.assertEqual(argv[argv.index("--rover-bind") + 1], BIND)
        self.assertEqual(argv.count("--rover-bind"), 1)
        self.assertNotIn("0.0.0.0", " ".join(argv))
        self.assertNotIn("--allow-drive", argv)
        self.assertEqual(argv[argv.index("--pair-key") + 1], str(S.key_path(self.root)))
        self.assertEqual(argv[argv.index("--ui-token-file") + 1], str(self.root / "state/ui-token"))
        self.assertTrue(all(str(self.root) in a for a in argv if a.startswith(("/", "--working", "HOME=", "TMPDIR="))
                            and not a.startswith("/usr/bin/")), argv)  # state stays in the SSD store
        self.assertIn(f"HOME={self.root / 'tmp'}", argv)
        watch = next(c for c in run.calls if c[0].endswith("systemd-run") and S.WATCH_UNIT in c)
        for prop in ("PrivateNetwork=yes", "Nice=19", "IOSchedulingClass=idle", "CPUQuota=200%", "MemoryMax=3G",
                     "CPUWeight=1", "IOWeight=1", "SuccessExitStatus=143"):
            self.assertIn(prop, watch)
        # Lead 2026-12-24: the station's start (TF load) must never hold up Home's frames: lowest CPU and disk share.
        for prop in ("Nice=19", "IOSchedulingClass=idle", "CPUWeight=1", "IOWeight=1"):
            self.assertEqual(argv[argv.index(prop) - 1], "-p", prop)
        self.assertLess(argv.index("CPUWeight=1"), argv.index("--"))
        self.assertEqual(watch[-4:], ["--tinyrover", "watch", self.release, str(self.root)])

    def test_capture_context_is_passed_only_when_the_file_exists_and_never_created(self):
        context = self.root / "state" / "capture-context.json"
        env = {"env_id": ENV, "env": ENV, "snapshot": SNAP}
        plain = S.station_command(self.root, env, BIND)
        self.assertNotIn("--capture-context", plain)
        self.assertFalse(context.exists())  # never generated here
        self.assertEqual(plain[plain.index("--split") + 1], "bench")
        self.assertIn("--no-remote-drive", plain)
        context.write_text(json.dumps({"purpose": "demo", "profile": "p", "task": "t"}))
        with_context = S.station_command(self.root, env, BIND)
        self.assertEqual(with_context, plain + ["--capture-context", str(context)])
        self.assertEqual(with_context[with_context.index("--split") + 1], "bench")
        self.assertIn("--no-remote-drive", with_context)
        context.unlink()
        self.assertEqual(S.station_command(self.root, env, BIND), plain)
        self.assertFalse(context.exists())

    def test_unspecified_loopback_or_missing_addresses_are_refused(self):
        for bad in ("0.0.0.0", "127.0.0.1", None, "", "192.168.1.050", "::1", "169.254.1.2"):
            with self.subTest(bad=bad):
                S._SHOWN.clear()
                run = FakeSystemd()
                self.assertEqual(self.sync(run, address=lambda: bad), "station:waiting:no_wifi_ipv4")
                self.assertEqual(run.started(), [])
            with self.assertRaises(T.Stop):
                S.bind_address(bad)

    def test_a_new_address_restarts_the_station_on_it(self):
        run = FakeSystemd()
        self.sync(run)
        first = run.units[S.STATION_UNIT]["MainPID"]
        self.sync(run, address=lambda: "192.168.1.77", now=1030.0)
        argv = [c for c in run.calls if c[0].endswith("systemd-run") and S.STATION_UNIT in c][-1]
        self.assertEqual(argv[argv.index("--rover-bind") + 1], "192.168.1.77")
        self.assertNotEqual(run.units[S.STATION_UNIT]["MainPID"], first)
        self.assertIn("bind=192.168.1.77:8765", [l for l in self.lines if "_STATION " in l][-1])

    def test_a_busy_rover_port_refuses_the_start(self):
        (self.proc / "tcp6").write_text("  sl  local_address remote_address st\n"
                                        "   0: 00000000000000000000000000000000:223D 00000000000000000000000000000000:0000 0A\n")
        run = FakeSystemd()
        self.assertEqual(self.sync(run), "station:blocked:port_8765_busy")
        self.assertEqual(run.started(), [])
        self.assertIn("gate=port_8765_busy", self.lines[0])

    def test_the_key_is_made_once_private_and_never_printed(self):
        run = FakeSystemd()
        with patch("builtins.print") as out:
            self.sync(run)
            S._SHOWN.clear()
            self.sync(run, now=1500.0)
        path = S.key_path(self.root)
        self.assertEqual(path.read_text(), KEY)
        self.assertEqual(sum("-c" in c for c in run.calls), 1)  # pair() once
        if os.name == "posix":
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        printed = self.lines + [str(c) for c in out.call_args_list]
        self.assertFalse(any(KEY in text for text in printed))
        self.assertFalse(any(KEY in " ".join(c) for c in run.calls))
        self.assertNotIn(KEY, (self.root / "state/station.json").read_text())

    @unittest.skipUnless(os.name == "posix", "real file modes")
    def test_a_readable_key_file_is_refused(self):
        S.key_path(self.root).parent.mkdir(mode=0o700)
        S.key_path(self.root).write_text(KEY)
        S.key_path(self.root).chmod(0o644)
        run = FakeSystemd()
        self.assertEqual(self.sync(run), "station:blocked:pair_key_invalid")
        self.assertEqual(run.started(), [])


class Lines(Base):
    PATTERNS = {
        "STATION": r"DECKAI_TINYROVER_STATION boot=[0-9a-f]{12} unit=\w+ pid=\d+ started=\d+ bind=([\d.]+|none):8765 "
                   r"remote_drive=off( gate=\w+)?",
        "WATCHER": r"DECKAI_TINYROVER_WATCHER boot=[0-9a-f]{12} unit=\w+ pid=\d+ started=\d+ net=private( gate=\w+)?",
        "LINK": r"DECKAI_TINYROVER_LINK session=\d+ epoch=[0-9a-f]{16} peer=[\d.]+ connected=\d+",
        "FRAME": r"DECKAI_TINYROVER_FRAME n=[1-5] session=\d+ seq=\d+ sha256=[0-9a-f]{16} bytes=\d+ active=STOP match=ok"
                 r"( first_frame_ms=\d+)?",
        "REJECT": r"DECKAI_TINYROVER_REJECT pid=\d+ counts=(\w+:\d+)(,\w+:\d+)*",
    }

    def test_formats_and_lengths(self):
        props = {"ActiveState": "active", "MainPID": "4321987", "ExecMainStartTimestampMonotonic": "4000000"}
        texts = [S.station_line("b" * 12, props, {"argv": ["--no-remote-drive"], "bind": "192.168.100.200"},
                                now=lambda: 1766300000.0, mono=lambda: 10.0),
                 S.station_line("b" * 12, {"ActiveState": "inactive"}, {}, "acceptance_checks_incomplete"),
                 S.watcher_line("b" * 12, props, now=lambda: 1766300000.0, mono=lambda: 10.0),
                 S.watcher_line("b" * 12, {}, "external_power_required"),
                 S.link_line(4294967295, "ab" * 8, "192.168.100.201", 1766300000),
                 S.frame_line(1, 4294967295, 99999999, "ab" * 32, 15000, 123456),
                 S.frame_line(3, 7, 12, "cd" * 32, 9000),
                 S.reject_line(4321987, {"stale": 3, "active_not_stop": 12, "sha_mismatch": 1})]
        self.assertIn("started=1766299994 bind=192.168.100.200:8765", texts[0])
        for text in texts:
            kind = text.split()[0].rsplit("_", 1)[1]
            self.assertRegex(text, "^" + self.PATTERNS[kind] + "$")
            self.assertLessEqual(len(text), 200)
            self.assertTrue(text.isascii())
        self.assertNotIn("first_frame_ms", texts[-2])
        self.assertTrue(texts[0].endswith("remote_drive=off"))
        drive = S.station_line("b" * 12, props, {"argv": [], "bind": BIND})
        self.assertIn("remote_drive=UNKNOWN", drive)  # never claims off without the flag


def jpeg(seq, size=(320, 240), mode="L"):
    """A real JPEG like the CoreS3's: 320x240 grayscale; the seq is drawn in so every frame differs."""
    import io
    from PIL import Image
    im = Image.new(mode, size, 0)
    im.putpixel((seq % size[0], 0), 255 if mode == "L" else (255, 255, 255))
    out = io.BytesIO()
    im.save(out, "JPEG")
    return out.getvalue()


def step(seq, session=7, epoch="0123456789abcdef", active="STOP", fresh="fresh", data=None, sha=None,
         image_seq=None, after=None, age=40_000_000):
    """One /state frame (the station's dict(self.last)), the /image answer, and the /state read after it."""
    data = jpeg(seq) if data is None else data
    before = {"type": "frame", "session": session, "epoch": epoch, "seq": seq, "active": active, "fresh": fresh,
              "age_upper_ns": age, "mode": "LOCAL", "arm": 0, "capture_us": 1000 + seq,
              "sha256": sha or __import__("hashlib").sha256(data).hexdigest(), "gap": 0}
    return {"before": before, "image": (seq if image_seq is None else image_seq, data),
            "after": before if after is None else dict(before, **after)}


class FakeConsole:
    """/state, /image, /state per step, as the station answers them."""

    def __init__(self, steps):
        self.steps, self.i, self.last, self.calls = list(steps), -1, None, []

    def __call__(self, path, ui):
        self.calls.append((path, ui))
        if path == "/image":
            self.last = path
            seq, data = self.steps[self.i]["image"]
            return {"X-Frame": str(seq)}, data
        if self.last == "/image":
            frame = self.steps[self.i]["after"]
        else:
            self.i += 1
            frame = self.steps[self.i]["before"] if self.i < len(self.steps) else {}
        self.last = path
        return {}, json.dumps({"frame": frame, "camera": "live"}).encode()


def needs_pil(test):
    try:
        import PIL  # noqa: F401
    except ImportError:
        return unittest.skip("Pillow (Home has python-pillow)")(test)
    return test


class Evidence(Base):
    def setUp(self):
        super().setUp()
        (self.root / "state/ui-token").write_text(UI)
        (self.root / "captures" / "1766300000123456789-0123456789abcdef-7").mkdir()
        (self.proc / "tcp").write_text(
            "  sl  local_address rem_address   st\n"
            f"   0: {S.hex_ipv4(BIND)}:223D {S.hex_ipv4('192.168.1.60')}:C350 01\n")
        self.patcher = patch.object(T, "private_write", side_effect=lambda p, d: (
            Path(p).parent.mkdir(parents=True, exist_ok=True), Path(p).write_text(json.dumps(d))))
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def collect(self, steps, pid=4001):
        console = FakeConsole(steps)
        S.evidence(self.root, pid, "b" * 12, 5_000_000, BIND, self.lines.append, start_thread=False)
        done = S.collect(self.root, pid, 5_000_000, BIND, get=console, sleep=lambda s: None, mono=lambda: 6.5,
                         proc=self.proc, alive=lambda p: True, emit=self.lines.append, rounds=len(steps) + 1)
        return done, console

    def receipts(self, pid=4001):
        return json.loads(S.receipts_path(self.root, "b" * 12, pid).read_text())

    def frames(self):
        return [l for l in self.lines if "_FRAME " in l]

    @needs_pil
    def test_link_and_three_bound_frames_with_full_receipts(self):
        done, console = self.collect([step(5), step(5), step(6), step(9), step(12)])
        self.assertTrue(done)
        link = [l for l in self.lines if "_LINK " in l]
        self.assertEqual(link, ["DECKAI_TINYROVER_LINK session=7 epoch=0123456789abcdef peer=192.168.1.60 "
                                "connected=1766300000"])
        frames = self.frames()
        self.assertEqual([re.search(r"seq=(\d+)", f).group(1) for f in frames], ["5", "6", "9"])
        self.assertTrue(all(f.endswith(("active=STOP match=ok", "first_frame_ms=1500")) for f in frames))
        self.assertIn("active=STOP match=ok first_frame_ms=1500", frames[0])
        self.assertTrue(all(" session=7 " in f for f in frames))
        self.assertEqual(console.steps[console.i]["before"]["seq"], 9)  # stopped after three frames
        receipt = [l for l in self.lines if "_RECEIPT " in l]
        shas = [r["sha256"][:8] for r in self.receipts()["accepted"]]
        self.assertEqual(len(receipt), 1)       # the new station's kept proof, as soon as it is complete
        self.assertIn(f" session=7 accepted=3 frames=5:{shas[0]},6:{shas[1]},9:{shas[2]} active=STOP match=ok",
                      receipt[0])
        book = self.receipts()
        self.assertEqual([r["seq"] for r in book["accepted"]], [5, 6, 9])
        for r in book["accepted"]:
            self.assertRegex(r["sha256"], "^[0-9a-f]{64}$")
            self.assertEqual(r["sha256"], r["state_before"]["sha256"])
            self.assertEqual((r["session"], r["epoch"], r["active"], r["image_seq"]),
                             (7, "0123456789abcdef", "STOP", r["seq"]))
            self.assertEqual(r["bytes"], len(jpeg(r["seq"])))
            self.assertIn("t_ms", r)
            self.assertEqual(r["state_after"], r["state_before"])
        raw = S.receipts_path(self.root, "b" * 12, 4001).read_bytes()
        self.assertNotIn(b"JFIF", raw)          # no image data
        self.assertNotIn(KEY.encode(), raw)
        self.assertNotIn(UI.encode(), raw)      # nor the console token
        self.assertEqual(S.receipts_path(self.root, "b" * 12, 4001).parent, self.root / "state" / "stage-b")
        self.assertTrue(all(ui == UI for _p, ui in console.calls))
        self.assertTrue(all(p in ("/state", "/image") for p, _ui in console.calls))

    @needs_pil
    def test_every_broken_binding_is_rejected_and_never_counted(self):
        old = jpeg(57)
        bad = [
            ("seq_mismatch", step(2, session=8, data=old, image_seq=57)),       # old-session picture after a reconnect
            ("sha_mismatch", step(3, session=8, data=old,                       # its seq matches, the bytes do not
                                  sha=__import__("hashlib").sha256(jpeg(3)).hexdigest())),
            ("state_changed", step(4, session=8, after={"session": 9})),        # the after-read is another session
            ("seq_mismatch", step(5, session=8, image_seq=6)),
            ("sha_mismatch", step(6, session=8, sha="0" * 64)),
            ("active_not_stop", step(7, session=8, active="F")),
            ("stale", step(8, session=8, fresh="expired")),
            ("stale", step(9, session=8, fresh="no_sync")),
            ("stale", step(10, session=8, age=300_000_000)),
            ("image_invalid", step(11, session=8, data=jpeg(11, mode="RGB"))),  # not grayscale
            ("image_invalid", step(12, session=8, data=jpeg(12, size=(160, 120)))),
            ("image_invalid", step(13, session=8, data=b"\xff\xd8not a jpeg\xff\xd9")),
        ]
        good = [step(20, session=8), step(21, session=8), step(19, session=8), step(22, session=8)]
        done, _console = self.collect([b for _r, b in bad] + good)
        self.assertTrue(done)
        book = self.receipts()
        self.assertEqual([r["reason"] for r in book["rejected"]], [r for r, _b in bad] + ["seq_not_increasing"])
        self.assertEqual([r["seq"] for r in book["accepted"]], [20, 21, 22])
        self.assertEqual(book["counts"], {"seq_mismatch": 2, "sha_mismatch": 2, "state_changed": 1,
                                          "active_not_stop": 1, "stale": 3, "image_invalid": 3,
                                          "seq_not_increasing": 1})
        self.assertEqual([re.search(r"seq=(\d+)", f).group(1) for f in self.frames()], ["20", "21", "22"])
        self.assertTrue(any(l.startswith("DECKAI_TINYROVER_REJECT pid=4001 counts=") for l in self.lines))
        self.assertTrue(all(len(l) <= 200 for l in self.lines))

    def test_a_frame_from_another_session_than_the_link_is_rejected(self):
        before = step(3, session=7, data=b"x")["before"]
        get = Mock(side_effect=AssertionError("no image read for a foreign session"))
        reason, receipt = S.frame_check(get, UI, before, ["8", "0123456789abcdef"], 0, 10)
        self.assertEqual((reason, receipt["result"], receipt["session"]), ("session_mismatch", "rejected", 7))

    @needs_pil
    def test_a_reconnect_before_the_third_frame_starts_the_count_again(self):
        done, _c = self.collect([step(5), step(6), step(1, session=8), step(2, session=8), step(3, session=8)])
        self.assertTrue(done)
        self.assertEqual(len([l for l in self.lines if "_LINK " in l]), 2)
        self.assertEqual([re.search(r"n=(\d) session=\d+ seq=(\d+)", f).groups() for f in self.frames()],
                         [("1", "5"), ("2", "6"), ("1", "1"), ("2", "2"), ("3", "3")])

    @needs_pil
    def test_a_home_restart_reprints_the_kept_evidence_and_a_new_pid_starts_fresh(self):
        self.collect([step(1), step(2), step(3)])
        kept = list(self.lines)
        self.lines.clear()
        S._SHOWN.clear()  # a new Home process
        self.assertIsNone(S.evidence(self.root, 4001, "b" * 12, 5_000_000, BIND, self.lines.append,
                                     start_thread=False))
        self.assertEqual(self.lines, [l for l in kept if "_REJECT " not in l and "_RECEIPT " not in l])
        self.lines.clear()
        S.evidence(self.root, 4002, "b" * 12, 5_000_000, BIND, self.lines.append, start_thread=False)
        self.assertEqual(self.lines, [])
        self.assertEqual(json.loads(S.evidence_path(self.root).read_text())["frames"], [])


class Reboot(Base):
    def setUp(self):
        super().setUp()
        self.write(f"acceptance-{RUNKEY}.json", full_pass())

    def test_after_a_reboot_home_sync_starts_station_then_watcher_with_no_tap(self):
        run = FakeSystemd()
        self.sync(run, boot="b00700000001")
        run = FakeSystemd(pid=100)  # reboot: transient units are gone, a new boot id
        S._SHOWN.clear()
        self.lines.clear()
        self.assertEqual(self.sync(run, boot="b00700000002", now=5000.0), "station:started")
        self.assertEqual(run.started(), [S.STATION_UNIT, S.WATCH_UNIT])
        self.assertTrue(self.lines[0].startswith("DECKAI_TINYROVER_STATION boot=b00700000002 unit=active pid=101"))
        self.assertTrue(self.lines[1].startswith("DECKAI_TINYROVER_WATCHER boot=b00700000002 unit=active pid=102"))
        self.assertEqual(json.loads(S.evidence_path(self.root).read_text())["pid"], 101)

    def test_a_home_restart_keeps_the_units_and_prints_the_lines_again(self):
        run = FakeSystemd()
        self.sync(run)
        first = list(self.lines)
        self.sync(run, now=1030.0)
        self.assertEqual(self.lines, first)  # unchanged: not printed again in the same Home process
        S._SHOWN.clear()
        self.sync(run, now=1060.0)
        self.assertEqual(self.lines[2:4], first[:2])
        self.assertEqual(run.started(), [S.STATION_UNIT, S.WATCH_UNIT])

    def test_a_station_that_ended_is_restarted_after_the_retry_wait(self):
        run = FakeSystemd()
        self.sync(run)
        run.units.pop(S.STATION_UNIT)
        self.assertEqual(self.sync(run, now=1030.0), "station:retry_later")
        self.assertEqual(self.sync(run, now=1000.0 + S.STATION_RETRY), "station:started")

    def test_home_loop_keeps_syncing_the_station_after_stage_a_is_done(self):
        if sys.platform == "win32":
            self.skipTest("home_standby imports fcntl (Linux only)")
        import home_standby
        import tinyrover_probe
        sleeps = []
        with patch.object(tinyrover_probe, "log_probe"), \
             patch.object(T, "sync", side_effect=["waiting:x", "done", "done"]), \
             patch.object(S, "sync") as station, patch("builtins.print"):
            home_standby.tinyrover_loop(self.home, Path("app.pyz"), "a" * 64, sleep=sleeps.append, rounds=3)
        self.assertEqual(station.call_count, 3)
        self.assertEqual(sleeps, [60, 300, 30, 30])


class RestartOp(Base):
    def setUp(self):
        super().setUp()
        self.write(f"acceptance-{RUNKEY}.json", full_pass())

    def test_the_signed_member_restarts_only_the_station_once_per_nonce(self):
        run = FakeSystemd()
        self.sync(run)
        station, watcher = run.units[S.STATION_UNIT]["MainPID"], run.units[S.WATCH_UNIT]["MainPID"]
        S._SHOWN.clear()  # the release carrying the member starts a new Home
        self.lines.clear()
        self.assertEqual(self.sync(run, now=1010.0, block={"restart_station": "c0ffee01"}), "station:started")
        self.assertEqual(self.lines[0], "DECKAI_TINYROVER_OP restart_station=c0ffee01 result=stopped")
        self.assertNotEqual(run.units[S.STATION_UNIT]["MainPID"], station)
        self.assertEqual(run.units[S.WATCH_UNIT]["MainPID"], watcher)  # only the station
        self.assertIn(["/usr/bin/systemctl", "--user", "stop", S.STATION_UNIT], run.calls)
        self.assertNotIn(["/usr/bin/systemctl", "--user", "stop", S.WATCH_UNIT], run.calls)
        new = run.units[S.STATION_UNIT]["MainPID"]
        self.assertEqual(json.loads(S.evidence_path(self.root).read_text()),
                         {"pid": int(new), "boot": "b00700000001", "link": [], "frames": [], "seq": 0,
                          "session": None, "last_key": None})  # a fresh LINK + FRAME set is collected for the new process
        S._SHOWN.clear()  # the next Home start with the same release: not applied again
        self.lines.clear()
        self.sync(run, now=1100.0, block={"restart_station": "c0ffee01"})
        self.assertEqual(self.lines[0], "DECKAI_TINYROVER_OP restart_station=c0ffee01 result=already_applied")
        self.assertEqual(run.units[S.STATION_UNIT]["MainPID"], new)

    def test_two_home_starts_without_a_nonce_stop_and_start_nothing(self):
        run = FakeSystemd()
        self.sync(run)
        units, calls = {k: dict(v) for k, v in run.units.items()}, len(run.calls)
        for release, now in (("b" * 64, 2000.0), ("b" * 64, 2030.0), ("c" * 64, 3000.0), ("c" * 64, 3030.0)):
            if release != self.release:         # a new Home process, of another release
                S._SHOWN.clear()
                S._COLLECTORS.clear()
            self.release = release
            self.assertEqual(self.sync(run, now=now), "station:up")
        self.assertEqual(run.units, units)      # the same two processes
        self.assertEqual({c[2] for c in run.calls[calls:]}, {"show"})
        self.assertFalse(any("_OP " in line for line in self.lines))

    def test_the_restart_still_goes_through_the_gate(self):
        run = FakeSystemd()
        self.sync(run)
        self.write(f"acceptance-{RUNKEY}.json", full_pass(result="FAIL"))
        S._SHOWN.clear()
        self.assertEqual(self.sync(run, now=1010.0, block={"restart_station": "c0ffee02"}),
                         "station:blocked:acceptance_not_pass")
        self.assertEqual(run.units, {})

    def test_member_validation_and_builder(self):
        for bad in ({}, {"restart_station": "XYZ"}, {"restart_station": "abc"}, {"restart_station": 1},
                    {"restart_station": "c0ffee01", "x": 1}, []):
            with self.assertRaises(ValueError):
                S.check_release_block(bad)
        self.assertEqual(S.apply_restart(self.launcher, self.root, FakeSystemd(), {"restart_station": "no"}),
                         "DECKAI_TINYROVER_OP restart_station=invalid result=refused")
        self.assertIsNone(S.apply_restart(self.launcher, self.root, FakeSystemd(), {}))
        try:
            from build_home_standby import tinyrover_members
        except ImportError as exc:
            self.skipTest(f"build_home_standby not importable here: {exc}")
        self.assertEqual(tinyrover_members(), {})
        self.assertEqual(json.loads(tinyrover_members("c0ffee01")[S.RELEASE_MEMBER]), {"restart_station": "c0ffee01"})


class Watcher(Base):
    def run_watch(self, isolated=True):
        execve = Mock()
        with patch.object(T, "private_write", side_effect=lambda p, d: Path(p).write_text(json.dumps(d))):
            S.run_watch(self.home, self.root, execve=execve, isolated=lambda: isolated)
        return execve

    def test_the_unit_checks_the_gate_and_isolation_before_exec(self):
        with self.assertRaises(T.Stop) as caught:
            self.run_watch()
        self.assertEqual(caught.exception.args[0], "acceptance_missing")
        self.write(f"acceptance-{RUNKEY}.json", full_pass())
        with self.assertRaises(T.Stop) as caught:
            self.run_watch(isolated=False)
        self.assertEqual(caught.exception.args[0], "network_isolation_unavailable")
        with patch("builtins.print"):
            execve = self.run_watch()
        path, argv, env = execve.call_args.args
        self.assertEqual(argv[2:4], [str(self.root / "src" / SNAP / T.PACKAGE / "host/donkey_queue.py"), "--db"])
        self.assertIn("watch", argv)
        self.assertEqual(env["HOME"], str(self.root / "tmp"))
        self.assertEqual(env["TF_NUM_INTRAOP_THREADS"], "2")
        self.assertEqual(json.loads((self.root / "state/routes.json").read_text()), S.ROUTES)

    def test_run_op_dispatches_watch_after_the_store_and_release_checks(self):
        import types
        import model_storage
        release = types.ModuleType("app_release")
        release.verified_launcher = Mock()
        stat_ = types.SimpleNamespace(st_mode=0o40700, st_uid=1000)
        with patch.dict(sys.modules, {"app_release": release}), \
             patch.object(model_storage, "TINYROVER_MOUNT", self.root), \
             patch.object(T.os, "lstat", Mock(return_value=stat_)), \
             patch.object(T.os, "geteuid", return_value=1000, create=True), \
             patch.object(S, "run_watch", side_effect=T.Stop("acceptance_missing")) as watch, \
             patch("builtins.print") as out:
            code = T.run_op(self.launcher, "watch", "a" * 64, self.root.as_posix(), home=self.home)
        self.assertEqual(code, 3)
        watch.assert_called_once()
        self.assertEqual(watch.call_args.args, (self.home, self.root))
        self.assertTrue(callable(watch.call_args.kwargs["read"]))   # F2: the verified launcher's pins name the snapshot
        release.verified_launcher.assert_called_once()
        self.assertIn("reason=acceptance_missing", out.call_args.args[0])
        self.assertFalse((self.root / "state/last.json").exists())  # Stage A's status is not touched



class WatcherEnd(Base):
    """12/23: the watcher went active -> failed gate=retry_later -> active with a new pid, with no exit code in the
    journal. Every end of a watcher Home saw is now one END line: how it ended, who stopped it, what happens next."""
    END = re.compile(r"DECKAI_TINYROVER_WATCHER_END boot=[0-9a-f]{12} pid=\d+ result=[\w-]+ status=\w+ by=[\w:-]+ "
                     r"up_s=-?\d+ next=\w+")

    def start(self):
        self.write(f"acceptance-{RUNKEY}.json", full_pass())
        run = FakeSystemd()
        self.sync(run, now=1000.0)
        self.assertEqual(run.started(), [S.STATION_UNIT, S.WATCH_UNIT])
        return run

    def ends(self):
        found = [l for l in self.lines if "_WATCHER_END " in l]
        for text in found:
            self.assertRegex(text, self.END)
            self.assertLessEqual(len(text), S.MAX_LINE)
        return found

    def test_a_planned_stop_by_keep_is_clean_and_named(self):
        run = self.start()
        pid = run.units[S.WATCH_UNIT]["MainPID"]
        S.stop_watcher(run, "keep")         # tinyrover_keep.quiet_watcher; with SuccessExitStatus=143 the unit is gone
        self.sync(run, now=1400.0)
        self.assertEqual(self.ends(), [f"DECKAI_TINYROVER_WATCHER_END boot=b00700000001 pid={pid} result=clean "
                                       f"status=na by=keep up_s=405 next=restarted"])
        self.assertEqual(run.started().count(S.WATCH_UNIT), 2)
        self.sync(run, now=1430.0)
        self.assertEqual(len(self.ends()), 1)       # once per process

    def test_the_old_unit_shows_the_planned_143_as_a_failure_by_keep(self):
        run = self.start()
        run.units[S.WATCH_UNIT] = {"ActiveState": "failed", "Result": "exit-code", "ExecMainCode": "1",
                                   "ExecMainStatus": "143", "MainPID": "0"}
        S._SHOWN["watch_by"] = "keep"
        self.sync(run, now=1060.0)          # 60 s after its start (the unit says 65): Home waits, as on 12/23
        end, = self.ends()
        self.assertIn("result=exit-code status=143 by=keep up_s=65 next=retry_in_240s", end)
        self.assertIn("unit=failed pid=0 started=0 net=private gate=retry_later", self.lines[-1])

    def test_a_crash_stays_a_failure_with_its_status_and_no_one_named(self):
        run = self.start()
        run.units[S.WATCH_UNIT] = {"ActiveState": "failed", "Result": "exit-code", "ExecMainCode": "1",
                                   "ExecMainStatus": "1", "MainPID": "0"}     # a traceback in donkey_queue.py
        self.sync(run, now=1500.0)
        end, = self.ends()
        self.assertIn("result=exit-code status=1 by=none up_s=505 next=restarted", end)
        run.units[S.WATCH_UNIT] = {"ActiveState": "failed", "Result": "signal", "ExecMainCode": "2",
                                   "ExecMainStatus": "9", "MainPID": "0"}     # killed, e.g. MemoryMax
        self.sync(run, now=1530.0)
        self.assertIn("result=signal status=9 by=none up_s=535 next=retry_in_270s", self.ends()[-1])

    def test_a_gate_stop_and_the_cleaning_hold_are_named(self):
        run = self.start()
        self.sync(run, wgates=lambda h, r: "external_power_required", now=1030.0)
        self.assertIn("result=clean status=na by=gate:external_power_required up_s=35 next=external_power_required",
                      self.ends()[-1])
        import tinyrover_learn as L
        self.addCleanup(L.CLEANING.clear)
        self.sync(run, now=1400.0)
        L.CLEANING.set()                    # Keep has more to delete: the watcher stays stopped meanwhile
        self.sync(run, now=1430.0)
        self.assertIn("by=gate:cleaning up_s=435 next=cleaning", self.ends()[-1])
        self.sync(run, now=1460.0)
        self.assertEqual(run.started().count(S.WATCH_UNIT), 2)
        self.assertIn("gate=cleaning", self.lines[-1])
        L.CLEANING.clear()
        self.sync(run, now=1730.0)
        self.assertEqual(run.started().count(S.WATCH_UNIT), 3)


def models_panel():
    """models_panel imports the Linux Wi-Fi panel only for contains(); a stand-in lets it load anywhere."""
    try:
        import models_panel as P
    except ImportError:
        import types
        stub = types.ModuleType("wifi_panel")
        stub.contains = lambda box, x, y: box[0] <= x < box[0] + box[2] and box[1] <= y < box[1] + box[3]
        with patch.dict(sys.modules, {"wifi_panel": stub}):
            sys.modules.pop("models_panel", None)
            import models_panel as P
    return P


class PairingScreen(Base):
    def setUp(self):
        super().setUp()
        self.write(f"acceptance-{RUNKEY}.json", full_pass())
        S.key_path(self.root).parent.mkdir(mode=0o700)
        fd = os.open(S.key_path(self.root), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(KEY)
        S._READY["pairing"] = False
        self.addCleanup(S._READY.update, pairing=False)
        self.P = models_panel()
        import collections
        backend = Mock(RESERVE=1 << 30)
        backend.view.return_value = {"storage": "sd", "free": 1, "power": True, "status": None,
                                     "ssd_reason": None, "ssd_candidate": None, "rows": []}
        lan = Mock()
        lan.view.return_value = {"enabled": False, "key": None, "state": "off", "address": None, "port": None}
        self.panel = self.P.ModelsPanel(home=self.home, release=self.release, invocation="b" * 32,
                                        launcher=self.launcher, backend=backend, lan=lan, rover=S)
        self.panel.colors = collections.defaultdict(lambda: (0, 0, 0))
        self.patches = [patch.object(T, "store", return_value=self.root),
                        patch.object(T, "next_step", return_value=("done", RUNKEY)),
                        patch.object(S, "wifi_address", return_value=BIND),
                        patch.object(self.P, "log_ssd_diagnostic")]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def drawn(self):
        import home_theme
        out = []
        self.panel.render_lan(lambda x, y, text, *a: out.append(text), lambda *a: None,
                              lambda name: home_theme.STRINGS[name]["en"], lambda t, s: len(t) * s)
        return out

    def poll(self, now):
        self.panel.next_poll = 0.0
        return self.panel.poll(now)

    def test_one_tap_pairs_only_after_the_number_is_confirmed_here(self):
        import asyncio
        import rover_ble
        self.sync(FakeSystemd())  # Home's station sync: full PASS and the key file exist
        sent, asked = [], threading.Event()

        async def send(data, say, stop, compare):
            say("pairing")
            answers = []
            compare("012345", answers.append)
            asked.set()
            while not answers:
                await asyncio.sleep(0.01)
            if not answers[0]:
                raise rover_ble.PairError("declined")
            say("sending")
            sent.append(data)
        real = rover_ble.Pairing
        pair, yes = ("pair", None), ("pair_yes", None)

        def tap(now):
            asked.clear()
            self.panel.act(pair, now=now)
            self.assertTrue(asked.wait(5))
            self.poll(now)
        with patch("builtins.print") as out, patch.object(
                rover_ble, "Pairing", lambda reveal: real(reveal, lambda: ("Home", "secret-pass"), send)):
            self.poll(0.0)
            self.assertIn((self.P.PAIR_BUTTON, pair), self.panel.controls())
            self.panel.act(pair, local=False, now=1.0)     # remote input never acts
            self.assertIsNone(self.panel.pairing)
            tap(2.0)
            self.assertEqual(self.panel.message, "tr_compare")
            self.assertIn("012 345", self.drawn())
            self.assertIn((self.P.LAN_BUTTON, yes), self.panel.controls())
            self.assertNotIn(("lan", None), [a for _b, a in self.panel.controls()])
            self.panel.act(yes, local=False, now=2.5)
            self.assertEqual(self.panel.pairing.state, "compare")
            first = self.panel.pairing
            self.panel.act(pair, now=3.0)                  # cancel
            first.thread.join(5)
            self.assertEqual((first.state, sent), ("failed_declined", []))
            tap(4.0)
            second = self.panel.pairing
            self.panel.leave()                             # leaving the screen declines too
            second.thread.join(5)
            self.assertEqual((second.state, sent), ("failed_declined", []))
            tap(5.0)
            self.panel.act(yes, now=6.0)
            self.panel.pairing.thread.join(5)
            self.poll(7.0)
            self.assertEqual(self.panel.message, "tr_saved")
            self.assertEqual(sent, [f"Home\nsecret-pass\n{BIND}\n{KEY}\n".encode()])
            visible = " ".join(self.drawn()) + repr(self.panel.key())
            self.assertTrue(self.poll(5.0 + self.P.PAIR_NOTE_SECONDS + 9))
            self.assertIsNone(self.panel.pairing)
        for text in [visible] + [str(c) for c in out.call_args_list] + self.lines:
            for secret in (KEY, "secret-pass"):
                self.assertNotIn(secret, text)

    def test_no_button_and_no_reveal_unless_stage_a_passed_and_the_key_exists(self):
        self.write(f"acceptance-{RUNKEY}.json", full_pass(result="FAIL"))
        self.sync(FakeSystemd())
        self.assertFalse(S.pairing_ready())
        self.poll(0.0)
        self.assertNotIn(("pair", None), [a for _b, a in self.panel.controls()])
        with self.assertRaises(T.Stop):
            S.reveal(self.home, self.launcher, read=Mock())
        # Ready went stale (the record changed after the last sync): the second tap re-checks and refuses.
        S._READY["pairing"] = True
        self.poll(1.0)
        with patch("builtins.print"), patch("rover_ble.provision") as send:
            self.panel.act(("pair", None), now=2.0)
            self.panel.pairing.thread.join(5)
        send.assert_not_called()
        self.assertTrue(self.panel.pairing.state.startswith("failed_"))
        self.write(f"acceptance-{RUNKEY}.json", full_pass())
        S.key_path(self.root).unlink()
        S._SHOWN.clear()
        self.sync(FakeSystemd(), address=lambda: None)  # no station start: the key is not made here
        self.assertFalse(S.pairing_ready())


class Receipts(unittest.TestCase):
    def test_the_newest_four_files_in_short_lines_without_anything_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(S.receipt_lines(root), [])
            folder = root / "state/stage-b"
            folder.mkdir(parents=True)

            def row(seq, active="STOP", session=4294967295, said=None):
                sha = f"{seq:08x}" * 8
                return {"seq": seq, "sha256": sha, "session": session, "active": active,
                        "state_before": {"peer": "192.168.1.60", "token": "secret", "sha256": said or sha}}
            for i, accepted in enumerate(([row(9)], [row(8, session=6)] + [row(n) for n in range(1, 6)],
                                          [row(7, said="0" * 64), row(8, "F")], [], [row(4)])):
                path = folder / f"receipts-9b701cd7d446-{1000 + i}.json"
                path.write_text(json.dumps({"schema": 1, "accepted": accepted, "rejected": [], "counts": {}}))
                os.utime(path, (1_797_900_000 + i, 1_797_900_000 + i))
            (folder / "receipts-9b701cd7d446-1003.json").write_text("{")
            os.utime(folder / "receipts-9b701cd7d446-1003.json", (1_797_900_003, 1_797_900_003))
            lines = S.receipt_lines(root)
        self.assertEqual([line.split(" pid=")[1].split()[0] for line in lines], ["1004", "1003", "1002", "1001"])
        for line, end in zip(lines, ("session=4294967295 accepted=1 frames=4:00000004 active=STOP match=ok",
                                     "session=none accepted=0 frames=none active=no match=no",      # cut short on disk
                                     "frames=7:00000007,8:00000008 active=no match=no",
                                     "accepted=5 frames=3:00000003,4:00000004,5:00000005 active=STOP match=ok")):
            self.assertTrue(line.endswith(end), line)       # only the last session's frames are named
            self.assertLess(len(line), 240)
            for private in ("192.168", "secret", "0000000300000003"):
                self.assertNotIn(private, line)

    def test_the_session_the_station_names_now(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "state").mkdir()
            never = Mock(side_effect=AssertionError)
            self.assertIsNone(S.session_line(root, 4001, never))         # no console token yet: nothing is asked
            (root / "state/ui-token").write_text(UI)
            get = Mock(return_value=({}, json.dumps({"frame": {
                "session": 77, "seq": 12, "active": "STOP", "fresh": "fresh"}}).encode()))
            self.assertEqual(S.session_line(root, 4001, get),
                             "DECKAI_TINYROVER_SESSION pid=4001 session=77 seq=12 active=STOP fresh=fresh")
            get.assert_called_once_with("/state", UI)
            for answer in (Mock(side_effect=OSError), Mock(return_value=({}, b"{}")), Mock(return_value=({}, b"["))):
                self.assertIsNone(S.session_line(root, 4001, answer))


class Net(unittest.TestCase):
    def test_proc_net_parsing(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp)
            (proc / "tcp").write_text(
                "  sl  local_address rem_address   st\n"
                f"   0: {S.hex_ipv4(BIND)}:223D {S.hex_ipv4('192.168.1.60')}:C350 01\n"
                f"   1: {S.hex_ipv4('127.0.0.1')}:2253 00000000:0000 0A\n")
            self.assertEqual(S.hex_ipv4("192.168.1.10"), "0A01A8C0")
            self.assertEqual(S.peer(BIND, proc=proc), "192.168.1.60")
            self.assertIsNone(S.peer("192.168.1.51", proc=proc))
            self.assertFalse(S.port_busy(proc=proc))
            self.assertTrue(S.port_busy(8787, proc=proc))


class Surface(unittest.TestCase):
    def test_no_drive_path(self):
        text = (HERE / "tinyrover_station.py").read_text(encoding="utf-8")
        for word in ("/input", "allow-drive", "allow_drive", "MOVE", "POST", "0.0.0.0\"", "/bench", "freeze"):
            self.assertNotIn(word, text)

    def test_shipped_in_home(self):
        if sys.platform == "win32":
            self.skipTest("home_standby imports fcntl (Linux only)")
        import home_standby
        self.assertIn("tinyrover_station.py", home_standby.MODEL_FETCH_MEMBERS)


if __name__ == "__main__":
    unittest.main()


class ReviewF2(Base):
    """Review integrate-3 F2: the station and watcher run the snapshot the current build's key accepted, and a
    manual-drive build leaves the default build's state as it was, so a rollback finds it unchanged."""

    def setUp(self):
        super().setUp()
        self.write(f"acceptance-{RUNKEY}.json", full_pass())

    def test_the_station_runs_the_keys_snapshot_whatever_env_json_says(self):
        other = "fec654b0c8af-" + "2" * 12      # e.g. the manual build's snapshot, left by its provision
        host = self.root / "src" / other / T.PACKAGE / "host"
        host.mkdir(parents=True)
        (host / "station.py").write_text("# other")
        (host / "donkey_queue.py").write_text("# other")
        self.write("env.json", {"env_id": ENV, "env": ENV, "snapshot": other})
        run = FakeSystemd()
        self.sync(run)
        argv = self.station_argv(run)
        self.assertIn(str(self.root / "src" / SNAP / T.PACKAGE / "host" / "station.py"), argv)
        self.assertFalse([a for a in argv if other in a])

    def test_the_manual_build_marks_its_watcher_so_any_other_build_restarts_it(self):
        with patch.object(S, "manual_hold", return_value=True):
            self.assertEqual(S.watch_version(), f"{S.WATCH_VERSION}-manual")
        with patch.object(S, "manual_hold", return_value=False):
            self.assertEqual(S.watch_version(), S.WATCH_VERSION)
        # A watcher the manual build started: the default build (and the older release's bare number) renews it.
        run = FakeSystemd()
        self.sync(run)
        self.write("watch.json", {"started_at": 900, "boot": "b00700000001", "version": f"{S.WATCH_VERSION}-manual"})
        before = len([c for c in run.calls if c[0].endswith("systemd-run") and S.WATCH_UNIT in c])
        self.sync(run, now=1100.0)
        after = [c for c in run.calls if c[0].endswith("systemd-run") and S.WATCH_UNIT in c]
        self.assertEqual(len(after), before + 1)
        self.assertEqual(json.loads((self.root / "state/watch.json").read_text())["version"], S.WATCH_VERSION)

    def test_manual_argv_keeps_no_remote_drive_and_adds_only_manual_hold(self):
        env = {"env_id": ENV, "env": ENV, "snapshot": SNAP}
        plain = S.station_command(self.root, env, BIND, manual=False)
        manual = S.station_command(self.root, env, BIND, manual=True)
        self.assertEqual(manual, plain + ["--manual-hold"])
        for argv in (plain, manual):
            self.assertIn("--no-remote-drive", argv)
            for refused in ("--allow-drive", "--shadow", "--teacher"):
                self.assertNotIn(refused, argv)
        with patch.object(S, "manual_hold", return_value=False):
            self.assertNotIn("--manual-hold", S.station_command(self.root, env, BIND))
