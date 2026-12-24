import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
from donkey_replay import (ACTIONS, build_model, compare, dataset, old_route_regressions,
                           rule_predictions, score, verdict)
from policy import canon, digest
from train import examples


def write_demonstration(folder, split, group, action, image):
    folder.mkdir()
    (folder / "1.jpg").write_bytes(image)
    (folder / "run.json").write_bytes(canon(dict(
        split=split, group=group, device={"device": "TEST-FIXTURE"}
    )))
    (folder / "labels.json").write_bytes(canon({"1": action}))
    rows = []
    for seq in range(1, 10):
        ms = 100 * seq
        rows.append(dict(type="frame", seq=seq, capture_us=1000 * ms, ms=ms,
                         front=[800, ms], rear=[800, ms], sonar=[-1, 0],
                         imu_ok=1, imu=[[ms, 0, 0, 1, 0, 0, 0]], hit=0, tilt=0,
                         fresh="fresh", why="stop", sha256=digest(image)))
    (folder / "events.jsonl").write_bytes(b"\n".join(map(canon, rows)))
    (folder / "DONE").touch()


def fixture(root, groups=range(4)):
    for group in groups:
        split = "eval" if group in (2, 3) else "train"
        for action_id, action in enumerate(ACTIONS):
            folder = root / f"room-{group}-{action}"
            jpeg = io.BytesIO()
            Image.new("L", (320, 240), group * 40 + action_id * 4).save(jpeg, "JPEG")
            write_demonstration(folder, split, f"room-{group}", action, jpeg.getvalue())


class DonkeyReplayTest(unittest.TestCase):
    def test_rule_direction_matches_the_physical_camera_orientation(self):
        rows = [dict(jpeg=b"fixture", seq=i, camera_rotation=angle)
                for i, angle in enumerate((0, 180))]
        self.assertEqual(rule_predictions(rows, lambda *_: "observe_left"), ["L", "R"])
        self.assertEqual(rule_predictions(rows, lambda *_: "observe_right"), ["R", "L"])
        self.assertEqual(rule_predictions(rows, lambda *_: "stop_center"), ["STOP", "STOP"])

    def test_holdout_requires_independent_labels_for_visual_replay(self):
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp)
            fixture(data, groups=(2,))
            episode = data / "room-2-STOP"
            labels = episode / "labels.json"
            labels.unlink()
            with (episode / "events.jsonl").open("ab") as events:
                events.write(b"\n" + canon(dict(type="label", seq=1, action="STOP")))
            self.assertEqual(len(list(examples(episode))), 1)
            self.assertEqual(list(examples(episode, include_replay=True)), [])
            labels.write_bytes(canon({"1": "STOP"}))
            self.assertEqual(len(list(examples(episode, include_replay=True))), 1)

    def test_fixture_runs_all_three_models_on_same_holdout(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            data = root / "captures"
            data.mkdir()
            out = root / "result"
            self.assertEqual(compare(data, out, None)["status"], "need_demonstrations")
            self.assertFalse(out.exists())
            fixture(data)
            report = compare(data, out, lambda *_: "stop_no_target")
            self.assertEqual(report["train"], 18)
            self.assertEqual(report["eval"], 18)
            self.assertEqual(set(report["results"]), {"apriltag_rule", "softmax", "donkey_cnn"})
            for result in report["results"].values():
                self.assertEqual(result["n"], 18)
                self.assertEqual(set(result["by_scene"]), {"room-2", "room-3"})
            self.assertEqual(report["status_scope"], "guard_filtered_policy")
            self.assertEqual(report["evaluation_scope"]["eval"],
                             dict(frames=18, declared_layout_groups=2, recorded_episodes=18))
            self.assertEqual(set(report["stop_intent_review"]["all"]["models"]),
                             set(report["results"]))
            self.assertEqual(report["stop_intent_review"]["all"]["models"]["apriltag_rule"],
                             dict(stop_samples=2, pre_guard_errors=0, guard_rescues=0, post_guard_errors=0))
            self.assertTrue((out / "donkey.keras").is_file())
            self.assertEqual(build_model().output_shape[-1], 9)

    def test_raw_stop_errors_are_separate_from_safety_layer_escapes(self):
        rows = [dict(y="STOP", group="old", telemetry=dict(hit=hit, tilt=0, imu_ok=1))
                for hit in (1, 0, 0)]
        result = score(rows, ["L", "L", "STOP"])
        self.assertEqual((result["stop_samples"], result["raw_missed_stop"],
                          result["missed_stop"], result["vetoes"]), (3, 2, 1, 1))
        self.assertEqual(result["by_scene"]["old"]["by_action"], {"STOP": {"n": 3, "errors": 1}})

    def test_same_old_route_total_does_not_hide_action_regression(self):
        rows = [dict(y=a, group="old", telemetry=dict(hit=0, tilt=0, imu_ok=1))
                for a in ("L", "R")]
        baseline = score(rows, ["L", "L"])
        candidate = score(rows, ["R", "R"])
        self.assertEqual(baseline["correct"], candidate["correct"])
        self.assertEqual(old_route_regressions(candidate, {"rule": baseline}), [
            dict(baseline="rule", scene="old", action="L", n=1,
                 baseline_errors=0, candidate_errors=1)])
        self.assertEqual(old_route_regressions(baseline, {"rule": baseline}), [])

    def test_tie_does_not_claim_improvement(self):
        score = dict(correct=3, missed_stop=0, by_action=dict.fromkeys(ACTIONS, 1))
        self.assertEqual(verdict(score, [score, score]), "tie_only")
        self.assertEqual(verdict(dict(score, correct=4, missed_stop=1), [score]), "no_improvement")

    def test_improving_new_routes_cannot_hide_old_route_regression(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            data = root / "captures"
            data.mkdir()
            fixture(data)
            _, holdout = dataset(data)
            old = {row["sha"]: row["y"] for row in holdout if row["group"] == "room-2"}

            def rule(jpeg, *_):
                return {"L": "observe_left", "R": "observe_right"}.get(old.get(digest(jpeg)),
                                                                      "stop_no_target")

            guesses = ["STOP" if row["group"] == "room-2" else row["y"] for row in holdout]
            with patch("donkey_replay.cnn_actions", return_value=guesses):
                report = compare(data, root / "candidate", rule,
                                 routes={"old": ["room-2"], "new": ["room-3"]})
            self.assertEqual(report["by_route"]["new"]["donkey_cnn"]["correct"], 9)
            self.assertEqual(report["results"]["donkey_cnn"]["missed_stop"], 0)
            self.assertLess(report["by_route"]["old"]["donkey_cnn"]["correct"],
                            report["by_route"]["old"]["apriltag_rule"]["correct"])
            self.assertEqual(set(report["stop_intent_review"]), {"all", "old", "new"})
            self.assertEqual(report["evaluation_scope"]["new"],
                             dict(frames=9, declared_layout_groups=1, recorded_episodes=9))
            self.assertEqual(report["stop_intent_review"]["new"]["models"]["donkey_cnn"],
                             dict(stop_samples=1, pre_guard_errors=0, guard_rescues=0, post_guard_errors=0))
            self.assertEqual(report["status"], "no_improvement")


if __name__ == "__main__":
    unittest.main()
