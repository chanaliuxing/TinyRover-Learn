from contextlib import closing
import math
from pathlib import Path
import signal
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from pretrained_supervisor import BaseUnavailable, Volume, preflight, run, verify_pinned_base

class SupervisorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.database = self.root/"db"
        self.database.touch()
        self.scratch = self.root/"scratch"
        self.scratch.mkdir()

    def test_real_shared_capacity_adds_both_budgets(self):
        with patch("pretrained_supervisor.probe",return_value=Volume(
                 self.database.stat().st_dev, 100)):
            reasons, _ = preflight(self.database,self.scratch,60,60,False)
            self.assertEqual(reasons,["shared_capacity"])

    def test_required_mount_not_present(self):
        reasons, info = preflight(self.database,self.scratch,1,1,True)
        self.assertEqual(reasons,["scratch_mount_missing"])
        self.assertEqual(info["scratch"]["device"],info["ledger"]["device"])

    def test_missing_root_does_not_launch_or_fall_back(self):
        events = []
        with patch("pretrained_supervisor.time.sleep") as sleep:
            code, result = run(self.database,self.root,self.scratch/"absent",
                               max_checks=4,initial=0.1,maximum=0.2,
                               event=events.append,attempt=lambda *args:self.fail("started"))
        self.assertEqual((code,result),(75,None))
        self.assertEqual([x["delay_seconds"] for x in events],[0.1,0.2,0.2,0])
        self.assertEqual([e["reasons"] for e in events],[["scratch_unavailable"]]*4)
        self.assertEqual(sleep.call_count,3)

    def test_real_sqlite_page_ceiling_is_runtime_retry_not_os_preflight(self):
        events = []
        count = 0
        def attempt(*args):
            nonlocal count
            count += 1
            if count == 1:
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute("CREATE TABLE test(blob BLOB)")
                    pages, = db.execute("PRAGMA page_count").fetchone()
                    db.execute(f"PRAGMA max_page_count={pages}")
                    db.execute("INSERT INTO test VALUES(zeroblob(200000))")
            return {"from":"attempt"}
        with patch("pretrained_supervisor.time.sleep"):
            result = run(self.database,self.root,self.scratch,
                         scratch_bytes=1,ledger_bytes=1,initial=0.05,
                         event=events.append,attempt=attempt)
        self.assertEqual(result,(0,{"from":"attempt"}))
        self.assertEqual([e["event"] for e in events],["attempt","waiting","attempt"])
        self.assertEqual(events[1]["reasons"],["ledger"])

    def test_existing_ledger_symlink_is_not_a_probed_ledger(self):
        link = self.root/"link"
        link.symlink_to(self.database)
        with self.assertRaisesRegex(ValueError,"existing regular file"):
            preflight(link,self.scratch,1,1,False)

    def test_invalid_bounds_and_bad_model_do_not_retry(self):
        with self.assertRaisesRegex(ValueError,"invalid"):
            run(self.database,self.root,self.scratch,initial=math.nan)
        events = []
        def attempt(*args):
            raise ValueError("incompatible manifest")
        with self.assertRaisesRegex(ValueError,"incompatible"):
            run(self.database,self.root,self.scratch,scratch_bytes=1,ledger_bytes=1,
                event=events.append,attempt=attempt)
        self.assertEqual([x["event"] for x in events],["attempt"])


    def test_pinned_base_mismatch_and_missing_are_distinct(self):
        with self.assertRaises(BaseUnavailable) as missing:
            verify_pinned_base(self.root)
        self.assertEqual((missing.exception.boundary, missing.exception.name),
                         ("pinned_model_unavailable","config.json"))
        (self.root/"config.json").write_text("{}")
        with self.assertRaises(BaseUnavailable) as invalid:
            verify_pinned_base(self.root)
        self.assertEqual((invalid.exception.boundary, invalid.exception.name),
                         ("pinned_model_invalid","config.json"))

    def test_repeat_interruption_stops_and_generic_exit_is_fatal(self):
        events = []
        def killed(*args):
            raise subprocess.CalledProcessError(-signal.SIGKILL, ["trainer"])
        def bad(*args):
            raise subprocess.CalledProcessError(1, ["trainer"])
        opts=dict(scratch_bytes=1,ledger_bytes=1,initial=0.05,event=events.append)
        with patch("pretrained_supervisor.time.sleep") as sleep:
            self.assertEqual(run(self.database,self.root,self.scratch,attempt=killed,
                                 max_interruptions=1,**opts),(75,None))
            self.assertEqual(sleep.call_count,1)
        self.assertEqual([e["event"] for e in events],
                         ["attempt","waiting","attempt","retry_exhausted"])
        self.assertEqual(events[-1]["signal"],9)
        with self.assertRaises(subprocess.CalledProcessError):
            run(self.database,self.root,self.scratch,attempt=bad,**opts)
