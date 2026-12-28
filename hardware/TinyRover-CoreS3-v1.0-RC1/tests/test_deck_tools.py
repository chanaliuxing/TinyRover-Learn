"""The small helpers a Deck needs: a password without a browser, the link report, the speed check's pictures."""
import asyncio
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOST = Path(__file__).resolve().parent.parent / "host"
sys.path.insert(0, str(HOST))
import event_log    # noqa: E402
import link_check    # noqa: E402
from web_login import Login    # noqa: E402


class Tools(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)

    def test_a_running_console_takes_a_password_made_by_the_command(self):
        file = self.d / "web-login.json"
        login = Login(file)
        self.assertFalse(login.ready)
        made = lambda: subprocess.run([sys.executable, "-B", str(HOST / "web_login.py"), str(file)],
                                      capture_output=True, text=True, check=True).stdout.strip()
        first = made()
        login.refresh()
        self.assertEqual((len(first), file.stat().st_mode & 0o777), (12, 0o600))
        self.assertNotIn(first, file.read_text())
        cookie = asyncio.run(login.check(first, "a"))
        self.assertTrue(login.valid(cookie))
        second = made()
        login.refresh()
        self.assertFalse(login.valid(cookie))
        self.assertIsNone(asyncio.run(login.check(first, "a")))
        self.assertTrue(asyncio.run(login.check(second, "a")))
        file.write_text("{")
        login.refresh()
        self.assertFalse(login.ready)

    def test_the_link_report_reads_only_what_came_after_the_start(self):
        old, new = self.d / "1" / "events.jsonl", self.d / "2" / "events.jsonl"
        for p in (old, new):
            p.parent.mkdir()
        line = lambda ms, trip: json.dumps(dict(type="pad_status", rtt_ms=trip, logged_ns=ms * 10**6), separators=(",", ":")) + "\n"
        old.write_text(line(0, 190))
        sizes = {old.parent: old.stat().st_size}
        with old.open("a") as f:
            f.write(line(5000, 10) + line(5100, 20) + '{"type":"x"}\n')
        new.write_text(line(9000, 30) + line(9400, 40) + '{"type":"pad_status","rtt')
        r = link_check.report(*link_check.answers(self.d, sizes), 4950 * 10**6, 9500 * 10**6)
        self.assertEqual((r["answers"], r["connections"], r["longest_gap_ms"]), (4, 2, 3900))      # it was gone in between
        self.assertEqual((r["trip_ms"]["most"], r["gaps_a_minute"]["3000"]), (40, 13.19))
        event_log.compress(old.parent)              # the console tidied it before the report was made
        self.assertEqual(link_check.report(*link_check.answers(self.d, sizes), 4950 * 10**6, 9500 * 10**6), r)
        self.assertEqual(link_check.report([], [], 0, 0, 60 * 10**9)["answers"], 0)


if __name__ == "__main__":
    unittest.main()
