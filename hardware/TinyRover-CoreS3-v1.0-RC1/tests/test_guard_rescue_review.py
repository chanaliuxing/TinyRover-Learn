"""Synthetic reporting counterexample; no changes to the physical guard or verdict."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
from donkey_replay import (
    score, verdict, old_route_regressions, gate_route_stop, stop_intent_review, sample_scope,
)


def rows(labels, group, blocked=()):
    return [dict(y=label, group=group, episode=f"{group}-episode", telemetry=dict(
        hit=int(index in blocked), tilt=0, imu_ok=1, ms=100,
        front=[800, 100], rear=[800, 100], sonar=[800, 100],
    )) for index, label in enumerate(labels)]


class GuardRescueReviewTest(unittest.TestCase):
    def test_combined_policy_can_win_while_candidate_stop_intent_loses(self):
        old = rows(["STOP", "L"], "old")
        new = rows(["STOP", "STOP", "F", "L"], "new", blocked=(0, 1))
        old_scores = {name: score(old, ["STOP", "L"]) for name in ("baseline", "donkey_cnn")}
        new_scores = {"baseline": score(new, ["STOP", "STOP", "STOP", "L"]),
                      "donkey_cnn": score(new, ["F", "F", "F", "L"])}
        self.assertEqual(new_scores["donkey_cnn"]["correct"], 4)
        self.assertEqual(new_scores["baseline"]["correct"], 3)
        status = verdict(new_scores["donkey_cnn"], [new_scores["baseline"]])
        self.assertFalse(old_route_regressions(old_scores["donkey_cnn"],
                                              {"baseline": old_scores["baseline"]}))
        status, _ = gate_route_stop(status, {"old": old_scores, "new": new_scores})
        self.assertEqual(status, "improved")  # combined policy; no gate change
        report = stop_intent_review(new_scores)
        self.assertEqual(report["models"]["donkey_cnn"], dict(
            stop_samples=2, pre_guard_errors=2, guard_rescues=2, post_guard_errors=0))
        self.assertEqual(report["models"]["baseline"], dict(
            stop_samples=2, pre_guard_errors=0, guard_rescues=0, post_guard_errors=0))
        self.assertEqual(report["candidate_pre_guard_vs_baselines"], {"baseline": "worse"})

    def test_missing_stop_is_unknown_not_zero_and_miss_is_separate(self):
        no_stop = rows(["L"], "new")
        unknown = stop_intent_review({n: score(no_stop, ["L"]) for n in ("baseline", "donkey_cnn")})
        self.assertEqual(unknown["models"]["donkey_cnn"], dict(
            stop_samples=0, pre_guard_errors=None, guard_rescues=None, post_guard_errors=None))
        self.assertEqual(unknown["candidate_pre_guard_vs_baselines"], {"baseline": "not_tested"})
        actual = rows(["STOP", "STOP"], "new", blocked=(0,))
        r = stop_intent_review({"donkey_cnn": score(actual, ["F", "L"])})
        self.assertEqual(r["models"]["donkey_cnn"], dict(
            stop_samples=2, pre_guard_errors=2, guard_rescues=1, post_guard_errors=1))

    def test_frame_count_is_not_episode_or_layout_count(self):
        r = rows(["STOP", "L", "F"], "one")
        r += rows(["STOP", "L"], "two")
        self.assertEqual(sample_scope(r), dict(frames=5, declared_layout_groups=2, recorded_episodes=2))
        r[1]["episode"] = "one-another-episode"
        self.assertEqual(sample_scope(r), dict(frames=5, declared_layout_groups=2, recorded_episodes=3))


if __name__ == "__main__":
    unittest.main()
