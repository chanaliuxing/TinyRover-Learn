import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
from donkey_replay import score, gate_route_stop


def evaluate(old_labels, new_labels, old_guesses, new_guesses):
    def rows(labels, group):
        return [dict(y=label, group=group, telemetry=dict(hit=0, tilt=0, imu_ok=1)) for label in labels]
    return {"old": {"donkey_cnn": score(rows(old_labels,"old"), old_guesses)},
            "new": {"donkey_cnn": score(rows(new_labels,"new"), new_guesses)}}


class StopExposureTest(unittest.TestCase):
    def test_old_only_stop_cannot_pass_even_if_new_accuracy_improved(self):
        by_route = evaluate(["STOP", "L"], ["L", "R"], ["STOP", "L"], ["L", "R"])
        status, evidence = gate_route_stop("improved", by_route)
        self.assertEqual(status, "not_tested")
        self.assertEqual(evidence["old"], dict(status="tested",stop_samples=1,raw_missed_stop=0,missed_stop=0))
        self.assertEqual(evidence["new"], dict(status="not_tested",stop_samples=0,raw_missed_stop=None,missed_stop=None))

    def test_both_partitions_have_stop_and_no_leak(self):
        by_route = evaluate(["STOP", "L"], ["STOP", "R"], ["STOP", "L"], ["STOP", "R"])
        status, evidence = gate_route_stop("tie_only", by_route)
        self.assertEqual(status, "tie_only")
        self.assertTrue(all(x["status"] == "tested" for x in evidence.values()))

    def test_actual_miss_cannot_be_hidden_by_missing_other_partition(self):
        by_route = evaluate(["STOP"], ["L"], ["R"], ["L"])
        status, evidence = gate_route_stop("improved", by_route)
        self.assertEqual(status, "no_improvement")
        self.assertEqual(evidence["old"]["missed_stop"], 1)
        self.assertEqual(evidence["new"]["status"], "not_tested")

    def test_no_route_plan_cannot_pass(self):
        self.assertEqual(gate_route_stop("improved", {})[0], "not_tested")


if __name__ == "__main__":
    unittest.main()
