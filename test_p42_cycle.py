import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import p42_cycle as experiment


class P42Test(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.db = Path(self.folder.name) / "test.sqlite"

    def test_holdouts_are_disjoint(self):
        rows = experiment.freeze()
        all_scenes = [s for group in rows.values() for s in group]
        self.assertEqual(len({s.room for s in all_scenes}), len(all_scenes))
        self.assertEqual(len({s.id for s in all_scenes}), len(all_scenes))
        train = {(s.clearances, s.noise) for (_, role), group in rows.items() if role != "test" for s in group}
        held = {(s.clearances, s.noise) for (_, role), group in rows.items() if role == "test" for s in group}
        self.assertFalse(train & held)

    def test_reopen_preserves_generation_and_does_not_duplicate(self):
        first = experiment.run(self.db, [1])[0]
        repeat, second = experiment.run(self.db, [1, 2])
        self.assertEqual(repeat, first)
        self.assertEqual(second["parent_receipt_sha256"],
                         experiment.digest(json.dumps(first, sort_keys=True)))
        self.assertEqual(experiment.run(self.db, [2]), [second])
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM cycles").fetchone(), (2,))

    def test_no_generation_skip(self):
        with self.assertRaisesRegex(ValueError, "cycle 1 receipt"):
            experiment.run(self.db, [2])

    def test_fail_closed_on_incompatible_checkpoint(self):
        experiment.run(self.db, [1])
        with sqlite3.connect(self.db) as db:
            saved = json.loads(db.execute("SELECT report FROM cycles").fetchone()[0])
            saved["recipe_sha256"] = "old recipe"
            db.execute("UPDATE cycles SET report=?", (json.dumps(saved),))
        with self.assertRaisesRegex(ValueError, "prior receipt"):
            experiment.run(self.db, [2])

    def test_rules_remain_strong_and_both_promotions_denied(self):
        first, second = experiment.run(self.db, [1, 2])
        for result in (first, second):
            self.assertFalse(result["gate_pass"])
            self.assertIn("no_goal_gain_over_simple_reference", result["reasons"])
            self.assertEqual(result["probe_count_per_fit"], 36)
            rows = result["results"]["candidate"]
            for counts in rows.values():
                self.assertEqual(tuple(counts[k] for k in ("goal","unsafe","stale_waits","conflict_hold")), (8,0,1,1))
            for label in result["retained_profiles"]:
                self.assertEqual(rows[label], result["results"]["previous"][label])
        self.assertEqual(second["results"]["previous"]["shift-b"]["unsafe"], 1)
        self.assertEqual(second["results"]["replay_only"]["shift-b"]["unsafe"], 3)


if __name__ == "__main__":
    unittest.main()
