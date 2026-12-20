import os
from pathlib import Path
import signal
import sys
import tempfile
import unittest

from trainer_lifecycle import StopRequested, TrainerDeadline, run_trainer


class TrainerLifecycleTest(unittest.TestCase):
    def test_deadline_reaps_real_process_even_when_term_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            pidfile=Path(d)/"pid"
            command=[sys.executable,"-c",
                     "import os,signal,sys,time; from pathlib import Path; "
                     "signal.signal(signal.SIGTERM,signal.SIG_IGN); "
                     "Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(10)",
                     str(pidfile)]
            with self.assertRaises(TrainerDeadline):
                run_trainer(command,env=os.environ,seconds=0.7,stop_signal=None,grace=0.1)
            with self.assertRaises(ProcessLookupError):
                os.kill(int(pidfile.read_text()),0)

    def test_stop_before_spawn_leaves_no_process(self):
        with self.assertRaises(StopRequested) as exc:
            run_trainer(["/nonexistent"],env=os.environ,seconds=1,stop_signal=lambda:signal.SIGTERM)
        self.assertEqual(exc.exception.signum,signal.SIGTERM)
