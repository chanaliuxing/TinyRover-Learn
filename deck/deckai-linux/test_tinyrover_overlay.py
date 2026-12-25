"""tinyrover_overlay: the pinned Home really runs, with exactly the overlay's modules replaced."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

from app_release import digest
import build_tinyrover_overlay as B
import tinyrover_overlay as O
import tinyrover_restart as R
import tinyrover_station as S
from test_carrier_launcher import Fixture

HERE = Path(__file__).resolve().parent
HOME = """import json, sys, home_theme, tinyrover_service, tinyrover_station, models_panel, other, lan_api
print(json.dumps({"argv": sys.argv, "theme": home_theme.WHO, "station": tinyrover_station.WHO, "other": other.WHO, "lan": lan_api.apply_release()}))
"""


@unittest.skipUnless(shutil.which("openssl") and os.name == "posix", "needs openssl and Linux")
class Overlay(Fixture):
    def setUp(self):
        super().setUp()
        old = {f"{n}.py": "WHO = 'home'\n" for n in O.OVERLAY + ("other",)}
        old["lan_api.py"] = "def apply_release(*a): return 'enabled again'"
        self.home_id = self.bundle({"__main__.py": HOME, **old})
        self.home_app = self.versions / self.home_id / "app.pyz"

    def overlay(self, mode="stage-b", sha256=None, drop=(), extra={}):
        # loop(): the overlay's threads call it (sd_model_cleanup.loop, ...). Without it a thread's AttributeError was
        # printed while the interpreter shut down, and now and then that aborted it (SIGABRT, -6).
        new = {f"{n}.py": "WHO = 'overlay'\ndef sync(*a, **k): pass\ndef loop(*a, **k): pass\n"
                          "def run_op(*a): print('OP', *a[1:]); return 7\n"
               for n in O.OVERLAY if n not in drop} if mode == "stage-b" else {}
        if mode == "stage-b":   # as build_tinyrover_overlay packs it in every stage-b overlay, bank or not
            new["home_mouth16.py"] = (HERE / "home_mouth16.py").read_text()
        return self.bundle({"__main__.py": (HERE / "tinyrover_overlay.py").read_text(),
                            "home_recovery.py": (HERE / "home_recovery.py").read_text(),
                            "overlay.json": json.dumps({"mode": mode}), **new, **extra,
                            "base-home.json": json.dumps({"release": self.home_id,
                                                          "sha256": sha256 or digest(self.home_app)})})

    def run_app(self, release, *args):
        return subprocess.run([sys.executable, "-I", str(self.versions / release / "app.pyz"), *args],
                              capture_output=True, text=True, timeout=30,
                              env=dict(os.environ, HOME=str(self.base), DECKAI_RELEASE_ID=release))

    def test_home_runs_with_only_the_overlay_modules_replaced(self):
        release = self.overlay()
        for mode in ("--healthcheck", "--serve"):
            p = self.run_app(release, mode)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(json.loads(p.stdout.splitlines()[-1]), {
                "argv": [str(self.home_app), mode], "theme": "overlay", "station": "overlay", "other": "home",
                "lan": "DECKAI_LAN_API_RELEASE overlay=unchanged"})

    def test_a_healthcheck_does_not_even_start_the_station_thread(self):
        """The installer's check before the switch: with an order in the package, nothing of it runs."""
        release = self.overlay(extra={R.MEMBER: json.dumps({"nonce": "c0ffee01", "boot": "b" * 12})})
        p = self.run_app(release, "--healthcheck")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("DECKAI_TINYROVER_OVERLAY", p.stdout)
        self.assertNotIn("DECKAI_ROVER_RESTART", p.stdout)
        with patch.object(O.sys, "argv", [str(self.versions / release / "app.pyz"), "--healthcheck"]),              patch.object(O.Path, "home", return_value=self.base), patch.object(O, "load_overlay"),              patch.object(O, "keep_lan_choice"), patch.object(O.runpy, "run_path"),              patch.object(O.threading, "Thread") as thread, patch.object(O.sys, "path", list(sys.path)):
            self.assertEqual(O.main(), 0)
        thread.assert_not_called()

    def test_restore_runs_the_home_unchanged(self):
        p = self.run_app(self.overlay("restore"), "--serve")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('"station": "home"', p.stdout)
        self.assertIn("overlay=unchanged", p.stdout)

    def test_a_changed_home_or_a_missing_overlay_module_stops_the_start(self):
        for release in (self.overlay(sha256="0" * 64), self.overlay(drop=("tinyrover_station",))):
            for mode in ("--healthcheck", "--serve"):
                p = self.run_app(release, mode)
                self.assertNotEqual(p.returncode, 0)
                self.assertNotIn('"argv"', p.stdout)

    def test_the_tinyrover_units_run_from_the_overlay(self):
        """Review B1: Stage A's provision and acceptance units run from the overlay (its pins and manual patch),
        as the watcher and shadow units do; any other shape is refused."""
        release = self.overlay()
        for op in ("watch", "shadow", "provision", "acceptance"):
            p = self.run_app(release, "--tinyrover", op, release, "/store")
            self.assertEqual((p.returncode, p.stdout.strip()), (7, f"OP {op} {release} /store"))
        for args in (("watch", release), ("probe", release, "/store"), ("acceptance", release, "/store", "x")):
            self.assertEqual(self.run_app(release, "--tinyrover", *args).returncode, 2)
        self.assertEqual(self.run_app(self.overlay("restore"), "--tinyrover", "watch", release, "/store").returncode, 2)

    def test_muse_units_run_from_the_overlay_only(self):
        muse = {"muse_setup.py": "def main(launcher, argv): print('MUSE', launcher.parent.name, *argv); return 9\n"}
        release = self.overlay(extra=muse)
        p = self.run_app(release, "--muse", "link", release)
        self.assertEqual((p.returncode, p.stdout.strip()), (9, f"MUSE {release} link {release}"))
        self.assertEqual(self.run_app(self.overlay("restore", extra=muse), "--muse", "link", release).returncode, 2)

    def test_a_broken_muse_module_fails_the_trial(self):
        p = self.run_app(self.overlay(extra={"muse_link.py": "import nowhere\n"}), "--healthcheck")
        self.assertNotEqual(p.returncode, 0)
        self.assertNotIn('"argv"', p.stdout)


@unittest.skipUnless(shutil.which("openssl") and hasattr(os, "getuid"), "needs openssl and Linux")
class Worker(Fixture):
    """The voice worker that an overlay carries: when it is installed, and when the current one stays."""

    def setUp(self):
        super().setUp()
        self.config = self.base / ".config/deckai"
        self.config.mkdir(parents=True)
        shutil.copy(self.key, self.config / "release.pub")
        for path in (self.base / ".deckai-managed", self.versions.parent, self.versions):
            path.chmod(0o700)
        self.old = self.bundle({"__main__.py": "# worker in use\n"})
        self.pointer = self.config / "consumer-worker"
        self.pointer.write_text(self.old + "\n")
        (self.config / "consumer-policy").mkdir()
        (self.config / "consumer-policy/voice.json").write_text("{}")
        self.new = self.bundle({"__main__.py": "# worker with the router\n"})
        self.parts = {"worker/" + name: (self.versions / self.new / name).read_bytes()
                      for name in ("manifest.json", "manifest.sig", "app.pyz")}
        shutil.rmtree(self.versions / self.new)
        self.exit = 0

    def install(self, parts=None, current=True, pending=None):
        release = self.bundle({"__main__.py": "", "nonce": os.urandom(8), **(self.parts if parts is None else parts)})
        (self.base / ".deckai-managed/managed.json").write_text(json.dumps(
            {"current": release if current else self.home_id, "previous": None, "pending": pending}))

        def run(argv, **_kwargs):
            self.assertEqual(argv[-3:], ["--healthcheck", "--preflight-profile", str(self.config / "consumer-policy/voice.json")])
            return subprocess.CompletedProcess(argv, self.exit)
        return O.install_worker(self.base, self.versions / release / "app.pyz", release, run)

    def test_installed_once_the_release_is_confirmed(self):
        self.assertEqual(self.install(current=False, pending={"target": "x"}), "waiting")   # its own trial
        self.assertFalse((self.versions / self.new).exists())
        self.assertEqual(self.pointer.read_text(), self.old + "\n")
        self.assertEqual(self.install(), "ready")
        self.assertEqual(self.pointer.read_text(), self.new + "\n")
        self.assertEqual(digest(self.versions / self.new / "manifest.json"), self.new)
        self.exit = 1                                       # already there: no second preflight
        self.assertEqual(self.install(), "ready")
        self.assertEqual(self.install(parts={}), "none")
        self.assertEqual([p.name for p in self.versions.glob(".muse-worker-*")], [])

    def test_the_current_worker_stays_when_the_new_one_does_not_pass(self):
        self.exit = 2
        self.assertEqual(self.install(), "preflight_failed")
        with self.assertRaises((ValueError, subprocess.CalledProcessError)):
            self.install(parts={**self.parts, "worker/app.pyz": b"other bytes"})
        with patch.object(O.time, "sleep"), patch.object(O, "install_worker", side_effect=OSError) as tries:
            self.assertEqual(O.worker_loop(self.base, None, "x", lambda _line: None), "failed:OSError")
        self.assertEqual(tries.call_count, 3)               # not a write to the microSD every ten seconds
        self.assertEqual(self.pointer.read_text(), self.old + "\n")
        self.assertFalse((self.versions / self.new).exists())


@unittest.skipUnless(shutil.which("openssl") and shutil.which("git"), "needs openssl and git")
class Build(unittest.TestCase):
    """The real builders on a copy of this checkout's files, committed to a scratch repository."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "repo"
        source = HERE.parent
        for folder, pattern in (("deckai-linux", "*.py"), ("deckai-linux/muse", "*"), ("deckai-linux/tinyrover", "*"), ("deckai-linux/talk_probe", "*"),
                                ("avatar", "*.py"), ("avatar", "*.html"), ("avatar", "*.hpp"), ("vendor/musegadget", "*"),
                                ("vendor/musegadget/noise", "*")):
            (self.repo / folder).mkdir(parents=True, exist_ok=True)
            for path in (source / folder).glob(pattern):
                if path.is_file():
                    shutil.copy(path, self.repo / folder / path.name)
        self.git("init", "-q")
        self.commit()
        self.private, self.public = self.root / "key.pem", self.root / "key.pub"
        for command in (["genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", self.private],
                        ["pkey", "-in", self.private, "-pubout", "-out", self.public]):
            subprocess.run(["openssl", *map(str, command)], check=True, capture_output=True)
        read = lambda name: (HERE / name).read_bytes()
        self.home = self.bundle("home", {name: read(name) for name in B.SAME + B.PINS})

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.autocrlf=false",
                               *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self):
        self.git("add", "-A", "-f")
        self.git("commit", "-q", "-m", "x")
        return self.git("rev-parse", "HEAD")

    def bundle(self, name, members):
        out = self.root / name
        out.mkdir()
        with zipfile.ZipFile(out / "app.pyz", "w") as archive:
            for member, data in members.items():
                archive.writestr(member, data)
        (out / "manifest.json").write_text(json.dumps({"schema": 1, "sha256": digest(out / "app.pyz"),
                                                       "size": (out / "app.pyz").stat().st_size, "source_commit": self.git("rev-parse", "HEAD")}))
        subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(self.private), "-out", str(out / "manifest.sig"),
                        str(out / "manifest.json")], check=True)
        return out

    def test_one_overlay_carries_tinyrover_muse_and_the_worker(self):
        import build_muse_worker as W
        from muse_vendor import MUSE_MEMBERS, NEVER_PACKED
        import ast
        tree = ast.parse((HERE / "voice_runtime.py").read_text(encoding="utf-8"))
        PAYLOAD, PILOT_MODULES = (next(ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign)
                                       and getattr(node.targets[0], "id", None) == name) for name in ("PAYLOAD", "PILOT_MODULES"))
        modules = {n for n in PAYLOAD if n.endswith((".py", ".html"))} - set(W.ADDED) | PILOT_MODULES | {"__main__.py", "consumer_voice.py"}
        base = self.bundle("base", {**{n: b"old" for n in modules}, "player": b"\x7fELF native", "portrait/00-neutral.bmp": b"BM"})
        report = W.package(self.repo, base, self.public, self.private, self.root / "worker")
        with zipfile.ZipFile(self.root / "worker/app.pyz") as archive:
            self.assertEqual(set(archive.namelist()), modules | {*W.ADDED, "player", "portrait/00-neutral.bmp"})
            self.assertEqual(archive.read("player"), b"\x7fELF native")
            self.assertEqual(archive.read("__main__.py"), (HERE / "voice_runtime.py").read_bytes())
        self.assertLessEqual(set(W.ADDED), set(report["changed"]))
        made = B.package(self.repo / "deckai-linux", self.home, digest(self.home / "manifest.json"), self.public, self.private,
                         "stage-b", None, self.root / "overlay", self.root / "worker")
        self.assertLessEqual(MUSE_MEMBERS | {"muse_link.py", "muse/lock.json", "tinyrover_station.py", "worker/app.pyz"}, set(made["members"]))
        self.assertLessEqual(set(B.HOME_VOICE) | {"live_voice.py"}, set(made["members"]))
        with zipfile.ZipFile(self.root / "overlay/app.pyz") as archive:
            self.assertEqual(archive.read("live_voice.py"), (HERE.parent / "avatar/live_voice.py").read_bytes())
        self.assertFalse({f"musegadget/{name}.py" for name in NEVER_PACKED} & set(made["members"]))
        # Without the two restart options nothing in the package can order a restart, by the live way or the old one.
        self.assertFalse({"tinyrover.json", R.MEMBER, "sd-models.json", O.TALK} & set(made["members"]))
        without = made["app_bytes"] - (self.root / "worker/app.pyz").stat().st_size
        self.assertLess(without, B.OVERLAY_LIMIT)
        self.assertEqual(B.OVERLAY_LIMIT, 1536 << 10)   # every package's bytes besides the worker: 1.5 MiB
        # The player's sources moved on: this shortcut must not hide it.
        (self.repo / "avatar/vad.hpp").write_text("// changed\n")
        self.commit()
        with self.assertRaisesRegex(ValueError, "vad.hpp"):
            W.package(self.repo, base, self.public, self.private, self.root / "worker2")

    def test_the_sd_models_are_touched_only_by_a_package_that_orders_it(self):
        import sd_model_cleanup as C
        package = lambda name, mode="stage-b", **more: B.package(self.repo / "deckai-linux", self.home, digest(self.home / "manifest.json"),
                                                                 self.public, self.private, mode, None, self.root / name, **more)
        self.assertIsNone(C.order(package("plain") and self.root / "plain/app.pyz"))
        for n, order in enumerate(({"nonce": "12345678", "action": "delete", "sets": list(C.SETS)},
                                   {"nonce": "12345679", "action": "restore", "sets": ["smolvlm2"]})):
            package(f"order-{n}", sd_models=order)
            self.assertEqual(C.order(self.root / f"order-{n}/app.pyz"), order)
        with self.assertRaises(ValueError):
            package("zipvoice", sd_models={"nonce": "12345678", "action": "delete", "sets": ["zipvoice"]})
        with self.assertRaisesRegex(ValueError, "stage-b"):
            package("restore-mode", "restore", worker_id="c" * 64, sd_models=order)

    def test_only_a_package_with_a_probe_order_carries_the_talk_probe(self):
        import talk_probe as P
        package = lambda name, mode="stage-b", **more: B.package(self.repo / "deckai-linux", self.home, digest(self.home / "manifest.json"),
                                                                 self.public, self.private, mode, None, self.root / name, **more)
        plain = package("plain")
        self.assertFalse({P.MEMBER, "talk_probe.py", *P.members()} & set(plain["members"]))
        order = {"nonce": "0badc0de", "boot": "0123456789ab"}
        made = package("probe", probe=order)
        self.assertLessEqual({P.MEMBER, "talk_probe.py", *P.members()}, set(made["members"]))
        self.assertEqual(P.order(self.root / "probe/app.pyz"), order)
        with zipfile.ZipFile(self.root / "probe/app.pyz") as archive:
            self.assertEqual(archive.read(P.members()[1])[:4], b"RIFF")
            self.assertFalse(any(name.endswith(".sh") for name in archive.namelist()))   # no PipeWire guard
        self.assertLess(made["app_bytes"], B.OVERLAY_LIMIT)
        with self.assertRaises(ValueError):
            package("bad", probe={"nonce": "x", "boot": "0123456789ab"})
        # The answer-quality run: --talk-probe NONCE BOOT quality; its 37 prompts instead of the ten.
        quality = B.probe_order(["0badc0df", "0123456789ab", "quality"])
        self.assertEqual(quality, {"nonce": "0badc0df", "boot": "0123456789ab", "mode": "quality"})
        self.assertEqual(B.probe_order(["0badc0df", "0123456789ab"]), {"nonce": "0badc0df", "boot": "0123456789ab"})
        for bad in (["0badc0df"], ["0badc0df", "0123456789ab", "timing"], ["0badc0df", "0123456789ab", "quality", "x"]):
            with self.assertRaises(ValueError):
                B.probe_order(bad)
        made = package("quality", probe=quality)
        self.assertLessEqual({P.MEMBER, "talk_probe.py", *P.members(quality)}, set(made["members"]))
        self.assertFalse(set(P.members()[1:]) & set(made["members"]))
        self.assertEqual(P.order(self.root / "quality/app.pyz"), quality)
        self.assertLess(made["app_bytes"], B.QUALITY_PROBE_LIMIT)
        self.assertIn("talk_lines.py", made["members"])          # its parts (talk_lines) in every stage-b package
        # --talk-log-replay N: the owner's last N turns, once after Home's start (talk_lines.replay_turn_log).
        import talk_lines
        made = package("replay", talk_log_replay=12)
        self.assertEqual(talk_lines.replay_count(self.root / "replay/app.pyz"), 12)
        self.assertNotIn(talk_lines.REPLAY_MEMBER, plain["members"])
        for bad in (0, 51):
            with self.assertRaises(ValueError):
                package(f"replay-{bad}", talk_log_replay=bad)

    def test_talk_settings_are_checked_when_the_package_is_built(self):
        package = lambda name, mode="stage-b", **more: B.package(self.repo / "deckai-linux", self.home, digest(self.home / "manifest.json"),
                                                                 self.public, self.private, mode, None, self.root / name, **more)
        package("threads", talk=dict([B.talk_setting("tts_threads=3"), B.talk_setting("mouth_timing=asr")]))
        with zipfile.ZipFile(self.root / "threads/app.pyz") as archive:
            self.assertEqual(json.loads(archive.read(O.TALK)), {"tts_threads": 3, "mouth_timing": "asr"})
        realtime = ("filler_cue=true", "tts_threads=3", "short_reference=true")      # batch 6; =false/2/false reverts
        package("realtime", talk=dict(map(B.talk_setting, realtime)))
        with zipfile.ZipFile(self.root / "realtime/app.pyz") as archive:
            self.assertEqual(json.loads(archive.read(O.TALK)), {"filler_cue": True, "tts_threads": 3, "short_reference": True})
        for n, bad in enumerate(({"tts_threads": 8}, {"other": 1}, {})):
            with self.assertRaisesRegex(ValueError, "TALK_OPTIONS"):
                package(f"bad-{n}", talk=bad)
        with self.assertRaisesRegex(ValueError, "stage-b"):
            package("bad-restore", "restore", worker_id="c" * 64, talk={"tts_threads": 3})

    def test_a_stage_b_package_can_name_the_worker_to_go_back_to(self):
        """The way back to the old voice worker that leaves the rover's units alone."""
        package = lambda name, **more: B.package(self.repo / "deckai-linux", self.home, digest(self.home / "manifest.json"),
                                                 self.public, self.private, "stage-b", None, self.root / name, **more)
        made = package("back", worker_id="c" * 64)
        self.assertIn("tinyrover_station.py", made["members"])
        self.assertFalse([name for name in made["members"] if name.startswith("worker/")])
        with zipfile.ZipFile(self.root / "back/app.pyz") as archive:
            self.assertEqual(archive.read("consumer-worker").decode(), "c" * 64 + chr(10))
        with self.assertRaisesRegex(ValueError, "release ID"):
            package("bad", worker_id="c" * 63)

    def test_restore_names_the_worker_to_go_back_to(self):
        made = B.package(self.repo / "deckai-linux", self.home, digest(self.home / "manifest.json"), self.public, self.private,
                         "restore", None, self.root / "restore", worker_id="c" * 64)
        self.assertEqual(made["members"], ["__main__.py", "base-home.json", "consumer-worker", "home_recovery.py", "overlay.json"])
        with zipfile.ZipFile(self.root / "restore/app.pyz") as archive:
            self.assertEqual(archive.read("consumer-worker"), b"c" * 64 + b"\n")

    def test_restore_goes_back_to_the_worker_of_the_pinned_home(self):
        build = lambda home, out: B.package(self.repo / "deckai-linux", home, digest(home / "manifest.json"), self.public,
                                            self.private, "restore", None, self.root / out)
        with self.assertRaisesRegex(ValueError, "names no voice worker"):
            build(self.home, "restore-none")
        with zipfile.ZipFile(self.home / "app.pyz") as archive:
            members = {name: archive.read(name) for name in archive.namelist()}
        build(self.bundle("home-with-worker", {**members, "consumer-worker": b"d" * 64 + b"\n"}), "restore-own")
        with zipfile.ZipFile(self.root / "restore-own/app.pyz") as archive:
            self.assertEqual(archive.read("consumer-worker"), b"d" * 64 + b"\n")


class Parts(unittest.TestCase):
    def test_talk_settings_reach_talk_json_once_the_release_is_confirmed(self):
        with tempfile.TemporaryDirectory() as temp:
            home, app, log, slept = Path(temp), Path(temp) / "app.pyz", Mock(), []
            path = home / ".config/deckai/talk.json"
            path.parent.mkdir(parents=True)
            state = home / ".deckai-managed/managed.json"
            state.parent.mkdir()
            with zipfile.ZipFile(app, "w") as archive:
                archive.writestr(O.TALK, '{"tts_threads": 3}')

            def confirm(_seconds):
                slept.append(path.exists())
                state.write_text('{"current": "r", "pending": null}')
            state.write_text('{"current": "r", "pending": {"target": "r"}}')
            O.talk_settings(home, app, "r", log, confirm)
            self.assertEqual((slept, json.loads(path.read_text())), ([False], {"tts_threads": 3}))      # not during its trial
            log.assert_called_once_with("DECKAI_TALK_SETTINGS tts_threads=3")
            path.write_text('{"mouth_timing": "asr", "tts_threads": 2}')
            O.talk_settings(home, app, "r", log, confirm)
            self.assertEqual(json.loads(path.read_text()), {"mouth_timing": "asr", "tts_threads": 3})
            with patch("consumer_voice.write_private_file") as write:
                O.talk_settings(home, app, "r", log, confirm)       # the same again, at every start of Home
            write.assert_not_called()
            path.write_text("[1]")
            O.talk_settings(home, app, "r", log, confirm)
            self.assertEqual(json.loads(path.read_text()), {"tts_threads": 3})
            with zipfile.ZipFile(app, "w") as archive:
                archive.writestr("overlay.json", "{}")
            path.write_text('{"tts_threads": 4}')
            O.talk_settings(home, app, "r", log, confirm)           # a package without settings leaves them alone
            self.assertEqual(json.loads(path.read_text()), {"tts_threads": 4})

    def test_prune_runs_once_only_after_the_release_is_confirmed(self):
        with tempfile.TemporaryDirectory() as temp:
            home, app, log, slept = Path(temp), Path(temp) / "app.pyz", Mock(), []
            state = home / ".deckai-managed/managed.json"
            state.parent.mkdir()
            state.write_text('{"current": "old", "pending": {"target": "r"}}')
            lines = iter(["DECKAI_RELEASE_PRUNE skipped=busy", "DECKAI_RELEASE_PRUNE kept=7 removed=2 freed_mib=120 free_mib=200"])

            def wait(_seconds):
                slept.append(1)
                state.write_text('{"current": "r", "pending": null}')
            with patch("release_prune.run", side_effect=lambda *a: next(lines)) as run:
                self.assertIn("freed_mib=120", O.prune_loop(home, app, "r", log, wait))
            self.assertEqual(len(slept), 2)                     # its trial, then the busy lock
            self.assertEqual(run.call_count, 2)
            run.assert_called_with(home / ".deckai-managed/cache", app, "r", log)
            with patch("release_prune.run") as run:
                state.write_text('{"current": "old", "pending": {"target": "r"}}')
                self.assertIsNone(O.prune_loop(home, app, "r", log, lambda _s: None, rounds=3))
            run.assert_not_called()                             # a trial that never ends: nothing deleted
            self.assertIn("release_prune.py", B.MODULES["stage-b"])

    def test_one_size_limit_for_the_voice_worker(self):
        import battery_worker_cache
        import build_muse_worker
        self.assertEqual(O.WORKER_LIMITS[2], battery_worker_cache.WORKER_LIMIT)
        self.assertIs(B.WORKER_LIMIT, battery_worker_cache.WORKER_LIMIT)
        self.assertIs(build_muse_worker.WORKER_LIMIT, battery_worker_cache.WORKER_LIMIT)

    def test_the_build_ships_every_new_module(self):
        import build_tinyrover_overlay
        shipped = build_tinyrover_overlay.MODULES["stage-b"]
        self.assertEqual(shipped.count("sd_model_cleanup.py"), 1)
        for name in ("tinyrover_ready.py", "tinyrover_learn.py", "tinyrover_keep.py", "learn_panel.py"):
            self.assertEqual(shipped.count(name), 1)
            self.assertIn(name, (HERE / "home_standby.py").read_text(encoding="utf-8"))

    def test_every_module_the_overlay_loads_is_packed_including_the_tap_microphone(self):
        """2026-12-22: the tap-microphone fix lived only in the worker; Home 435d kept its old EarlyMic."""
        packed = {name.removesuffix(".py") for name in B.MODULES["stage-b"] + B.AVATAR["stage-b"]}
        self.assertLessEqual(set(O.OVERLAY), packed)
        self.assertIn("home_mouth16", packed)   # main() imports it in every stage-b overlay, bank or not
        self.assertLessEqual({"consumer_voice", "jupiter_conversation_audio", "battery_voice_guard"}, set(O.OVERLAY))

    def test_restore_stops_exactly_the_two_station_units(self):
        self.assertEqual(sorted(O.UNITS), sorted((S.STATION_UNIT, S.WATCH_UNIT)))

    def test_every_line_can_be_read_through_a_384_byte_tail_every_2_s(self):
        """The longest real lines, over the log as Home writes it: each is whole in at least five samples."""
        clock, printed = [0.0], []

        def sleep(seconds):
            clock[0] += seconds
        log = O.PacedLog(lambda: clock[0], sleep, lambda text: printed.append((clock[0], text)))
        evidence = [f"DECKAI_TINYROVER_{kind} " + "x" * 210 for kind in
                    ("OP", "STATION", "WATCHER", "LINK", "FRAME1", "FRAME2", "FRAME3", "SESSION", "RECEIPT1", "RECEIPT2")]
        clock[0] = O.FIRST_SYNC + 2.0                       # the first sync hands them over all at once
        for text in evidence:
            log(text)
        log(None)
        log.run()
        self.assertEqual([at for at, _text in printed], [90.0 + 12 * n for n in range(len(evidence))])
        for (_at, text), given in zip(printed, evidence):
            self.assertRegex(text, "^" + given + r" logged=\d\d:\d\d:\d\dZ$")
        journal = sorted(printed + [(0.0, "PROBE " + "p" * 500), (60.0, "PROBE " + "p" * 500)])
        seen = {text: 0 for _at, text in printed}
        for tick in range(0, int(clock[0]) + 20, 2):
            tail = "".join(text + chr(10) for at, text in journal if at <= tick)[-384:]
            for text in seen:
                seen[text] += text in tail
        self.assertGreaterEqual(min(seen.values()), 5, seen)

    def test_the_talk_models_are_read_once_at_start_and_after_each_session_on_ac_only(self):
        import model_storage
        import talk_probe       # its IO_STALL line says whether the preload was reading (9p)
        reading = []
        with tempfile.TemporaryDirectory() as temp:
            root, runtime = Path(temp), Path(temp) / "run"
            (root / "asr").mkdir(parents=True)
            (root / "asr/model.onnx").write_bytes(b"a" * 3000)
            (root / "llm.gguf").write_bytes(b"l" * 500)
            runtime.mkdir()
            (runtime / "talk-note-last").write_text("x")       # a file, not a session
            found = {"llm/Qwen3-0.6B-Q8_0.gguf": ("ssd", root / "llm.gguf"), "asr/sensevoice-small-int8": ("ssd", root / "asr")}
            lines, ticks = [], iter([False, False, True, True, False, False])

            def sleep(_seconds):
                if next(ticks, False):
                    (runtime / "talk-abcd1234").mkdir(exist_ok=True)
                elif (runtime / "talk-abcd1234").exists():
                    (runtime / "talk-abcd1234").rmdir()
            def pick(home, rel, verify, directory):
                reading.append(talk_probe._SHARED.get("preload"))
                return found.get(rel)
            with patch.object(model_storage, "pick", side_effect=pick):
                O.preload_loop(root, None, None, lines.append, sleep, 6, runtime, ac=lambda: True, painted=lambda: None,
                               battery=lambda: 10)
                self.assertIsNone(O.preload(root, lines.append, ac=lambda: False, battery=lambda: 50))  # battery, <= 50 %
                O.preload(root, lines.append, ac=lambda: False, battery=lambda: 51)                     # battery, > 50 %
        self.assertEqual([line.split(" ms=")[0] for line in lines], ["DECKAI_TALK_PRELOAD bytes=3500"] * 3)
        self.assertRegex(lines[0], r"^DECKAI_TALK_PRELOAD bytes=\d+ ms=\d+$")
        self.assertEqual((set(reading), talk_probe._SHARED.get("preload")), ({True}, False))

    def test_a_talk_note_goes_before_the_waiting_station_lines(self):
        """In the VM a STEP1 line waited 5 minutes behind the station's lines and its session was over."""
        clock, printed = [0.0], []
        log = O.PacedLog(lambda: clock[0], lambda s: clock.__setitem__(0, clock[0] + s), lambda text: printed.append(text))
        for n in range(3):
            log(f"DECKAI_TINYROVER_STATION n={n}")
        log.urgent("DECKAI_TALK_STEP1 turn=1")
        log(None)
        log.run()
        self.assertEqual([text.split(" logged=")[0] for text in printed],
                         ["DECKAI_TALK_STEP1 turn=1"] + [f"DECKAI_TINYROVER_STATION n={n}" for n in range(3)])
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "talk-abcd1234").mkdir()
            (Path(temp) / "talk-abcd1234/talk-note").write_bytes(b"DECKAI_TALK_STEP1 turn=1 heard=2300\n")
            (Path(temp) / "talk-abcd1234/talk-cue").write_bytes(b"DECKAI_TALK_CUE hum=kept ms=1830\n")
            (Path(temp) / "talk-abcd1234/talk-en").write_bytes(b"DECKAI_TALK_EN route=espeak why=ok lib=bundled\n")
            paced = Mock()
            O.talk_notes(None, None, None, paced, lambda _s: None, 1, Path(temp))
            (Path(temp) / "talk-abcd1234/talk-note").unlink()
            (Path(temp) / "talk-abcd1234/talk-en").unlink()
            (Path(temp) / "talk-abcd1234/talk-cue").write_bytes(b"DECKAI_TALK_CUE hum=lost ms=1\n")
            O.talk_notes(None, None, None, paced, lambda _s: None, 1, Path(temp))     # only its fixed words
        self.assertEqual([call.args[0] for call in paced.urgent.call_args_list],
                         ["DECKAI_TALK_STEP1 turn=1 heard=2300", "DECKAI_TALK_CUE hum=kept ms=1830",
                          "DECKAI_TALK_EN route=espeak why=ok lib=bundled"])
        self.assertLess(len("DECKAI_TALK_CUE hum=no-store ms=999999 logged=00:00:00Z"), 160)
        paced.assert_not_called()

    def test_the_filler_of_each_turn_and_the_ready_count_reach_the_journal(self):
        """conversation.publish_filler and cues_report (owner 2026-12-23: many fillers, not always 嗯)."""
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "talk-abcd1234").mkdir()
            paced = Mock()
            for name, line in (("talk-cue", b"DECKAI_TALK_CUE hum=cached id=17 len=1040 ms=2\n"),
                               ("talk-cues", b"DECKAI_TALK_CUES ready=12/98\n"),
                               ("talk-cue", b"DECKAI_TALK_CUE hum=skipped ms=1\n"),
                               ("talk-cue", b"DECKAI_TALK_CUE hum=cached id=12 ms=2\n"),
                               ("talk-cues", b"DECKAI_TALK_CUES ready=12/98 x\n")):
                (Path(temp) / "talk-abcd1234" / name).write_bytes(line)
                O.talk_notes(None, None, None, paced, lambda _s: None, 1, Path(temp))
        self.assertEqual({call.args[0] for call in paced.urgent.call_args_list},
                         {"DECKAI_TALK_CUE hum=cached id=17 len=1040 ms=2", "DECKAI_TALK_CUES ready=12/98",
                          "DECKAI_TALK_CUE hum=skipped ms=1"})       # a malformed line is never printed

    def test_the_station_itself_is_not_delayed(self):
        slept, calls, log = [], [], Mock()
        with patch.object(S, "sync", lambda *args, emit, block: calls.append((args, emit, block))), \
             patch.object(S, "pairing_ready", return_value=False), patch.object(S.T, "store"), \
             patch.object(S, "receipt_lines", return_value=["kept 1", "kept 2"]), \
             patch.object(R, "order", return_value=None):
            O.station_loop("home", "launcher", "release", log, slept.append, 2)
        self.assertEqual([call.args for call in log.call_args_list], [("kept 1",), ("kept 2",)])    # once per Home start
        self.assertEqual((slept[0], calls), (60, [(("home", "launcher", "release"), log, {})] * 2))
    def test_each_answer_of_the_voice_worker_gives_one_checked_line(self):
        with tempfile.TemporaryDirectory() as temp:
            note = Path(temp) / "talk-abcd1234/talk-note"
            note.parent.mkdir()
            texts, log = iter(["DECKAI_TALK_STEP1 turn=0 lip=0/3 temp=71", "DECKAI_TALK_STEP1 turn=0 lip=0/3 temp=71",
                               "DECKAI_TALK_STEP1 turn=1 said=hello", "DECKAI_TALK_STEP1 turn=1 heard=2300"]), Mock()
            step = lambda _seconds: note.write_text(next(texts, "") + chr(10))
            O.talk_notes(None, None, None, log, step, 5, Path(temp))
        self.assertEqual([call.args[0] for call in log.urgent.call_args_list],
                         ["DECKAI_TALK_STEP1 turn=0 lip=0/3 temp=71", "DECKAI_TALK_STEP1 turn=1 heard=2300"])

    def test_every_turn_of_a_session_reaches_the_journal_with_its_asr_spec(self):
        # Deck 12-24 (overlay 79dac7e, worker a6a999f1): turn 0's note, then none for turns 1-9. The long sp field
        # (resident_asr: outcome/ms/id/onset/lead) failed TALK_NOTE, so the probe saw no answers. The worker's own
        # talk_note and publish_note, then this overlay's reader, for ten turns of a session.
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from avatar import conversation
        timing = {"clips": 2, "cached_clips": 0, "gaps": 1, "max_gap_ms": 251, "gap_clip": 1, "tts_threads": 3,
                  "cpu_mhz": 3500, "tts_cold": False, "llm_first_ms": 224, "clip_tts_ms": [870, 1260],
                  "clip_audio_ms": [710, 1900], "stages": {"first_phrase": 362, "first_clip_published": 870},
                  "tts_clip1": [1, 2, 31, 24, 2, 27, 1]}
        with tempfile.TemporaryDirectory() as temp:
            live = Path(temp) / "talk-abcd1234"
            live.mkdir()
            log = Mock()
            with patch.object(conversation, "temperature_c", return_value=64):
                for turn in range(10):
                    spec = "0/0/12" if turn == 0 else f"1/{270 + turn}/12/{12000 + 37 * turn}/{500 + turn}"
                    # Turn 0 had a gap (gc, cg: no room left for sp); the gapless turns after it had room.
                    gapless = {**timing, "gaps": 0, "max_gap_ms": 0, "gap_clip": None}
                    note = conversation.talk_note(turn, {"first_audio_ms": 1389, "asr_ms": 15, "llm_first_ms": 295,
                                                         "rtf_pct": 61}, timing if turn == 0 else gapless,
                                                  {"answer_queued_ms": 1389 + turn, "end_wait_ms": 480, "commit_ms": 194,
                                                   "waiting_queued_ms": 196, "cue_gap_ms": 0,
                                                   "endpoint": conversation.ENDPOINT_DETECTORS[0], "asr_spec": spec})
                    conversation.publish_note(live, note)
                    O.talk_notes(None, None, None, log, lambda _s: None, 1, Path(temp))
        told = [call.args[0] for call in log.urgent.call_args_list]
        self.assertEqual([line.split()[1] for line in told], [f"turn={n}" for n in range(10)])
        self.assertTrue(all(" sp=" in line for line in told[1:]), told)    # so, sl while fields are left (24)

    def test_how_the_voice_child_ended_is_printed_once_ahead_of_the_station(self):
        with tempfile.TemporaryDirectory() as temp:
            note = Path(temp) / O.CHILD_END_NOTE
            texts = iter([b"DECKAI_VOICE_CHILD_END code=-9 err=TimeoutError\n", b"heard: something said\n",
                          b"DECKAI_VOICE_CHILD_END code=-9 err=TimeoutError\n"])
            log = Mock()
            O.talk_notes(None, None, None, log, lambda _s: note.write_bytes(next(texts, b"")), 4, Path(temp))
        self.assertEqual([call.args[0] for call in log.urgent.call_args_list],
                         ["DECKAI_VOICE_CHILD_END code=-9 err=TimeoutError"] * 2)     # each session's own line
        log.assert_not_called()

    def test_the_probe_thread_gets_settled_from_the_overlay_it_cannot_import(self):
        # Batch 9 on the Deck: the overlay runs as the package's __main__, so `import tinyrover_overlay` in
        # talk_probe.loop failed and the probe thread ended without a line.
        import talk_probe as P
        seen = []
        with patch.object(P, "loop", lambda *args, **kw: seen.append(kw)):
            O.probe_loop("home", "launcher", "release", print)
        self.assertEqual(seen, [{"settled": O.settled}])
        with tempfile.TemporaryDirectory() as temp:
            app = Path(temp) / "app.pyz"
            with zipfile.ZipFile(app, "w") as archive:
                archive.writestr(P.MEMBER, json.dumps({"nonce": "abcdef30", "boot": "0123456789ab"}))
            lines = []
            with patch.dict(sys.modules, tinyrover_overlay=None), patch.object(P, "REPEAT_FOR", 0), \
                    patch("talk_probe.time.sleep"), patch("tinyrover_station.boot_id", return_value="ffffffffffff"):
                P.loop(Path(temp), app, "r" * 64, lines.append, settled=lambda *_: True)
        self.assertEqual(json.loads(lines[0][len(P.PREFIX):]), {"v": 1, "nonce": "abcdef30", "res": "REFUSED:wrong_boot"})

    def test_a_running_talk_probe_reads_the_same_lines(self):
        import talk_probe as P
        self.addCleanup(P._SHARED.update, notes=None)
        mouth = ("DECKAI_TALK_MOUTH lead_ms=130 paint_lag_ms_p50=12 p90=64 audio_latency_ms=71 device_delay_ms=31"
                 " tail_ms=105 samples=840")
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "talk-abcd1234").mkdir()
            (Path(temp) / "talk-abcd1234/talk-note").write_bytes(b"DECKAI_TALK_STEP1 turn=1 heard=900\n")
            (Path(temp) / "voice-mouth").write_bytes(mouth.encode() + b"\n")
            P._SHARED["notes"] = []
            with patch.dict(sys.modules, talk_probe=P):
                O.talk_notes(None, None, None, Mock(), lambda _s: None, 1, Path(temp))
        self.assertEqual(P._SHARED["notes"], ["DECKAI_TALK_STEP1 turn=1 heard=900", mouth])

    def test_the_mouth_split_line_goes_out_once(self):
        line = "DECKAI_TALK_MOUTH_SPLIT s=93 r=40 c=88 k=35 dn=2 dmax=21 h=0,20,4,3,10,40,90,60,30,8,2,0"
        with tempfile.TemporaryDirectory() as temp:
            note = Path(temp) / "voice-mouth-split"
            note.write_bytes(line.encode() + b"\n")
            log = Mock()
            O.talk_notes(None, None, None, log, lambda _s: None, 2, Path(temp))
            self.assertFalse(note.exists())
        log.urgent.assert_called_once_with(line)
        self.assertIsNone(O.MOUTH_SPLIT.fullmatch("DECKAI_TALK_MOUTH_SPLIT s=93 r=40 c=88 k=35 dn=2 dmax=21 h=0,1"))
        longest = ("DECKAI_TALK_MOUTH_SPLIT s=1000 r=1000 c=1000 k=1000 dn=9999 dmax=9999 h=" + ",".join(["99999"] * 12)
                   + " lo0=99999 lo1=99999 st=99999")
        self.assertTrue(O.MOUTH_SPLIT.fullmatch(longest))
        self.assertLessEqual(len(longest), 200)
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "voice-mouth-split").write_bytes(longest.encode() + b"\n")
            log = Mock()
            O.talk_notes(None, None, None, log, lambda _s: None, 1, Path(temp))
        log.urgent.assert_called_once_with(longest)

    def test_how_long_the_players_microphone_open_took_is_printed_once(self):
        # Deck batch 7: the player's microphone open (avatar/microphone.hpp) is the suspect for state-stale.
        with tempfile.TemporaryDirectory() as temp:
            note = Path(temp) / "voice-mic-open"
            note.write_bytes(b"DECKAI_TALK_MIC_OPEN ms=15016 mode=timeout\n")
            log = Mock()
            O.talk_notes(None, None, None, log, lambda _s: None, 2, Path(temp))
            self.assertFalse(note.exists())
        log.urgent.assert_called_once_with("DECKAI_TALK_MIC_OPEN ms=15016 mode=timeout")

    def test_the_mouth_lead_note_and_urgent_lines_go_out_at_once(self):
        """Review 2026-12-22: STEP1 and MIC_OPEN lines are printed unpaced, ahead of the paced queue."""
        line = ("DECKAI_TALK_MOUTH lead_ms=168 paint_lag_ms_p50=21 p90=48 audio_latency_ms=63"
                " device_delay_ms=42 tail_ms=105 samples=412")     # live_voice.MouthSync.line
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "voice-mouth").write_bytes(line.encode() + b"\n")
            log = Mock()
            O.talk_notes(None, None, None, log, lambda _s: None, 1, Path(temp))
        log.urgent.assert_called_once_with(line)
        self.assertTrue(O.MOUTH.fullmatch("DECKAI_TALK_MOUTH lead_ms=120 paint_lag_ms_p50=20 p90=22"
                                          " audio_latency_ms=none device_delay_ms=none tail_ms=0 samples=1"))
        self.assertIsNone(O.MOUTH.fullmatch("DECKAI_TALK_MOUTH lead_ms=120"))   # the old player note is gone
        printed, slept = [], []
        paced = O.PacedLog(lambda: 0.0, slept.append, printed.append)
        paced("DECKAI_TINYROVER_STATION n=0")
        paced.urgent("DECKAI_TALK_STEP1 turn=1")
        self.assertEqual([line.split(" logged=")[0] for line in printed], ["DECKAI_TALK_STEP1 turn=1"])   # before run()
        self.assertEqual(slept, [])

    def test_jpeg_check_needs_no_pillow(self):
        def data(w=320, h=240, parts=1, bits=8):
            sof = bytes([bits]) + h.to_bytes(2, "big") + w.to_bytes(2, "big") + bytes([parts]) + b"\1\x11\0" * parts
            return (b"\xff\xd8\xff\xe0\0\x04ab\xff\xc0" + (len(sof) + 2).to_bytes(2, "big") + sof + b"\xff\xda\0\2x\xff\xd9")
        S.validate_jpeg(data())
        for bad in (data(w=160), data(h=241), data(parts=3), data(bits=12), data()[:-1], b"\xff\xd8\xff\xd9", b""):
            with self.assertRaises(ValueError):
                S.validate_jpeg(bad)


if __name__ == "__main__":
    unittest.main()
