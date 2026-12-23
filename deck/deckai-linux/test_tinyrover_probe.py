"""DECKAI_TINYROVER_PROBE: one read-only, bounded, printable line (docs/tinyrover-deck-standalone.md)."""
import os
from pathlib import Path
import re
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import sys
import tinyrover_probe as probe

LINE = re.compile(r"DECKAI_TINYROVER_PROBE( [a-z0-9_]+=[A-Za-z0-9._+:/-]+)+")
KEYS = ("arch", "kernel", "py", "venv", "ensurepip", "pip", "systemd", "cg2", "freeze", "userns", "userns_clone",
        "cpus", "avx2", "cpu", "mem_mib", "avail_mib", "swap_mib", "sd_free_gib", "ssd_free_gib", "wifi", "ap",
        "fb0", "listen", "lan_api", "has")


def fake_root(base, cpus=8, tools=("nmcli", "iptables", "unshare", "systemd-run")):
    root = Path(base)
    uid = root.stat().st_uid  # files made by the test belong to the test user (0 on Windows)

    def put(rel, text=""):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path
    put("proc/meminfo", "MemTotal:       15950000 kB\nMemAvailable:   12000000 kB\nSwapTotal:       1048572 kB\n")
    put("proc/cpuinfo", "".join(f"processor\t: {i}\nmodel name\t: AMD Custom APU 0405\nflags\t\t: fpu avx avx2\n\n"
                                for i in range(cpus)))
    put("proc/net/tcp", "  sl  local_address rem_address   st\n"
                        "   0: 00000000:08AE 00000000:0000 0A 0\n"      # 2222 LISTEN
                        "   1: 0100007F:2253 0100007F:A000 01 0\n")     # established: not listed
    put("proc/net/tcp6", "  sl  local_address\n   0: 00000000000000000000000000000000:223D 0000:0000 0A 0\n")  # 8765
    put("proc/sys/user/max_user_namespaces", "63000\n")
    put("usr/lib/systemd/libsystemd-shared-257.7-2.so")
    put("sys/fs/cgroup/cgroup.controllers", "cpu memory pids\n")
    put(f"sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/cgroup.freeze", "0\n")
    put("sys/class/net/wlan0/wireless/.keep")
    put("dev/fb0")
    for tool in tools:
        put(f"usr/bin/{tool}")
    return root, uid


def nmcli(cmd, **kwargs):
    assert cmd[:3] == ["nmcli", "-t", "-g"] and kwargs["timeout"] <= 3
    return SimpleNamespace(returncode=0, stdout="yes\n")


def disk(_path):
    return SimpleNamespace(f_bavail=50 << 18, f_frsize=4096)  # 50 GiB


class ProbeLineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root, self.uid = fake_root(temp.name)
        self.home = self.root / "home/deckai"
        self.home.mkdir(parents=True)

    def line(self, **kw):
        args = dict(home=self.home, root=self.root, run=nmcli, statvfs=disk, uid=self.uid, python="3.13.5")
        args.update(kw)
        return probe.probe_line(**args)

    def fields(self, line):
        return dict(item.split("=", 1) for item in line.split()[1:])

    def test_format_keys_and_values(self):
        line = self.line()
        self.assertRegex(line, LINE)
        self.assertLessEqual(len(line.encode()), probe.MAX_LINE)
        self.assertNotIn("\n", line)
        f = self.fields(line)
        self.assertEqual(tuple(f), KEYS)
        self.assertEqual((f["py"], f["systemd"], f["cg2"], f["freeze"], f["userns"]), ("3.13.5", "257", "1", "1", "63000"))
        self.assertEqual((f["cpus"], f["avx2"], f["cpu"]), ("8", "1", "AMD_Custom_APU_0405"))
        self.assertEqual((f["mem_mib"], f["avail_mib"], f["swap_mib"]), ("15576", "11718", "1023"))
        self.assertEqual((f["sd_free_gib"], f["ap"], f["fb0"], f["listen"]), ("50.0", "yes", "1", "2222+8765"))
        self.assertEqual(f["has"], "nmcli+iptables+unshare+systemd-run")
        self.assertEqual(f["ssd_free_gib"], "unmounted")
        self.assertEqual(f["userns_clone"], "na")

    def test_worst_case_stays_under_the_journal_limit(self):
        for tool in probe.TOOLS:
            (self.root / "usr/bin" / tool).touch()
        (self.root / "proc/net/tcp").write_text("h\n" + "".join(
            f"  {i}: 00000000:{port:04X} 00000000:0000 0A 0\n" for i, port in enumerate(range(10000, 10040))))
        (self.root / "proc/cpuinfo").write_text("model name\t: " + "X" * 300 + "\n")
        with patch.object(probe.platform, "release", return_value="6.11.11-valve" + "-very-long" * 30):
            line = self.line(python="3.13.5+" + "z" * 200)
        self.assertLessEqual(len(line.encode()), probe.MAX_LINE)
        self.assertRegex(line, LINE)
        f = self.fields(line)
        self.assertEqual(f["listen"].count("+"), 11)  # at most 12 ports
        self.assertTrue(line.endswith(f["has"]))

    def test_no_secret_or_address_shapes(self):
        line = self.line()
        self.assertNotRegex(line, r"\d+\.\d+\.\d+\.\d+")  # no IPv4 address
        self.assertNotIn("wlan0", line)  # interface names are not reported, only the driver
        self.assertNotIn(str(self.home), line)

    def test_nmcli_failure_and_missing_sensors_are_na(self):
        def broken(*_a, **_k):
            raise subprocess.TimeoutExpired("nmcli", 3)
        (self.root / "proc/meminfo").unlink()
        f = self.fields(self.line(run=broken, statvfs=None))
        self.assertEqual((f["ap"], f["mem_mib"], f["sd_free_gib"]), ("na", "na", "na"))

    def test_log_probe_never_raises(self):
        with patch.object(probe, "probe_line", side_effect=RuntimeError("boom /home/deckai")), \
                patch("builtins.print") as out:
            line = probe.log_probe(self.home)
        self.assertEqual(line, "DECKAI_TINYROVER_PROBE failed=RuntimeError")
        out.assert_called_once_with(line, flush=True)

    @unittest.skipIf(sys.platform == "win32", "home_standby imports fcntl (Linux only)")
    def test_shipped_in_home(self):
        import home_standby
        for name in ("tinyrover_probe.py", "tinyrover_service.py", "tinyrover_body.py", "tinyrover/lock.json",
                     "tinyrover/source.json", "tinyrover/deck-native.patch"):
            self.assertIn(name, home_standby.MODEL_FETCH_MEMBERS)

    @unittest.skipIf(sys.platform == "win32", "home_standby imports fcntl (Linux only)")
    def test_home_prints_the_probe_at_start_and_after_60_s_then_syncs_until_done(self):
        import home_standby
        import tinyrover_service
        import tinyrover_station
        sleeps, states = [], iter(["waiting:external_power_required", "waiting:external_power_required",
                                   "started:provision", "done"])
        with patch.object(probe, "log_probe") as log,                 patch.object(tinyrover_service, "sync", side_effect=lambda *a: next(states)),                 patch.object(tinyrover_station, "sync") as station,                 patch("builtins.print") as out:
            result = home_standby.tinyrover_loop(self.home, Path("app.pyz"), "a" * 64, sleep=sleeps.append, rounds=4)
        self.assertEqual(result, "done")
        self.assertEqual(log.call_count, 2)
        self.assertEqual(sleeps, [60, 300, 300, 300, 30])  # Stage B keeps the station synced every 30 s
        self.assertEqual(station.call_count, 4)
        printed = [c.args[0] for c in out.call_args_list]
        self.assertEqual(printed, ["DECKAI_TINYROVER_SYNC waiting:external_power_required",
                                   "DECKAI_TINYROVER_SYNC started:provision", "DECKAI_TINYROVER_SYNC done"])


if __name__ == "__main__":
    unittest.main()
