"""Offline synthetic fixture only: real watcher, no shadow export or actuators."""
import contextlib
import json
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from test_donkey_replay import fixture
from donkey_queue import VisualQueue

HOST = Path(__file__).resolve().parents[1] / "host"

class WatchExposureTest(unittest.TestCase):
    def test_same_process_picks_up_new_data_and_keeps_missing_stop_unpassed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "captures"
            data.mkdir()
            routes = root / "routes.json"
            routes.write_text(json.dumps({"old": ["room-2"], "new": ["room-3"]}))
            log = root / "watch.log"
            db = root / "ledger.sqlite"
            with log.open("wb") as out:
                process = subprocess.Popen([sys.executable, str(HOST / "donkey_queue.py"),
                    "--db", str(db), "watch", "--data", str(data), "--routes", str(routes),
                    "--scratch", str(root)], stdout=out)
                try:
                    def wait_for(predicate):
                        deadline = time.monotonic() + 100
                        while time.monotonic() < deadline:
                            for line in log.read_bytes().splitlines(keepends=True):
                                if line.endswith(b"\n"):
                                    record = json.loads(line)
                                    if predicate(record):
                                        return record
                            self.assertIsNone(process.poll(), "watcher exited unexpectedly")
                            time.sleep(.2)
                        self.fail("watcher event timed out")
                    wait_for(lambda r: r["status"] == "need_demonstrations")
                    # Publish whole finished fixtures before the next watcher scan.
                    ready = root / "ready"
                    ready.mkdir()
                    fixture(ready)
                    shutil.rmtree(ready / "room-3-STOP")
                    ready.rename(data)
                    first = wait_for(lambda r: r["status"] == "finished")
                    self.assertNotEqual(first["decision"], "improved")
                    ready.mkdir()
                    fixture(ready, groups=(4,))
                    episode = ready / "room-4-STOP"
                    episode.rename(data / episode.name)
                    second = wait_for(lambda r: r["status"] == "finished" and r["job"] != first["job"])
                    self.assertIsNone(process.poll())
                    self.assertNotEqual(second["decision"], "improved")
                    with contextlib.closing(VisualQueue(db)) as queue:
                        self.assertEqual(queue.db.execute("SELECT count(*) FROM visual_jobs").fetchone()[0], 2)
                        for receipt in (first, second):
                            self.assertFalse(receipt["published"])
                            bundle = root / receipt["job"]
                            queue.export(receipt["job"], bundle)
                            report = json.loads((bundle / "report.json").read_text())
                            self.assertEqual(report["stop_evidence"]["old"]["stop_samples"], 1)
                            self.assertEqual(report["stop_evidence"]["new"], {
                                "status": "not_tested", "stop_samples": 0,
                                "raw_missed_stop": None, "missed_stop": None})
                            self.assertNotEqual(report["status"], "improved")
                        self.assertEqual(queue.shadow_jobs(), [])
                        self.assertIsNone(queue.review_state()["job"])
                    print("PASS real CPU watcher: same PID picked up second finished dataset; 2 unique receipts, missing new STOP null, no approved shadow or publication")
                finally:
                    process.terminate()
                    process.wait(timeout=30)

if __name__ == "__main__":
    unittest.main()
