"""TinyRover Stage A service: pins, strict patch, downloads, result lines, gates and the once-only trigger.

Synthetic only: no network (fake fetchers), no CoreS3, no unit is started (fake run).
"""
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

import tinyrover_service as T

HERE = Path(__file__).resolve().parent


def read_member(name):
    return (HERE / name).read_bytes()


class Pins(unittest.TestCase):
    def test_shipped_pins_are_valid_and_pin_the_owner_commit(self):
        lock, source, patch_ = T.load_pins(read_member)
        self.assertEqual(T.COMMIT, "fec654b0c8af0b92571cde7b51ec735e078a774a")
        self.assertEqual(source["commit"], T.COMMIT)
        self.assertEqual({r["name"].lower(): r["version"] for r in lock["wheels"] if r["name"].lower() in T.PINNED},
                         T.PINNED)
        self.assertTrue(all(r["url"].startswith("https://files.pythonhosted.org/packages/") for r in lock["wheels"]))
        self.assertTrue(all(("cp313" in r["file"] or "py3" in r["file"] or "abi3" in r["file"]) for r in lock["wheels"]))
        self.assertNotIn(b"\r\n", patch_)
        names = {p.split(" b/", 1)[1] for p in patch_.decode().splitlines() if p.startswith("diff --git ")}
        self.assertEqual({n.rsplit("/", 1)[-1] for n in names},
                         {"station.py", "donkey_replay.py", "vision_service.py", "deck_host.py",
                          "compare_paired.py", "vision_native.py"})

    def test_lock_tampering_is_refused(self):
        lock = json.loads(read_member(T.LOCK_MEMBER))
        bad = []
        for change in (lambda l: l["wheels"][0].update(url="https://evil.example/x.whl"),
                       lambda l: l["wheels"][0].update(sha256="0" * 63),
                       lambda l: l["wheels"][0].update(size=0),
                       lambda l: l["pinned"].update(numpy="2.3.0"),
                       lambda l: l.update(python="cp312"),
                       lambda l: l["wheels"].append(dict(l["wheels"][0]))):
            copy = json.loads(json.dumps(lock))
            change(copy)
            bad.append(copy)
        for copy in bad:
            members = {T.LOCK_MEMBER: json.dumps(copy).encode()}
            with self.assertRaises(T.Stop) as caught:
                T.load_pins(lambda n: members.get(n) or read_member(n))
            self.assertEqual(caught.exception.args[0], "lock_invalid")

    def test_env_id_changes_with_the_lock_or_the_interpreter(self):
        lock, _s, p = T.load_pins(read_member)
        a = T.env_id(lock, {"version": "3.13.5", "sha256": "a" * 64})
        self.assertNotEqual(a, T.env_id(lock, {"version": "3.13.5", "sha256": "b" * 64}))
        self.assertNotEqual(a, T.env_id(dict(lock, schema=2), {"version": "3.13.5", "sha256": "a" * 64}))
        self.assertEqual(T.snapshot_id(p)[:12], T.COMMIT[:12])


def tar_gz(files, comment=T.COMMIT, top="TinyRover-Learn-" + T.COMMIT):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT, pax_headers={"comment": comment}) as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(f"{top}/{name}")
            info.size, info.mode = len(data), 0o644
            tar.addfile(info, io.BytesIO(data))
    return gzip.compress(raw.getvalue())


def manifest(files):
    return {"schema": 1, "repo": T.REPO_SLUG, "commit": T.COMMIT,
            "files": [{"path": n, "size": len(d), "sha256": hashlib.sha256(d).hexdigest(), "mode": "0644"}
                      for n, d in files.items()]}


class Snapshot(unittest.TestCase):
    PATCH = (b"diff --git a/pkg/a.py b/pkg/a.py\nindex 1..2 100644\n--- a/pkg/a.py\n+++ b/pkg/a.py\n"
             b"@@ -1,3 +1,4 @@\n one\n-two\n+TWO\n three\n+four\n"
             b"diff --git a/pkg/new.py b/pkg/new.py\nnew file mode 100644\nindex 0..3\n--- /dev/null\n+++ b/pkg/new.py\n"
             b"@@ -0,0 +1,2 @@\n+x = 1\n+y = 2\n")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.files = {"pkg/a.py": b"one\ntwo\nthree\n", "README": b"r\n"}

    def snapshot(self, files=None, patch_=None, comment=T.COMMIT, wanted=None):
        archive = self.tmp / "a.tar.gz"
        archive.write_bytes(tar_gz(files or self.files, comment))
        src = self.tmp / "src"
        src.mkdir(exist_ok=True)
        return T.extract_snapshot(archive, manifest(wanted or self.files), patch_ or self.PATCH, src)

    def test_snapshot_is_the_manifest_plus_the_patch_and_read_only(self):
        snap = self.snapshot()
        self.assertEqual((snap / "pkg/a.py").read_bytes(), b"one\nTWO\nthree\nfour\n")
        self.assertEqual((snap / "pkg/new.py").read_bytes(), b"x = 1\ny = 2\n")
        self.assertEqual((snap / ".tinyrover-revision").read_text(), T.COMMIT + "\n")
        if os.name == "posix":
            self.assertEqual((snap / "pkg/a.py").stat().st_mode & 0o777, 0o444)
            self.assertEqual(snap.stat().st_mode & 0o777, 0o555)
        self.assertEqual(self.snapshot(), snap)  # reused, not rebuilt

    def test_wrong_archive_or_context_is_refused_and_leaves_nothing(self):
        for kw, reason in ((dict(comment="f" * 40), "archive_commit_mismatch"),
                           (dict(files={"pkg/a.py": b"one\ntwo\nthree\n", "README": b"changed\n"}), "source_file_mismatch"),
                           (dict(files={"pkg/a.py": b"one\ntwo\nthree\n"}), "source_files_missing"),
                           (dict(patch_=self.PATCH.replace(b" one\n-two", b" one\n-zwei")), "patch_does_not_apply"),
                           (dict(patch_=self.PATCH.replace(b"+++ b/pkg/a.py", b"+++ b/../a.py")), "patch_invalid")):
            with self.assertRaises(T.Stop) as caught:
                self.snapshot(wanted=self.files, **kw)
            self.assertEqual(caught.exception.args[0], reason, kw)
            self.assertEqual(list((self.tmp / "src").iterdir()), [])

    def test_shipped_patch_applies_to_the_files_it_changes(self):
        """Only plain modifications and new files (what the strict applier supports)."""
        text = read_member(T.PATCH_MEMBER)
        self.assertTrue(text.startswith(b"diff --git "))
        self.assertNotIn(b"\nBinary files", text)
        self.assertNotIn(b"\nrename from", text)


class Downloads(unittest.TestCase):
    def test_size_and_hash_are_enforced_and_redirects_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "w.whl"
            data = b"wheel-bytes"

            def fetch(url):
                return io.BytesIO(data)
            digest = hashlib.sha256(data).hexdigest()
            self.assertEqual(T.download("u", dest, len(data), digest, fetch, lambda: None), (digest, len(data)))
            for size, sha, reason in ((len(data) - 1, digest, "download_exceeds_pinned_size"),
                                      (len(data) + 1, digest, "hash_or_size_mismatch"),
                                      (len(data), "0" * 64, "hash_or_size_mismatch")):
                dest.unlink(missing_ok=True)
                with self.assertRaises(T.Stop) as caught:
                    T.download("u", dest, size, sha, fetch, lambda: None)
                self.assertEqual(caught.exception.args[0], reason)
                self.assertEqual(list(Path(tmp).iterdir()), [])
            with self.assertRaises(T.Stop) as caught:
                T.opener(T.WHEEL_HOST)("https://example.com/x.whl")
            self.assertEqual(caught.exception.args[0], "url_not_allowed")
            with self.assertRaises(T.Stop):
                T.opener(T.WHEEL_HOST)("http://files.pythonhosted.org/x.whl")

    def test_a_gate_stops_a_download_between_chunks(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []

            def gate():
                calls.append(1)
                if len(calls) > 1:
                    raise T.Stop("external_power_required")
            with self.assertRaises(T.Stop):
                T.download("u", Path(tmp) / "w", 3 << 20, None, lambda u: io.BytesIO(b"x" * (3 << 20)), gate)
            self.assertEqual(list(Path(tmp).iterdir()), [])


LOG = """# TinyRover Deck acceptance
TINYROVER_TEST name=test_capture.py rc=0 elapsed_s=4.2
TINYROVER_TEST name=bench.py rc=0 elapsed_s=4.2
TINYROVER_TEST name=test_donkey_replay.py rc=0 elapsed_s=40.4
TINYROVER_TEST name=test_donkey_shadow.py rc=0 elapsed_s=1.3
TINYROVER_TEST name=donkey_queue.py rc=0 elapsed_s=91.6
{"scope": "synthetic_software_only", "incremental_result": "compared", "watcher_restart_reused_candidate": true, "shadow_recoveries": 1}
TINYROVER_TEST name=donkey_software_loop.py rc=0 elapsed_s=300.1
"""


class Results(unittest.TestCase):
    def test_all_four_checks_pass_from_a_clean_log(self):
        rcs, summary, error = T.parse_results(LOG)
        self.assertEqual(set(rcs), set(T.TESTS))
        self.assertIsNone(error)
        self.assertEqual(T.checks_from(rcs, summary), {k: "PASS" for k in T.CHECKS})

    def test_first_error_is_the_failing_scripts_exception_without_paths(self):
        log = LOG.replace("TINYROVER_TEST name=donkey_queue.py rc=0",
                          "Traceback (most recent call last):\n  File \"/var/lib/deckai/tinyrover/src/x/host/a.py\"\n"
                          "ModuleNotFoundError: No module named 'fcntl'\nTINYROVER_TEST name=donkey_queue.py rc=1")
        rcs, summary, error = T.parse_results(log)
        self.assertEqual(error, "ModuleNotFoundError: No module named 'fcntl'")
        self.assertEqual(T.checks_from(rcs, summary)["two_rounds"], "FAIL")
        self.assertEqual(T.checks_from(rcs, summary)["infer9"], "PASS")
        self.assertEqual(T.clean_error('File "/var/lib/deckai/tinyrover/src/a.py", line 3'), "File 'a.py', line 3")
        self.assertEqual(T.checks_from({**rcs, "donkey_queue.py": 0}, None)["restart_reuse"], "FAIL")

    def test_result_line_is_bounded_and_has_every_field(self):
        record = {"commit": T.COMMIT, "env_id": "e" * 64, "python": "3.13.5", "elapsed_s": 812.4, "result": "FAIL",
                  "checks": {k: "PASS" for k in T.CHECKS}, "isolation": "netns", "reason": None,
                  "first_error": "AssertionError: " + "x" * 2000 + "é"}
        text = T.result_line(record)
        self.assertLessEqual(len(text.encode()), T.MAX_LINE)
        self.assertTrue(text.startswith("DECKAI_TINYROVER op=acceptance commit=fec654b0c8af env=eeeeeeeeeeee py=3.13.5 "
                                        "elapsed_s=812.4 result=FAIL infer9=PASS two_rounds=PASS restart_reuse=PASS "
                                        "stall_recovery=PASS isolation=netns reason=none first_error=\"AssertionError: "))
        self.assertTrue(text.endswith('"'))
        self.assertTrue(text.isascii())


def fake_gates(*, safe=False, power=True, talk=False, hot=None, free=100 << 30):
    import model_storage
    managed = types.ModuleType("managed_release")
    managed.safe_mode = lambda: safe
    fetch = types.ModuleType("model_fetch")

    class Stop_(Exception):
        pass
    fetch.Stop = Stop_

    def external_power():
        if not power:
            raise Stop_("x")
    fetch.external_power = external_power
    lan = types.ModuleType("lan_api")
    lan.talk_active = lambda: talk
    lan.Thermal = lambda home: (lambda: (hot, 90000 if hot else 50000))
    statvfs = Mock(return_value=types.SimpleNamespace(f_bavail=free // 4096, f_frsize=4096))
    return patch.dict(sys.modules, {"managed_release": managed, "model_fetch": fetch, "lan_api": lan,
                                    "model_storage": model_storage}), patch.object(T.os, "statvfs", statvfs, create=True)


class Gates(unittest.TestCase):
    def reason(self, **kw):
        mods, disk = fake_gates(**kw)
        with mods, disk:
            return T.gate_reason(Path("."), root=Path("."), need=4 << 30)

    def test_every_existing_guard_is_applied(self):
        self.assertIsNone(self.reason())
        self.assertEqual(self.reason(safe=True), "safe_mode")
        self.assertEqual(self.reason(power=False), "external_power_required")
        self.assertEqual(self.reason(talk=True), "talk_active")
        self.assertEqual(self.reason(hot="hot-hold"), "thermal_hot_hold")
        self.assertEqual(self.reason(free=(4 << 30) + (5 << 30)), "not_enough_space")  # 10 GiB SteamOS reserve kept


class Trigger(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "tinyrover"
        for d in ("state", "env"):
            (self.root / d).mkdir(parents=True)
        self.launcher = Path(tmp.name) / ("a" * 64) / "app.pyz"
        self.launcher.parent.mkdir()
        self.launcher.write_bytes(b"zip")
        self.release = "a" * 64
        T._DONE_SHOWN.clear()
        self.addCleanup(T._DONE_SHOWN.clear)

    def sync(self, run, gates=lambda home: None, now=1000.0, show=None):
        with patch.object(T, "store", return_value=self.root), \
             patch.object(T, "private_write", side_effect=lambda p, d: Path(p).write_text(json.dumps(d))), \
             patch.object(T, "interpreter_id", return_value={"version": "3.13.5", "sha256": "c" * 64}):
            return T.sync(self.root.parent, self.launcher, self.release, run=run, now=lambda: now,
                          read=read_member, gates=gates, show=show or Mock(return_value=Mock(stdout="")))

    def synced(self, run, **kw):
        """(sync word, the DECKAI_TINYROVER_STATUS lines it printed)."""
        with patch("builtins.print") as out:
            said = self.sync(run, **kw)
        return said, [c.args[0] for c in out.call_args_list if str(c.args[0]).startswith("DECKAI_TINYROVER_STATUS")]

    def test_status_line_is_printed_on_every_unchanged_sync(self):
        run = Mock(return_value=Mock(stdout=""))
        said, lines = self.synced(run)
        self.assertEqual((said, len(lines)), ("started:provision", 1))
        self.assertIn("step=provision sync=started:provision last=none:none:none", lines[0])
        for at in (1100.0, 1400.0):  # the SYNC word does not change; the status line is still printed
            said, lines = self.synced(run, now=at, gates=lambda home: "thermal_hot")
            self.assertEqual(said, "retry_later")
            self.assertEqual(len(lines), 1)
            self.assertTrue(lines[0].endswith("age_s=na gate=thermal_hot"), lines[0])
        store, write = self.unit_side()
        with store, write:
            T.remember(self.root.parent, "provision", "BLOCKED", "external_power_required", None, now=lambda: 1300.0)
        self.synced(run, now=1350.0)  # echoed once by the SYNC word
        _said, lines = self.synced(run, now=1500.0)
        self.assertIn('last=provision:BLOCKED:external_power_required first_error="none" age_s=200 gate=ok', lines[0])

    def test_status_uses_acceptance_json_or_the_unit_result_when_last_json_is_missing(self):
        self.provisioned()
        run = Mock(return_value=Mock(stdout=""))
        self.assertEqual(self.sync(run, now=1000.0), "started:acceptance")
        # The unit is gone without last.json; systemd still has the transient unit (e.g. RuntimeMaxSec hit).
        show = Mock(return_value=Mock(stdout="Result=timeout\nExecMainStatus=0\nLoadState=loaded\n"))
        _said, lines = self.synced(run, now=1100.0, show=show)
        self.assertIn("step=acceptance sync=retry_later last=acceptance:unit_timeout:exit_0", lines[0])
        nonce = json.loads((self.root / "state/sync.json").read_text())["unit"]
        self.assertEqual(show.call_args.args[0][:4],
                         ["/usr/bin/systemctl", "--user", "show", f"deckai-tinyrover-acceptance-{nonce}.service"])
        # The evidence record (written on every run, ABORTED too) wins over the unit.
        evidence = self.root / T.EVIDENCE   # the SSD store's logs/, never $HOME
        evidence.mkdir(exist_ok=True)
        (evidence / "acceptance.json").write_text(json.dumps(
            {"result": "ABORTED", "reason": "thermal_hot", "first_error": None, "started_at": 900, "elapsed_s": 50.5}))
        _said, lines = self.synced(run, now=1200.0, show=show)
        self.assertIn('last=acceptance:ABORTED:thermal_hot first_error="none" age_s=249 gate=ok', lines[0])

    def test_an_older_units_last_json_does_not_mask_the_current_units_result(self):
        run = Mock(return_value=Mock(stdout=""))
        self.assertEqual(self.sync(run, now=1000.0), "started:provision")
        provision = json.loads((self.root / "state/sync.json").read_text())
        store, write = self.unit_side()
        with store, write:
            T.remember(self.root.parent, "provision", "OK", None, None, now=lambda: 1050.0)
        done = json.loads((self.root / "state/last.json").read_text())
        self.assertEqual((done["unit"], done["unit_at"]), (provision["unit"], provision["at"]))
        self.provisioned()
        self.assertEqual(self.sync(run, now=1100.0), "passed:provision")
        self.assertEqual(self.sync(run, now=1200.0), "started:acceptance")
        self.assertNotEqual(json.loads((self.root / "state/sync.json").read_text())["unit"], provision["unit"])
        # The acceptance unit was killed before run_op wrote last.json: systemd's Result shows, not the provision OK.
        show = Mock(return_value=Mock(stdout="Result=signal\nExecMainStatus=9\nLoadState=loaded\n"))
        _said, lines = self.synced(run, now=1300.0, show=show)
        self.assertIn("step=acceptance sync=retry_later last=acceptance:unit_signal:exit_9", lines[0])
        # Once the current unit writes its own outcome, that one is shown.
        store, write = self.unit_side()
        with store, write:
            T.remember(self.root.parent, "acceptance", "FAILED", "KeyError", "boom", now=lambda: 1350.0)
        _said, lines = self.synced(run, now=1400.0, show=show)
        self.assertIn("last=acceptance:FAILED:KeyError", lines[0])

    def test_status_line_is_bounded_and_leaks_no_path(self):
        run = Mock(return_value=Mock(stdout=""))
        store, write = self.unit_side()
        with store, write:
            T.remember(self.root.parent, "acceptance", "FAILED", "ModuleNotFoundError_" + "x" * 80,
                       "No module /home/deck/DeckAI/tinyrover/env/abc/lib/python3.13/site-packages/tensorflow/x.py "
                       + "y" * 300, now=lambda: 900.0)
        _said, lines = self.synced(run, gates=lambda home: "thermal_" + "z" * 100)
        self.assertEqual(len(lines), 1)
        self.assertLessEqual(len(lines[0]), 200)
        self.assertNotIn("/", lines[0])
        self.assertIn('first_error="No module x.py yyy', lines[0])
        self.assertIn(" age_s=100 gate=thermal_zzz", lines[0])

    def done_with(self, result, checks):
        """Write state/acceptance-<current key>.json as acceptance() does (PASS and FAIL alike)."""
        self.provisioned()
        lock, _s, p = T.load_pins(read_member)
        key = T.run_key(T.env_id(lock, {"version": "3.13.5", "sha256": "c" * 64}), T.snapshot_id(p))
        (self.root / "state" / f"acceptance-{key}.json").write_text(json.dumps(
            {"commit": T.COMMIT, "result": result, "checks": checks, "key": key}))
        return key

    ALL_PASS = {"infer9": "PASS", "two_rounds": "PASS", "restart_reuse": "PASS", "stall_recovery": "PASS"}

    def test_done_with_pass_shows_the_verdict_and_all_four_checks(self):
        key = self.done_with("PASS", self.ALL_PASS)
        said, lines = self.synced(Mock(), now=2600.0)
        self.assertEqual((said, len(lines)), ("done", 1))
        self.assertEqual(lines[0], "DECKAI_TINYROVER_STATUS step=done result=PASS checks=infer9:PASS,two_rounds:PASS,"
                                   f"restart_reuse:PASS,stall_recovery:PASS commit={T.COMMIT[:12]} key={key[:12]}")
        self.assertLessEqual(len(lines[0]), 200)
        for at in (2700.0, 3000.0):  # same process, same verdict: not repeated
            self.assertEqual(self.synced(Mock(), now=at), ("done", []))

    def test_done_with_fail_shows_fail_and_the_failing_check(self):
        self.done_with("FAIL", dict(self.ALL_PASS, stall_recovery="FAIL"))
        _said, lines = self.synced(Mock(), now=2600.0)
        self.assertEqual(len(lines), 1)
        self.assertIn("step=done result=FAIL checks=infer9:PASS,two_rounds:PASS,restart_reuse:PASS,"
                      "stall_recovery:FAIL commit=", lines[0])
        self.assertLessEqual(len(lines[0]), 200)

    def test_done_line_is_reprinted_after_a_home_restart_and_when_the_verdict_changes(self):
        key = self.done_with("PASS", self.ALL_PASS)
        first = self.synced(Mock(), now=2600.0)[1]
        self.assertEqual(len(first), 1)
        self.assertEqual(self.synced(Mock(), now=2700.0)[1], [])
        T._DONE_SHOWN.clear()  # a new Home process (restart or redeploy); sync.json on disk is unchanged
        self.assertEqual(self.synced(Mock(), now=2800.0)[1], first)
        (self.root / "state" / f"acceptance-{key}.json").write_text(json.dumps(
            {"commit": T.COMMIT, "result": "FAIL", "checks": dict(self.ALL_PASS, infer9="FAIL"), "key": key}))
        _said, lines = self.synced(Mock(), now=2900.0)
        self.assertEqual(len(lines), 1)
        self.assertIn("result=FAIL checks=infer9:FAIL,", lines[0])

    def test_done_line_stays_within_200_chars_for_odd_records(self):
        self.done_with("X" * 300, {name: "Y" * 300 for name in T.CHECKS})
        _said, lines = self.synced(Mock(), now=2600.0)
        self.assertEqual(len(lines), 1)
        self.assertLessEqual(len(lines[0]), 200)
        self.assertNotIn("/", lines[0])

    def test_starts_provision_once_then_waits_and_is_done_after_acceptance(self):
        listing = Mock(stdout="")
        run = Mock(return_value=listing)
        self.assertEqual(self.sync(run), "started:provision")
        launch = run.call_args_list[-1].args[0]
        self.assertEqual(launch[:3], ["/usr/bin/systemd-run", "--user", "--no-block"])
        self.assertNotIn("--collect", launch)  # a failed unit stays loaded for unit_outcome
        self.assertEqual(launch[-5:], [str(self.launcher.resolve()), "--tinyrover", "provision", self.release,
                                       str(self.root)])  # the store path Home just validated
        self.assertNotIn("PrivateNetwork=yes", launch)
        self.assertEqual(self.sync(run, now=1100.0), "retry_later")  # the same step is not restarted at once
        self.assertEqual(self.sync(run, gates=lambda home: "talk_active", now=5000.0), "waiting:talk_active")
        # Provisioned: the next step is the isolated acceptance.
        lock, _s, p = T.load_pins(read_member)
        identity = T.env_id(lock, {"version": "3.13.5", "sha256": "c" * 64})
        (self.root / "env" / identity).mkdir()
        (self.root / "env" / identity / "deckai-env.json").write_text("{}")
        (self.root / "state/env.json").write_text(json.dumps({"env_id": identity, "snapshot": T.snapshot_id(p)}))
        self.assertEqual(self.sync(run, now=9000.0), "started:acceptance")
        launch = run.call_args_list[-1].args[0]
        self.assertIn("PrivateNetwork=yes", launch)
        self.assertEqual(launch[-3:], ["acceptance", self.release, str(self.root)])
        key = T.run_key(identity, T.snapshot_id(p))
        (self.root / "state" / f"acceptance-{key}.json").write_text("{}")
        run.reset_mock()
        self.assertEqual(self.sync(run, now=99999.0), "done")
        run.assert_not_called()

    def systemd(self, show_stdout):
        """A fake subprocess.run: no unit running; `systemctl show` answers show_stdout."""
        def run(cmd, **_kw):
            return Mock(stdout=show_stdout if cmd[:3] == ["/usr/bin/systemctl", "--user", "show"] else "")
        return Mock(side_effect=run)

    def dead_acceptance(self, show_stdout, last=None):
        """Acceptance started at 1000 and ended without run_op; the next sync at 1100 reads the unit."""
        self.provisioned()
        self.assertEqual(self.sync(Mock(return_value=Mock(stdout="")), now=1000.0), "started:acceptance")
        if last is not None:
            (self.root / "state/last.json").write_text(json.dumps(last))
        nonce = json.loads((self.root / "state/sync.json").read_text())["unit"]
        run = self.systemd(show_stdout)
        said, lines = self.synced(run, now=1100.0)
        return said, lines, run, f"deckai-tinyrover-acceptance-{nonce}.service"

    def test_a_unit_that_died_at_exec_with_226_is_recorded_with_a_hint_and_reset(self):
        said, lines, run, unit = self.dead_acceptance(
            "Result=exit-code\nExecMainCode=1\nExecMainStatus=226\nLoadState=loaded\n",
            last={"op": "provision", "result": "OK", "reason": None, "at": 500.0, "first_error": None})
        done = json.loads((self.root / "state/last.json").read_text())
        self.assertEqual((done["op"], done["result"], done["reason"], done["at"]),
                         ("acceptance", "UNIT", "exit-code", 1100.0))
        self.assertEqual(done["first_error"], "exec_main_code=1 status=226 namespace_setup_failed (PrivateNetwork?)")
        self.assertLessEqual(len(done["first_error"]), 120)
        cmds = [c.args[0] for c in run.call_args_list]
        self.assertIn(["/usr/bin/systemctl", "--user", "show", unit, "-p",
                       "Result,ExecMainCode,ExecMainStatus,LoadState"], cmds)
        self.assertIn(["/usr/bin/systemctl", "--user", "reset-failed", unit], cmds)
        self.assertTrue(said.startswith("failed:acceptance reason=exit-code first_error=exec_main_code=1"), said)
        self.assertIn('last=acceptance:UNIT:exit-code first_error="exec_main_code=1 status=226 '
                      'namespace_setup_failed (PrivateNetwork?)"', lines[0])
        # Recorded once: the next sync neither re-reads nor resets the unit.
        run = self.systemd("Result=exit-code\nExecMainCode=1\nExecMainStatus=226\nLoadState=loaded\n")
        self.assertEqual(self.sync(run, now=1200.0), "retry_later")
        self.assertFalse([c for c in run.call_args_list if "reset-failed" in c.args[0]])

    def test_a_sigkilled_unit_gets_the_killed_hint(self):
        self.dead_acceptance("Result=signal\nExecMainCode=2\nExecMainStatus=9\nLoadState=loaded\n")
        done = json.loads((self.root / "state/last.json").read_text())
        self.assertEqual((done["result"], done["reason"]), ("UNIT", "signal"))
        self.assertEqual(done["first_error"], "exec_main_code=2 status=9 killed (oom?)")
        self.assertEqual(T.unit_hint("oom-kill", "1", "0"), "killed (oom?)")
        self.assertEqual(T.unit_hint("timeout", "2", "15"), "runtime_max")

    def test_a_last_json_written_by_the_unit_is_not_overwritten(self):
        mine = {"op": "acceptance", "result": "FAILED", "reason": "ImportError", "at": 1050.0, "first_error": "x"}
        said, _lines, run, _unit = self.dead_acceptance(
            "Result=exit-code\nExecMainCode=1\nExecMainStatus=4\nLoadState=loaded\n", last=mine)
        self.assertEqual(json.loads((self.root / "state/last.json").read_text()), mine)
        self.assertFalse([c for c in run.call_args_list if c.args[0][2:3] in (["show"], ["reset-failed"])])
        self.assertEqual(said, "failed:acceptance reason=ImportError first_error=x")

    def unit_side(self):
        """store/private_write as the unit and yield_to_talk see them (same folder as sync)."""
        return (patch.object(T, "store", return_value=self.root),
                patch.object(T, "private_write", side_effect=lambda p, d: Path(p).write_text(json.dumps(d))))

    def provisioned(self):
        lock, _s, p = T.load_pins(read_member)
        identity = T.env_id(lock, {"version": "3.13.5", "sha256": "c" * 64})
        (self.root / "env" / identity).mkdir()
        (self.root / "env" / identity / "deckai-env.json").write_text("{}")
        (self.root / "state/env.json").write_text(json.dumps({"env_id": identity, "snapshot": T.snapshot_id(p)}))

    def test_talk_starting_stops_a_running_acceptance_and_the_next_sync_retries(self):
        """Deck 2026-12-20: acceptance kept CPUQuota=300% while a Talk ran (ZipVoice rtf 237%)."""
        self.provisioned()
        run = Mock(return_value=Mock(stdout=""))
        self.assertEqual(self.sync(run, now=1000.0), "started:acceptance")
        # Talk starts (consumer_voice.launch -> yield_to_talk) while the acceptance unit runs.
        running = Mock(return_value=Mock(stdout="deckai-tinyrover-acceptance-ab.service loaded active running x\n"))
        store, write = self.unit_side()
        with store, write:
            self.assertTrue(T.yield_to_talk(self.root.parent, run=running))
        stop = running.call_args_list[-1].args[0]
        self.assertEqual(stop, ["/usr/bin/systemctl", "--user", "--no-block", "stop", "deckai-tinyrover-*"])
        # The unit's SIGTERM ends supervised(): ABORTED, left for Home to echo; no acceptance-<key> result.
        store, write = self.unit_side()
        with store, write:
            T.remember(self.root.parent, "acceptance", "ABORTED", "stopped", None, now=lambda: 1010.5)
        self.assertEqual(self.sync(run, now=1100.0), "interrupted:talk_active op=acceptance")
        self.assertEqual(self.sync(run, gates=lambda home: "talk_active", now=1150.0), "waiting:talk_active")
        # Talk over: retried at the next sync, inside the 30-minute retry window (not a failure).
        self.assertEqual(self.sync(run, now=1200.0), "started:acceptance")
        self.assertEqual(run.call_args_list[-1].args[0][-3:], ["acceptance", self.release, str(self.root)])
        self.assertFalse(list((self.root / "state").glob("acceptance-*.json")))
        self.assertEqual(self.sync(run, now=1300.0), "retry_later")  # an ordinary start keeps the window

    def test_yield_to_talk_does_nothing_without_a_unit(self):
        run = Mock(return_value=Mock(stdout=""))
        self.assertFalse(T.yield_to_talk(self.root.parent, run=run))
        self.assertEqual(len(run.call_args_list), 1)
        self.assertFalse((self.root / "state/sync.json").exists())

    def test_a_finished_unit_is_echoed_once_into_homes_journal(self):
        self.provisioned()
        run = Mock(return_value=Mock(stdout=""))
        self.assertEqual(self.sync(run, now=1000.0), "started:acceptance")
        store, write = self.unit_side()
        with store, write:
            T.remember(self.root.parent, "acceptance", "FAILED", "KeyError",
                       "KeyError: 'x' in /home/deck/DeckAI/tinyrover/env/abc/lib/vision.py", now=lambda: 2000.0)
        said = self.sync(run, now=2100.0)
        self.assertTrue(said.startswith("failed:acceptance reason=KeyError first_error=KeyError: 'x' in vision.py"), said)
        self.assertNotIn("/home", said)
        self.assertLessEqual(len(said), 200)
        self.assertEqual(self.sync(run, now=2200.0), "retry_later")  # once only
        # A unit that blocked on its own Talk gate counts as interrupted too.
        with store, write:
            T.remember(self.root.parent, "acceptance", "ABORTED", "talk_active", None, now=lambda: 2300.0)
        self.assertEqual(self.sync(run, now=2400.0), "interrupted:talk_active op=acceptance")
        # A pass is echoed even though the step is then done.
        lock, _s, p = T.load_pins(read_member)
        key = T.run_key(T.env_id(lock, {"version": "3.13.5", "sha256": "c" * 64}), T.snapshot_id(p))
        (self.root / "state" / f"acceptance-{key}.json").write_text("{}")
        with store, write:
            T.remember(self.root.parent, "acceptance", "PASS", None, None, now=lambda: 2500.0)
        self.assertEqual(self.sync(run, now=2600.0), "passed:acceptance")
        self.assertEqual(self.sync(run, now=2700.0), "done")

    def test_a_killed_unit_leaves_no_partial_tree_for_the_next_run(self):
        dirs = {name: self.root / name for name in ("env", "src", "tmp")}
        for path in dirs.values():
            path.mkdir(exist_ok=True)
        (dirs["env"] / ".staging-dead").mkdir()
        (dirs["env"] / ".staging-dead/bin").mkdir()
        (dirs["src"] / ".staging-dead").mkdir()
        (dirs["tmp"] / "acceptance-dead").mkdir()
        (dirs["env"] / "published").mkdir()
        T.sweep(dirs)
        self.assertEqual(sorted(p.name for p in dirs["env"].iterdir()), ["published"])
        self.assertFalse(list(dirs["src"].iterdir()) + list(dirs["tmp"].iterdir()))

    @unittest.skipUnless(hasattr(os, "killpg"), "process groups (Linux)")
    def test_a_gate_reason_stops_the_running_tests_and_is_reported(self):
        with tempfile.TemporaryFile("w+") as log:
            began = T.time.monotonic()
            seen = []

            def check():
                seen.append(1)
                if len(seen) > 1:
                    raise T.Stop("talk_active")
            code = T.supervised([sys.executable, "-c", "import time; time.sleep(60)"], dict(os.environ), None,
                                log, check, poll=0.2)
        self.assertEqual(code, "ABORTED:talk_active")
        self.assertLess(T.time.monotonic() - began, 10)

    def test_a_running_unit_or_an_unmanaged_home_starts_nothing(self):
        run = Mock(return_value=Mock(stdout="deckai-tinyrover-provision-ab.service loaded active running x\n"))
        self.assertEqual(self.sync(run), "running")
        self.assertEqual(len(run.call_args_list), 1)
        self.assertEqual(T.sync(Path("."), self.launcher, "dev", run=Mock()), "unmanaged")
        with patch.object(T, "store", side_effect=T.Stop("tinyrover_folder_unavailable")):
            self.assertEqual(T.sync(Path("."), self.launcher, self.release, run=Mock(), read=read_member),
                             "blocked:tinyrover_folder_unavailable")


def fake_stat(mode=0o40700, uid=1000):
    return types.SimpleNamespace(st_mode=mode, st_uid=uid)


class InUnitStore(unittest.TestCase):
    """Deck 2026-12-21: acceptance exited 3 with no last.json. In the PrivateNetwork user namespace the full
    store() check fails (root-owned status.json stats as nobody), so the unit re-checks only Home's path."""

    def check(self, given, info=None, mount=Path("/var/lib/deckai/tinyrover")):
        import model_storage
        lstat = Mock(return_value=info or fake_stat())
        with patch.object(model_storage, "TINYROVER_MOUNT", mount), \
             patch.object(model_storage, "tinyrover_store", return_value=(None, "steamos_home_mount_unsafe")) as full, \
             patch.object(T.os, "lstat", lstat), patch.object(T.os, "geteuid", return_value=1000, create=True):
            out = T.unit_store(given)
        full.assert_not_called()  # mountinfo/enrollment/status.json are not re-read inside the unit
        lstat.assert_called_once_with(given)
        return out

    def refused(self, given, info=None):
        with self.assertRaises(T.Stop) as caught:
            self.check(given, info)
        self.assertEqual(caught.exception.args[0], "tinyrover_folder_unavailable")

    def test_the_validated_path_is_accepted_even_when_the_full_check_would_fail(self):
        self.assertEqual(self.check("/var/lib/deckai/tinyrover"), Path("/var/lib/deckai/tinyrover"))

    def test_a_wrong_path_symlink_owner_or_writable_folder_is_refused(self):
        import model_storage
        for given in ("/var/lib/deckai/tinyrover/", "/var/lib/deckai/model-store", "var/lib/deckai/tinyrover",
                      "/var/lib/deckai/tinyrover/../tinyrover", "", None, b"/var/lib/deckai/tinyrover"):
            with patch.object(model_storage, "TINYROVER_MOUNT", Path("/var/lib/deckai/tinyrover")), \
                 patch.object(T.os, "lstat", Mock(return_value=fake_stat())) as lstat:
                with self.assertRaises(T.Stop):
                    T.unit_store(given)
            lstat.assert_not_called()
        self.refused("/var/lib/deckai/tinyrover", fake_stat(mode=0o120777))   # a symlink
        self.refused("/var/lib/deckai/tinyrover", fake_stat(mode=0o100700))   # a file
        self.refused("/var/lib/deckai/tinyrover", fake_stat(uid=65534))       # not this user (or unmapped)
        self.refused("/var/lib/deckai/tinyrover", fake_stat(uid=0))
        self.refused("/var/lib/deckai/tinyrover", fake_stat(mode=0o40770))    # group-writable
        self.refused("/var/lib/deckai/tinyrover", fake_stat(mode=0o40702))    # other-writable
        with patch.object(T.os, "lstat", side_effect=FileNotFoundError), \
             patch.object(model_storage, "TINYROVER_MOUNT", Path("/var/lib/deckai/tinyrover")):
            with self.assertRaises(T.Stop):
                T.unit_store("/var/lib/deckai/tinyrover")

    @unittest.skipUnless(os.name == "posix", "real modes and symlinks")
    def test_real_folder_and_symlink(self):
        import model_storage
        with tempfile.TemporaryDirectory() as tmp:
            real, link = Path(tmp) / "real", Path(tmp) / "link"
            real.mkdir(mode=0o700)
            link.symlink_to(real)
            with patch.object(model_storage, "TINYROVER_MOUNT", real):
                self.assertEqual(T.unit_store(str(real)), real)
            with patch.object(model_storage, "TINYROVER_MOUNT", link):
                self.assertRaises(T.Stop, T.unit_store, str(link))
            real.chmod(0o770)
            with patch.object(model_storage, "TINYROVER_MOUNT", real):
                self.assertRaises(T.Stop, T.unit_store, str(real))


class RunOp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "tinyrover"
        (self.root / "state").mkdir(parents=True)
        (self.root / "state/sync.json").write_text(json.dumps({"unit": "ab" * 8, "at": 900}))
        self.launcher = Path(tmp.name) / "app.pyz"
        self.launcher.write_bytes(b"zip")

    def run_op(self, given, **acceptance):
        import model_storage
        release = types.ModuleType("app_release")
        release.verified_launcher = Mock()
        with patch.dict(sys.modules, {"app_release": release}), \
             patch.object(model_storage, "TINYROVER_MOUNT", self.root), \
             patch.object(T.os, "lstat", Mock(return_value=fake_stat())), \
             patch.object(T.os, "geteuid", return_value=1000, create=True), \
             patch.object(T.signal, "signal"), \
             patch.object(T, "store", side_effect=T.Stop("steamos_home_mount_unsafe")), \
             patch.object(T, "acceptance", **acceptance) as run, \
             patch.object(T, "private_write", side_effect=lambda p, d: Path(p).write_text(json.dumps(d))), \
             patch("builtins.print") as out:
            code = T.run_op(self.launcher, "acceptance", "a" * 64, given, home=self.root.parent)
        return code, run, [c.args[0] for c in out.call_args_list]

    def last(self):
        return json.loads((self.root / "state/last.json").read_text())

    def test_a_stop_inside_acceptance_still_writes_last_json(self):
        code, run, _lines = self.run_op(self.root.as_posix(), side_effect=T.Stop("not_provisioned"))
        self.assertEqual(code, 3)
        self.assertEqual(run.call_args.kwargs["root"], self.root)
        done = self.last()
        self.assertEqual((done["op"], done["result"], done["reason"], done["unit"]),
                         ("acceptance", "BLOCKED", "not_provisioned", "ab" * 8))

    def test_a_failed_acceptance_record_is_written_with_the_given_store(self):
        record = {"result": "FAIL", "reason": None, "first_error": "AssertionError: x"}
        code, _run, _lines = self.run_op(self.root.as_posix(), return_value=record)
        self.assertEqual(code, 3)
        self.assertEqual((self.last()["result"], self.last()["first_error"]), ("FAIL", "AssertionError: x"))

    def test_a_refused_store_path_is_printed_and_nothing_runs(self):
        code, run, lines = self.run_op("/tmp/elsewhere", return_value={})
        self.assertEqual(code, 3)
        run.assert_not_called()
        self.assertTrue(any("BLOCKED" in l and "tinyrover_folder_unavailable" in l for l in lines), lines)
        self.assertFalse((self.root / "state/last.json").exists())  # no unvalidated path is written to


class HomeArgv(unittest.TestCase):
    def main(self, argv):
        try:
            import home_standby as hs
        except ImportError as exc:  # fcntl and the UI modules: Linux only
            self.skipTest(f"home_standby not importable here: {exc}")
        with patch.object(sys, "argv", argv), patch.object(T, "run_op", return_value=0) as run:
            return hs.main(), run

    def test_the_four_argument_unit_form_is_passed_and_junk_is_refused(self):
        code, run = self.main(["/x/app.pyz", "--tinyrover", "acceptance", "a" * 64, "/var/lib/deckai/tinyrover"])
        self.assertEqual(code, 0)
        run.assert_called_once_with(Path("/x/app.pyz"), "acceptance", "a" * 64, "/var/lib/deckai/tinyrover")
        for argv in (["/x/app.pyz", "--tinyrover", "acceptance", "a" * 64],
                     ["/x/app.pyz", "--tinyrover", "acceptance", "a" * 64, "/var/lib/deckai/tinyrover", "x"],
                     ["/x/app.pyz", "--tinyrover"]):
            code, run = self.main(argv)
            self.assertEqual(code, 2)
            run.assert_not_called()


class Surface(unittest.TestCase):
    def test_no_listener_no_rover_connection_no_drive(self):
        text = (HERE / "tinyrover_service.py").read_text(encoding="utf-8")
        for word in ("bind(", "listen(", "8765", "ws://", "/input", "hmac", "allow-drive", "allow_drive"):
            self.assertNotIn(word, text)


if __name__ == "__main__":
    unittest.main()


class ReviewFixes(unittest.TestCase):
    """Review integrate-3: B1 (the overlay's pins and units), F2 (the manual build's own Stage A state), the Stage A
    evidence on the SSD only, and a parked Talk worker that Stage A neither releases nor is stopped by."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.home = self.tmp / "home"          # stands for the microSD's deckai home
        self.home.mkdir()
        self.root = self.tmp / "tinyrover"     # the SSD store
        for d in ("state", "env"):
            (self.root / d).mkdir(parents=True)
        self.release = "a" * 64
        T._DONE_SHOWN.clear()
        self.addCleanup(T._DONE_SHOWN.clear)

    def archive(self, name, members):
        import zipfile
        path = self.tmp / name / "app.pyz"
        path.parent.mkdir()
        with zipfile.ZipFile(path, "w") as z:
            for member, data in members.items():
                z.writestr(member, data)
        return path

    def pins(self, manual=False):
        names = (T.LOCK_MEMBER, T.SOURCE_MEMBER, T.PATCH_MEMBER) + ((T.MANUAL_PATCH_MEMBER,) if manual else ())
        return {name: read_member(name) for name in names}

    def manual(self, on=True):
        build = types.ModuleType("tinyrover_drive_build")
        build.MANUAL_DRIVE, build.MODEL_DRIVE = on, False
        return patch.dict(sys.modules, {"tinyrover_drive_build": build})

    def sync(self, launcher, run, now=1000.0):
        with patch.object(T, "store", return_value=self.root), \
             patch.object(T, "private_write", side_effect=lambda p, d: Path(p).write_text(json.dumps(d))), \
             patch.object(T, "interpreter_id", return_value={"version": "3.13.5", "sha256": "c" * 64}), \
             patch("builtins.print"):
            return T.sync(self.home, launcher, self.release, run=run, now=lambda: now, gates=lambda home: None,
                          show=Mock(return_value=Mock(stdout="")))

    # ---- B1
    def test_b1_the_base_homes_loop_uses_the_overlays_pins_patch_and_launcher(self):
        base = self.archive("base", self.pins())                    # the pinned Home: no manual patch
        overlay = self.archive("overlay", self.pins(manual=True))
        run = Mock(return_value=Mock(stdout=""))
        with self.manual():
            # Before the fix: load_pins read manual-drive.patch from the base archive -> blocked:keyerror.
            with self.assertRaises(KeyError):
                T.load_pins(T.launcher_reader(base))
            with patch.object(T, "__file__", str(overlay / "tinyrover_service.py")):
                self.assertEqual(T.own_launcher(base), overlay)
                self.assertEqual(self.sync(base, run), "started:provision")
        launch = run.call_args_list[-1].args[0]
        self.assertEqual(launch[-5:], [str(overlay.resolve()), "--tinyrover", "provision", self.release,
                                       str(self.root)])
        self.assertNotIn(str(base), " ".join(launch))

    def test_b1_outside_an_archive_the_given_launcher_is_kept(self):
        launcher = self.tmp / "x.pyz"
        self.assertEqual(T.own_launcher(launcher), launcher)    # tests and the plain Home: this module is a file

    # ---- F2
    def test_f2_the_manual_build_keeps_its_own_stage_a_state(self):
        with self.manual():
            self.assertEqual(T.state_file(self.root, "env.json"), self.root / "state/manual-env.json")
            self.assertEqual(T.state_file(self.root, "sync.json"), self.root / "state/manual-sync.json")
            self.assertEqual(T.state_file(self.root, "last.json"), self.root / "state/manual-last.json")
        with self.manual(False):
            self.assertEqual(T.state_file(self.root, "env.json"), self.root / "state/env.json")
        # The default build's files, as an older release reads them after a rollback, are not touched.
        default = {"env.json": {"env_id": "e" * 64, "env": "e" * 64, "snapshot": "fec654b0c8af-" + "7" * 12},
                   "sync.json": {"step": "acceptance", "key": "k" * 24, "at": 5, "unit": "ab" * 8, "echoed": 9},
                   "last.json": {"op": "acceptance", "result": "PASS", "at": 9, "unit": "ab" * 8}}
        for name, data in default.items():
            (self.root / "state" / name).write_text(json.dumps(data))
        before = {p.name: p.read_bytes() for p in (self.root / "state").iterdir()}
        overlay = self.archive("overlay", self.pins(manual=True))
        run = Mock(return_value=Mock(stdout=""))
        with self.manual(), patch.object(T, "__file__", str(overlay / "tinyrover_service.py")), \
                patch.object(T, "store", return_value=self.root), \
                patch.object(T, "private_write", side_effect=lambda p, d: Path(p).write_text(json.dumps(d))):
            self.assertEqual(self.sync(overlay, run), "started:provision")
            T.remember(self.home, "provision", "OK", now=lambda: 1001.0, root=self.root)
            T.yield_to_talk(self.home, run=Mock(return_value=Mock(stdout="deckai-tinyrover-x.service a b c\n")))
        after = {p.name: p.read_bytes() for p in (self.root / "state").iterdir()}
        self.assertEqual({k: after[k] for k in default}, {k: before[k] for k in default})
        self.assertTrue({"manual-sync.json", "manual-last.json"} <= set(after))

    # ---- evidence on the SSD only
    def test_acceptance_writes_its_evidence_and_test_home_in_the_ssd_store_only(self):
        lock, _s, p = T.load_pins(read_member)
        identity = T.env_id(lock, {"version": "3.13.5", "sha256": "c" * 64})
        (self.root / "state/env.json").write_text(json.dumps(
            {"env_id": identity, "env": identity, "snapshot": T.snapshot_id(p), "python": "3.13.5",
             "patch_sha256": T.sha256(p)}))
        seen = {}

        def tests(command, environ, cwd, log, check):
            seen.update(environ=environ, cwd=cwd)
            log.write("TINYROVER_TEST name=bench.py rc=0 elapsed_s=1.0\n")
            return 0
        with patch.object(T, "interpreter_id", return_value={"version": "3.13.5", "sha256": "c" * 64}), \
             patch.object(T, "isolated", return_value=True), \
             patch.object(T, "private_write", side_effect=lambda p, d: Path(p).write_text(json.dumps(d))), \
             patch("builtins.print"):
            record = T.acceptance(self.home, read_member, root=self.root, run_tests=tests, check=lambda: None)
        self.assertEqual(list(self.home.iterdir()), [])                     # nothing on the microSD
        self.assertTrue((self.root / "logs/acceptance.log").is_file())
        self.assertEqual(json.loads((self.root / "logs/acceptance.json").read_text())["key"], record["key"])
        self.assertEqual(record["log"], "logs/acceptance.log")
        for name in ("HOME", "TMPDIR"):
            self.assertEqual(seen["environ"][name], str(seen["cwd"]))
            self.assertTrue(seen["environ"][name].startswith(str(self.root / "tmp")))
        self.assertFalse(seen["cwd"].exists())                              # scratch removed

    def test_provision_runs_pip_with_home_and_tmp_in_the_ssd_store(self):
        envs = []

        def run(cmd, **kw):
            envs.append(kw["env"])
            if "-c" in cmd and "importlib.metadata" in cmd[-1]:
                return Mock(stdout=json.dumps({"python": "3.13.5", **T.PINNED}))
            if cmd[1:4] == ["-I", "-m", "venv"]:
                (Path(cmd[-1]) / "bin").mkdir(parents=True)
            return Mock(stdout="")
        dirs = T.layout(self.root)
        lock, _s, _p = T.load_pins(read_member)
        T.build_venv(self.home, lock, dirs, "e" * 64, run=run, python=sys.executable)
        self.assertTrue(envs)
        for environ in envs:
            self.assertEqual((environ["HOME"], environ["TMPDIR"]), (str(dirs["tmp"]), str(dirs["tmp"])))
        self.assertEqual(list(self.home.iterdir()), [])

    def test_without_the_ssd_store_nothing_runs_and_nothing_falls_back_to_the_sd(self):
        with patch.object(T, "store", side_effect=T.Stop("tinyrover_folder_unavailable")):
            self.assertEqual(T.sync(self.home, self.tmp / "x.pyz", self.release, run=Mock(), read=read_member),
                             "blocked:tinyrover_folder_unavailable")
            with self.assertRaises(T.Stop):
                T.acceptance(self.home, read_member)
        self.assertEqual(list(self.home.iterdir()), [])

    # ---- a parked Talk worker
    def parked(self, fresh=True):
        runtime = self.tmp / "run"
        runtime.mkdir(exist_ok=True)
        mark = runtime / "talk-parked"
        mark.touch()
        if not fresh:
            os.utime(mark, (T.time.time() - 60, T.time.time() - 60))
        return runtime

    def test_stage_a_runs_beside_a_parked_worker_and_never_asks_it_to_go(self):
        runtime = self.parked()
        mods, disk = fake_gates(talk=True)          # the warm worker's unit is up
        real = T.talk_parked
        with mods, disk, patch.object(T, "talk_parked", lambda ok, runtime_=None: real(ok, runtime)):
            self.assertIsNone(T.stage_gate(Path("."), root=Path("."), need=1))
            self.assertIsNone(T.stage_gate(Path(".")))              # the 2 s check inside acceptance
        self.assertFalse((runtime / "talk-release").exists())       # Home keeps its warm worker
        self.assertEqual(T.talk_word(runtime), "parked")

    def test_an_active_session_still_stops_stage_a(self):
        runtime = self.parked(fresh=False)          # no fresh marker: a session in use
        mods, disk = fake_gates(talk=True)
        real = T.talk_parked
        with mods, disk, patch.object(T, "talk_parked", lambda ok, runtime_=None: real(ok, runtime)):
            self.assertEqual(T.stage_gate(Path(".")), "talk_active")
        self.assertFalse((runtime / "talk-release").exists())
        self.assertEqual(T.talk_word(runtime), "none")

    def test_provision_and_acceptance_use_the_stage_gate(self):
        import inspect
        for fn in (T.provision, T.acceptance, T.advance):
            self.assertIn("stage_gate", inspect.getsource(fn))
            self.assertNotIn("gate_reason(home", inspect.getsource(fn))
