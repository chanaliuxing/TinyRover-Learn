import json
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
from donkey_replay import ACTIONS, build_model, compare, dataset, freeze, rule_predictions, score, verdict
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
    def test_manual_recording_does_not_admit_raw_bench_or_calibration(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fixture(root, groups=(0,))
            d = root / "room-0-F"
            manifest = json.loads((d / "run.json").read_bytes())
            events = d / "events.jsonl"
            with events.open("ab") as file:
                file.write(b"\n" + canon(dict(type="state", mode="WEB_BENCH", active="F")))
            self.assertFalse(list(examples(d)))
            manifest.update(label_class="human_drive", route_role="old")
            (d / "run.json").write_bytes(canon(manifest))
            self.assertFalse(list(examples(d)))
            manifest.update(route_role="train")
            (d / "run.json").write_bytes(canon(manifest))
            self.assertEqual([row["y"] for row in examples(d)], ["F"])
            with events.open("ab") as file:
                file.write(b"\n" + canon(dict(type="state", mode="BODY_CAL", active="F")))
            self.assertFalse(list(examples(d)))


    def test_context_filters_non_driving_runs_and_freezes_training_provenance(self):
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp)
            fixture(data, groups=(0, 2))
            ctx = dict(purpose="demo", profile="mount-a", task="hallway", firmware="rc1")
            for episode in data.iterdir():
                (episode / "context.json").write_bytes(canon(ctx))
            one = data / "room-0-F"
            sidecar = one / "context.json"
            train, holdout = dataset(data)
            frozen = freeze(train, holdout)
            self.assertEqual(len(train), 9)
            self.assertEqual(frozen["records"][0]["capture_context"]["profile"], "mount-a")
            sidecar.write_bytes(canon(dict(ctx, firmware="rc2")))
            updated = freeze(*dataset(data))
            self.assertNotEqual(updated, frozen)
            self.assertEqual(updated["capture_scope"], frozen["capture_scope"])
            sidecar.write_bytes(canon(dict(ctx, profile="mount-b")))
            with self.assertRaisesRegex(ValueError, "mixed capture"):
                dataset(data)
            sidecar.unlink()
            with self.assertRaisesRegex(ValueError, "mixed capture"):
                dataset(data)
            sidecar.write_bytes(canon(dict(ctx, purpose="calibration")))
            self.assertEqual(len(dataset(data)[0]), 8)
            sidecar.write_bytes(canon(ctx))
            path = one / "events.jsonl"
            with path.open("ab") as events:
                events.write(b"\n" + canon(dict(type="state", mode="WEB_BENCH", active="F")))
            self.assertEqual(len(dataset(data)[0]), 8)

    def test_recall_and_confusion_report_zero_coverage_and_veto(self):
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp)
            fixture(data, groups=(2,))
            _, holdout = dataset(data)
            row = next(r for r in holdout if r["y"] == "STOP")
            blocked = dict(row, telemetry=dict(row["telemetry"], front=[-1, 0]))
            report = score([row, blocked], ["F", "F"])
            self.assertEqual(report["confusion_matrix"]["STOP"]["F"], 1)
            self.assertEqual(report["confusion_matrix"]["STOP"]["STOP"], 1)
            self.assertEqual(report["vetoes"], 1)
            self.assertEqual(report["missed_stop"], 1)
            self.assertEqual(report["recall"], {"STOP": 0.5})
            self.assertEqual(report["balanced_accuracy"], 0.5)
            self.assertEqual(report["action_totals"]["F"], 0)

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
            self.assertTrue((out / "donkey.keras").is_file())
            self.assertEqual(build_model().output_shape[-1], 9)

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
            self.assertEqual(report["status"], "no_improvement")


if __name__ == "__main__":
    unittest.main()
