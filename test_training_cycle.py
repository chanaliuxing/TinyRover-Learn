import dataclasses as dc
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from training_cycle import Lab, dataset, demo, paired_batches


class TrainingTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/"trial.sqlite"
        self.lab = Lab(self.path)
        self.addCleanup(self.lab.close)
        self.a, self.b, self.bad = dataset()

    def test_two_rounds_each_improves_over_equal_compute_and_preserves_old(self):
        one, two = [self.lab.run(*trial) for trial in (self.a,self.b)]
        for receipt, batch in ((one,self.a),(two,self.b)):
            focus = batch[4]
            self.assertTrue(receipt["promoted"])
            self.assertEqual(receipt["control_score"][focus]["correct"], 0)
            self.assertEqual(receipt["test_score"][focus]["correct"], 16)
            self.assertEqual(receipt["fixture_rule_score"], receipt["test_score"])
            self.assertTrue(all(s["correct"] == s["examples"] and s["false_go"] == 0
                                for s in receipt["test_score"].values()))
        self.assertEqual(two["parent"], one["active"])
        self.assertEqual(one["base_digest"], two["base_digest"])

    def test_same_number_of_optimizer_examples_and_shared_replay(self):
        for _, replay, new, _, _ in (self.a,self.b):
            control, candidate = paired_batches(replay,new)
            self.assertEqual(len(control),len(candidate))
            self.assertEqual(control[:len(replay)], candidate[:len(replay)])
            self.assertEqual(candidate[len(replay):],new)
            self.assertTrue(all(e in replay for e in control[len(replay):]))

    def test_poisoned_batch_is_rejected_instead_of_changing_pointer(self):
        self.lab.run(*self.a)
        two = self.lab.run(*self.b)
        rejected = self.lab.run(*self.bad)
        self.assertFalse(rejected["promoted"])
        self.assertIn("false_go_on_holdout", rejected["reasons"])
        self.assertEqual(self.lab.active()[0], two["active"])
        self.assertEqual(self.lab.db.execute("select count(*) from versions").fetchone()[0], 3)

    def test_same_trial_is_idempotent_and_changed_contract_rejected(self):
        receipt = self.lab.run(*self.a)
        self.assertEqual(self.lab.run(*self.a),receipt)
        tag, replay, new, hold, focus = self.a
        new = (dc.replace(new[0],label=-new[0].label),)+new[1:]
        with self.assertRaisesRegex(ValueError, "different inputs"):
            self.lab.run(tag,replay,new,hold,focus)
        self.assertEqual(self.lab.active()[0],receipt["active"])

    def test_identifier_change_cannot_hide_duplicate_features(self):
        tag,replay,new,hold,focus = self.a
        hold = (dc.replace(hold[0],features=replay[0].features),)+hold[1:]
        with self.assertRaisesRegex(ValueError,"split leakage"):
            self.lab.run(tag,replay,new,hold,focus)

    def test_prior_holdout_cannot_be_used_for_training_or_second_gate(self):
        self.lab.run(*self.a)
        tag,replay,new,hold,focus = self.b
        for candidate in ((tag,replay+self.a[3],new,hold,focus),
                          (tag,replay,new,self.a[3]+hold,focus)):
            with self.assertRaisesRegex(ValueError,"cross-trial holdout leakage"):
                self.lab.run(*candidate)

    def test_model_output_cannot_act_as_label(self):
        tag,replay,new,hold,focus = self.a
        new=(dc.replace(new[0],label_source="model_guess"),)+new[1:]
        with self.assertRaisesRegex(ValueError,"non-independent label"):
            self.lab.run(tag,replay,new,hold,focus)

    def test_restart_rollback_rejects_stale_version(self):
        one=self.lab.run(*self.a)
        two=self.lab.run(*self.b)
        sibling=Lab(self.path)
        self.addCleanup(sibling.close)
        with self.assertRaisesRegex(ValueError,"stale rollback"):
            sibling.rollback(one["active"],"stale")
        self.assertEqual(sibling.rollback(two["active"],"verified rollback"),one["active"])
        self.assertEqual(self.lab.active()[0],one["active"])
        self.assertEqual(sibling.run(*self.b),two)
        self.assertEqual(sibling.active()[0],one["active"],"duplicate trial must not re-promote")

    def test_real_child_process_exit_before_commit_and_resume(self):
        child = subprocess.run([sys.executable,"-c",
             "import os,sys; from training_cycle import Lab,dataset; "
             "Lab(sys.argv[1]).run(*dataset()[0],fault=lambda:os._exit(73))",
             str(self.path)],check=False)
        self.assertEqual(child.returncode,73)
        self.assertEqual(self.lab.active()[0],"base")
        self.assertEqual(self.lab.db.execute("select count(*) from exposure").fetchone()[0],0)
        self.assertTrue(self.lab.run(*self.a)["promoted"])

    def test_durable_worker_resumes_after_kill(self):
        self.lab.submit(*self.a)
        child = subprocess.run([sys.executable,"-c",
            "import os,sys; from training_cycle import Lab; "
            "Lab(sys.argv[1]).work_one(fault=lambda:os._exit(74))", str(self.path)],check=False)
        self.assertEqual(child.returncode,74)
        self.assertEqual(self.lab.active()[0],"base")
        self.assertTrue(self.lab.work_one()["promoted"])
        self.assertIsNone(self.lab.work_one())
        self.lab.submit(*self.a)
        self.assertIsNone(self.lab.work_one())

    def test_bad_manifest_does_not_wedge_queue(self):
        self.lab.submit(*self.a)
        self.assertTrue(self.lab.work_one()["promoted"])
        tag,replay,new,hold,focus=self.b
        self.lab.submit("leaky",replay+self.a[3],new,hold,focus)
        self.lab.submit(*self.b)
        rejected=self.lab.work_one()
        self.assertEqual(rejected["reasons"],["manifest_rejected"])
        self.assertTrue(self.lab.work_one()["promoted"])
        self.assertIsNone(self.lab.work_one())

    def test_deterministic_receipts_across_fresh_databases(self):
        self.assertEqual(demo(Path(self.temp.name)/"one"),demo(Path(self.temp.name)/"two"))


if __name__ == "__main__":
    unittest.main()
