"""Check compile arguments with synthetic inputs. Never run a compiler or open device files."""
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location("build_rgb", Path(__file__).resolve().parents[1] / "firmware/cores3/build_rgb.py")
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


class Build(unittest.TestCase):
    def flags(self, *extra):
        args = ["build_rgb.py", "--version", "1", "--jpeg-zip", "synthetic", "--output", "unused", *extra]
        with mock.patch.object(sys, "argv", args), mock.patch.object(Path, "is_file", return_value=True), \
             mock.patch.object(Path, "read_bytes", return_value=b""), mock.patch.object(Path, "write_bytes"), \
             mock.patch.object(build, "DIGEST", build.hashlib.sha256(b"").hexdigest()), \
             mock.patch.object(build.zipfile, "ZipFile"), mock.patch.object(build.subprocess, "run") as run, \
             mock.patch.object(build.tempfile, "TemporaryDirectory") as tmp:
            tmp.return_value.__enter__.return_value = "/synthetic"
            build.main()
            run.assert_called_once()
            cmd = run.call_args.args[0]
            self.assertEqual(cmd[:2], ["arduino-cli", "compile"])
            return next(v for v in cmd if v.startswith("compiler.cpp.extra_flags="))

    def test_explicit_profile_only(self):
        default = self.flags()
        self.assertNotIn("GUIDE", default)
        self.assertEqual(self.flags("--experimental-guide-tof1"),
                         default + " -DTINYROVER_GUIDE=1 -DTINYROVER_GUIDE_TOF1=1")
