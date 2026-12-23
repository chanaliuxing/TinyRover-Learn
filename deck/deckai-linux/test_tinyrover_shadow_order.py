"""The signed shadow-diagnostic order (tinyrover_shadow_order) against the fake station, and its package members.

The units run in-process (the injected systemd-run calls tinyrover_still.run / tinyrover_shadow_diag.run with a
fake model); TINYROVER_HOST is the TinyRover-Learn host/ directory as for test_tinyrover_shadow_diag.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
import urllib.request
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import tinyrover_shadow_diag as D  # noqa: E402
import tinyrover_shadow_order as O  # noqa: E402
import tinyrover_still as STILL  # noqa: E402
import test_tinyrover_shadow_diag as F  # noqa: E402

HOST = os.environ.get("TINYROVER_HOST")
NONCE, BOOT, RELEASE = "c0ffee0123456789", "48016bd44391", "a" * 64


def launcher(path, order=True):
    """A stage-b package always carries the scripts; the signed order only with --shadow-diag."""
    with zipfile.ZipFile(path, "w") as app:
        if order:
            app.writestr(O.MEMBER, json.dumps({"nonce": NONCE, "boot": BOOT}))
        for name in O.SCRIPTS:
            app.writestr(O.FOLDER + name, (HERE / name).read_bytes())
    return path


@unittest.skipUnless(HOST, "TINYROVER_HOST not set")
class Order(unittest.TestCase):
    def setUp(self):
        self.station = F.FakeStation()
        self.addCleanup(self.station.close)
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.home, self.root = self.tmp / "home", self.tmp / "store"
        for d in (self.home / ".deckai-managed", self.root / "state", self.root / "logs", self.root / "tmp"):
            d.mkdir(parents=True)
        (self.home / ".deckai-managed/managed.json").write_text(json.dumps({"current": RELEASE, "pending": None}))
        (self.root / "state/ui-token").write_text(F.TOKEN)
        (self.root / "state/station.json").write_text(json.dumps({"argv": ["station.py", "--no-remote-drive"]}))
        self.units, self.lines, self.talk = [], [], False
        self.gate = O.S.runtime_gate
        O.S.runtime_gate = lambda home, root: "talk_active" if self.talk else None
        self.addCleanup(setattr, O.S, "runtime_gate", self.gate)
        if os.name != "posix":      # Windows cannot open a directory to fsync it
            self.addCleanup(setattr, O, "sync_dir", O.sync_dir)
            O.sync_dir = lambda _path: None
        self.wait = (O.WAIT, O.POLL)
        O.WAIT, O.POLL = 0.5, 0.1
        self.addCleanup(lambda: (setattr(O, "WAIT", self.wait[0]), setattr(O, "POLL", self.wait[1])))

    def get(self, path, ui):
        request = urllib.request.Request(self.station.url + path, headers={"X-Station": ui})
        with urllib.request.urlopen(request, timeout=3) as response:
            return dict(response.headers.items()), response.read()

    def systemd_run(self, cmd, **_kw):
        """Record the unit; run still/diag in-process, briefly, against the fake station."""
        self.assertEqual(cmd[:3], ["/usr/bin/systemd-run", "--user", "--quiet"])
        unit, argv = cmd[cmd.index("--unit") + 1], cmd[cmd.index("--") + 1:]
        self.units.append((unit, argv))
        opt = lambda flag: argv[argv.index(flag) + 1]
        script = Path(argv[4] if argv[1] == "-B" else argv[3]).name
        if script == "tinyrover_still.py":
            self.assertEqual(opt("--seconds"), str(O.STILL_SECONDS))
            STILL.run(opt("--host"), self.station.url, opt("--out"), 1.5, allowed=())
        elif script == "tinyrover_shadow_diag.py":
            self.assertEqual(opt("--seconds"), str(O.SHADOW_SECONDS))
            D.run(opt("--host"), self.station.url, opt("--out"), 2.5, predict=F.fake_predict, model_sha="f" * 64,
                  allowed=())
        else:
            self.fail("unexpected unit " + script)
        self.assertIn("--wait", cmd)
        return types.SimpleNamespace(returncode=0)

    def order(self, path=None, boot=BOOT):
        return O.ShadowDiag(self.home, path or launcher(self.tmp / "app.pyz"), RELEASE, self.lines.append,
                            run=self.systemd_run, get=self.get, boot=lambda: boot, root=self.root,
                            runtime=("python3", HOST), sleep=lambda s: __import__("time").sleep(min(s, .1)))

    def test_runs_once_with_short_ascii_lines_and_only_gets(self):
        self.assertEqual(self.order().run(), "PASS")
        self.assertEqual([u for u, _ in self.units], [O.DIAG_UNIT, O.DIAG_UNIT])
        kinds = [line.split()[0] for line in self.lines]
        self.assertEqual(kinds, ["DECKAI_TINYROVER_STILL", "DECKAI_TINYROVER_STILL_TOF", "DECKAI_TINYROVER_STILL_BAD",
                                 "DECKAI_TINYROVER_SHADOW", "DECKAI_TINYROVER_SHADOW_ACT"])
        for line in self.lines:
            self.assertTrue(line.isascii() and len(line) <= O.MAX_LINE, line)
        self.assertIn("active_all_stop=1", self.lines[0])
        self.assertIn("front_valid=", self.lines[1])
        self.assertRegex(self.lines[2], r" front_bad=none rear_bad=no_echo:\d+$")     # the station sends rear -1
        self.assertIn("actions_sent=0 model=diag sha=ffffffffffff", self.lines[3])
        self.assertFalse(any("8788" in line for line in self.lines))
        self.assertEqual(self.station.bad, [])                       # zero non-GET requests
        self.assertTrue(set(self.station.gets) <= set(D.READS))
        still = self.lines[0]
        for log in (self.root / "logs" / f"still-diag-{NONCE}.jsonl", self.root / "logs" / f"shadow-diag-{NONCE}.jsonl"):
            self.assertTrue(log.is_file())
            if os.name == "posix":
                self.assertEqual(log.stat().st_mode & 0o777, 0o600)
        self.assertFalse(list(self.tmp.rglob("*.jpg")))
        receipt = json.loads((self.root / f"state/stage-b/shadow-diag-{NONCE}.json").read_text())
        self.assertEqual(receipt["state"], "PASS")
        # again: the nonce is spent, nothing runs
        self.units.clear()
        self.lines.clear()
        self.assertEqual(self.order().run(), "DONE_BEFORE")
        self.assertEqual((self.units, self.lines), ([], []))
        self.assertTrue(still)

    def test_refused_on_another_boot(self):
        self.assertEqual(self.order(boot="000000000000").run(), "REFUSED:wrong_boot")
        self.assertEqual(self.units, [])
        self.assertFalse((self.root / "state/stage-b").exists())
        self.assertIn("REFUSED:wrong_boot", self.lines[0])

    def test_gives_up_while_talk_is_active(self):
        self.talk = True
        self.assertEqual(self.order().run(), "GAVE_UP:talk_active")
        self.assertEqual(self.units, [])
        self.assertIn("GAVE_UP:talk_active", self.lines[0])
        self.assertEqual(self.station.bad, [])

    def test_gives_up_without_no_remote_drive(self):
        (self.root / "state/station.json").write_text(json.dumps({"argv": ["station.py"]}))
        self.assertEqual(self.order().run(), "GAVE_UP:remote_drive_unproven")
        self.assertEqual(self.units, [])

    def test_a_package_without_the_order_does_nothing(self):
        self.assertIsNone(self.order(launcher(self.tmp / "plain.pyz", order=False)).run())
        self.assertEqual((self.units, self.lines, self.station.gets), ([], [], []))

    def learner(self):
        import tinyrover_learn as L
        self.addCleanup(O.S._READY.pop, "launch", None)
        O.S._READY["launch"] = (launcher(self.tmp / "plain.pyz", order=False), RELEASE)
        runtime = O.S.runtime
        O.S.runtime = lambda root, env: ("python3", HOST)
        self.addCleanup(setattr, O.S, "runtime", runtime)
        return L.Learner(self.home, store=lambda: self.root, get=self.get, run=self.systemd_run, threads=False,
                         talking=lambda: self.talk)

    def wait_run(self):
        import time
        end = time.monotonic() + 30
        while O.RUNNING.locked() and time.monotonic() < end:
            time.sleep(0.1)
        self.assertFalse(O.RUNNING.locked())

    def test_the_learn_page_tap_runs_it_again_and_the_page_reads_it(self):
        learner = self.learner()
        learner.command("diag")
        self.assertEqual(learner.last, (True, None, "diag_started"))
        self.wait_run()
        self.assertEqual([u for u, _ in self.units], [O.DIAG_UNIT, O.DIAG_UNIT])
        self.assertEqual([line.split()[0] for line in self.lines], [])     # the tap's lines go to Home's journal
        self.assertFalse((self.root / "state/stage-b").exists())          # no receipt, no nonce
        seen = O.latest(self.root)
        self.assertFalse(seen["running"])
        self.assertEqual(seen["shadow"]["label"], O.LABEL)
        self.assertEqual(seen["shadow"]["summary"]["action_commands_sent"], 0)
        self.assertEqual(seen["shadow"]["last"]["status"], "prediction")
        self.assertTrue(seen["still"]["summary"]["active_all_stop"])
        self.assertEqual(self.station.bad, [])
        learner.command("diag")         # and again: a new pair of logs, still only GETs
        self.wait_run()
        self.assertEqual(len(list((self.root / "logs").glob("shadow-diag-local-*.jsonl"))) >= 1, True)
        self.assertEqual(self.station.bad, [])

    def test_the_tap_is_refused_while_talk_runs_or_remote_control_is_unproven(self):
        learner = self.learner()
        self.talk = True
        learner.command("diag")
        self.assertEqual(learner.last, (False, None, "talk"))
        self.talk = False
        (self.root / "state/station.json").write_text(json.dumps({"argv": ["station.py"]}))
        learner.command("diag")
        self.assertEqual(learner.last, (False, None, "diag_unsafe"))
        self.assertEqual(self.units, [])

    def test_the_tap_is_refused_while_a_run_goes_on(self):
        learner = self.learner()
        self.assertTrue(O.RUNNING.acquire(blocking=False))
        try:
            learner.command("diag")
        finally:
            O.RUNNING.release()
        self.assertEqual(learner.last, (False, None, "diag_running"))
        self.assertEqual(self.units, [])


class Tail(unittest.TestCase):
    def test_only_the_tail_is_read(self):
        with tempfile.TemporaryDirectory() as temp:
            logs = Path(temp) / "logs"
            logs.mkdir()
            rows = [json.dumps({"status": "prediction", "seq": i, "model_label": O.LABEL, "pad": "x" * 200})
                    for i in range(2000)]
            (logs / "shadow-diag-local-1.jsonl").write_text("\n".join(rows) + "\n" + json.dumps(
                {"status": "summary", "predictions": 2000}) + "\n")
            seen = O.latest(temp)
            self.assertEqual(seen["shadow"]["last"]["seq"], 1999)
            self.assertEqual(seen["shadow"]["summary"]["predictions"], 2000)
            self.assertIsNone(seen["still"])
            self.assertLess(len(O.tail_rows(logs / "shadow-diag-local-1.jsonl")), 400)
            self.assertEqual([r["seq"] for r in seen["shadow"]["recent"]], list(range(2000 - O.RECENT, 2000)))
            self.assertEqual(set(seen["shadow"]["recent"][0]), set(O.KEEP))     # no pictures, no other fields

    def test_the_newest_event_and_the_age_say_when_the_data_is_old(self):
        with tempfile.TemporaryDirectory() as temp:
            logs = Path(temp) / "logs"
            logs.mkdir()
            log = logs / "shadow-diag-local-2.jsonl"
            rows = [{"status": "started", "model_label": O.LABEL}, {"status": "prediction", "seq": 7, "session": 5},
                    {"status": "shadow_transition", "x": 1}, {"status": "stale_frame", "seq": 8}]
            log.write_text("".join(json.dumps(r) + chr(10) for r in rows))
            mtime = log.stat().st_mtime
            seen = O.latest(temp, now=lambda: mtime + 12)
            self.assertEqual(seen["shadow"]["event"], "stale_frame")
            self.assertEqual(seen["shadow"]["last"]["seq"], 7)
            self.assertAlmostEqual(seen["shadow"]["age"], 12, places=3)
            self.assertIsNone(seen["shadow"]["summary"])


@unittest.skipUnless(shutil.which("openssl") and shutil.which("git"), "needs openssl and git")
class Package(unittest.TestCase):
    """build_tinyrover_overlay: only --shadow-diag carries the order and its files."""

    def setUp(self):
        import test_tinyrover_overlay as TO
        self.case = TO.Build("test_the_sd_models_are_touched_only_by_a_package_that_orders_it")
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)

    def test_scripts_always_and_the_order_only_with_the_option(self):
        import build_tinyrover_overlay as B
        c = self.case
        made = lambda name, **more: B.package(c.repo / "deckai-linux", c.home, F_digest(c.home / "manifest.json"),
                                              c.public, c.private, "stage-b", None, c.root / name, **more)
        plain = made("plain")["members"]
        self.assertTrue({"tinyrover_shadow_order.py", *(O.FOLDER + n for n in O.SCRIPTS)} <= set(plain))
        self.assertNotIn(O.MEMBER, plain)
        self.assertFalse([m for m in plain if "shadow_view" in m])
        self.assertIsNone(O.order(c.root / "plain/app.pyz"))
        ordered = made("diag", shadow_diag=(NONCE, BOOT))["members"]
        self.assertEqual(set(ordered) - set(plain), {O.MEMBER})
        self.assertEqual(O.order(c.root / "diag/app.pyz"), {"nonce": NONCE, "boot": BOOT})
        with self.assertRaises(ValueError):
            made("badboot", shadow_diag=(NONCE, "xyz"))


def F_digest(path):
    import hashlib
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


if __name__ == "__main__":
    unittest.main()
