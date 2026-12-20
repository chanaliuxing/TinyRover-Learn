import dataclasses as dc
import tempfile
import unittest
from pathlib import Path

from roverloop import BASE, Loop, fixture


class TestLoop(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "state.sqlite"
        self.loop = Loop(self.path)
        self.addCleanup(self.loop.close)
        self.train = fixture("train")
        self.held = fixture("held")

    def test_improvement_and_rejection_survive_restart(self):
        first = self.loop.run("first", self.train, self.held)
        self.assertTrue(first["promoted"])
        self.assertEqual(first["before"], {"new-task": 0, "old-task": 1})
        self.assertEqual(first["after"], {"new-task": 1, "old-task": 1})
        self.assertEqual(BASE, (1.0, 0.0))
        self.loop.close()
        second = Loop(self.path)
        try:
            bad = second.run("second", fixture("train", bad=True), self.held)
            self.assertFalse(bad["promoted"])
            self.assertEqual(bad["reason"], "old_task_regression")
            self.assertEqual(second.active()[0], first["candidate"])
            later = second.run("third", self.train, self.held)
            self.assertEqual(later["parent"], first["candidate"])
            self.assertEqual(later["reason"], "no_new_task_gain")
        finally:
            second.close()

    def test_retry_returns_original_receipt_but_changed_inputs_fail(self):
        first = self.loop.run("one", self.train, self.held)
        self.assertEqual(self.loop.run("one", self.train, self.held), first)
        with self.assertRaisesRegex(ValueError, "different inputs"):
            self.loop.run("one", fixture("train", bad=True), self.held)
        self.assertEqual(self.loop.db.execute("SELECT count(*) FROM rounds").fetchone()[0], 1)

    def test_session_leak_is_rejected(self):
        bad = (dc.replace(self.held[0], session=self.train[0].session), *self.held[1:])
        with self.assertRaisesRegex(ValueError, "session leakage"):
            self.loop.run("leak", self.train, bad)
        self.assertIsNone(self.loop.active()[0])

    def test_layout_leak_is_rejected_even_with_other_session(self):
        bad = (dc.replace(self.held[0], layout=self.train[0].layout), *self.held[1:])
        with self.assertRaisesRegex(ValueError, "layout leakage"):
            self.loop.run("leak", self.train, bad)

    def test_incomplete_eval_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "groups"):
            self.loop.run("missing", self.train, (self.held[0],))
