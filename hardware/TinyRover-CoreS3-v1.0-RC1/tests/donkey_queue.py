import contextlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
from donkey_queue import VisualQueue
from donkey_shadow import load_bundle, verify_bundle
from policy import canon, digest
from test_donkey_replay import fixture
from trainer_lifecycle import TrainerDeadline


def mark_fixture_passing(queue, receipt, report):
    passing_report = canon(dict(report, status="improved"))
    report_hash = digest(passing_report)
    artifacts = {**receipt["artifacts"], "report.json": report_hash}
    queue.db.execute("""
        UPDATE visual_artifacts SET sha256=?,body=? WHERE job=? AND name='report.json'
    """, (report_hash, passing_report, receipt["job"]))
    queue.db.execute("UPDATE visual_jobs SET receipt=? WHERE id=?",
                     (canon(dict(receipt, decision="improved", artifacts=artifacts)), receipt["job"]))
    return artifacts


def write_fixture_shadow_log(path, bundle):
    version = verify_bundle(bundle)
    link = dict(job=version["job"], run="1" * 32)
    events = [
        dict(status="started", **version, run=link["run"], runtime={"test_fixture": True}),
        dict(status="prediction", **link),
        dict(status="summary", **link, predictions=1, stalls=0, recoveries=0,
             stream_stalled_at_end=False),
    ]
    path.write_bytes(b"\n".join(map(canon, events)))


class VisualQueueTest(unittest.TestCase):
    def test_different_mount_does_not_reuse_prior_candidate(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            data = root / "captures"
            data.mkdir()
            routes = {"old": ["room-2"], "new": ["room-3"]}
            fixture(data)
            with contextlib.closing(VisualQueue(root / "training.sqlite")) as queue:
                old = queue.submit(data, routes)["job"]
                queue.db.execute("UPDATE visual_jobs SET receipt=? WHERE id=?",
                                 (canon({"decision": "improved"}), old))
                for episode in data.iterdir():
                    (episode / "context.json").write_bytes(canon(dict(
                        purpose="demo", profile="new-mount", task="hallway")))
                with self.assertRaisesRegex(ValueError, "different or unknown capture scope"):
                    queue.submit(data, routes, previous_job=old)
                current = queue.submit(data, routes, follow_latest=True)["job"]
                self.assertNotEqual(current, old)
                body = queue.db.execute("SELECT manifest FROM visual_jobs WHERE id=?", (current,)).fetchone()[0]
                self.assertIsNone(json.loads(body)["reference"])

    def test_deadline_restart_and_only_one_atomic_candidate(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            data = root / "captures"
            data.mkdir()
            database = root / "training.sqlite"
            routes = {"old": ["room-2"], "new": ["room-3"]}
            fixture(data)
            with contextlib.closing(VisualQueue(database)) as queue:
                route_files = list(data.glob("room-3-*/run.json"))
                original = {path: path.read_bytes() for path in route_files}
                for path, raw in original.items():
                    path.write_text(json.dumps(dict(json.loads(raw), group="room-2")))
                waiting = queue.submit(data, routes)
                self.assertEqual(waiting["status"], "need_holdout_routes")
                self.assertEqual(waiting["missing_routes"], ["room-3"])
                self.assertEqual(queue.db.execute("SELECT count(*) FROM visual_jobs").fetchone(), (0,))
                for path, raw in original.items():
                    path.write_bytes(raw)
                job = queue.submit(data, routes)["job"]
                self.assertEqual(queue.submit(data, routes)["job"], job)
                with self.assertRaises(TrainerDeadline):
                    queue.work(data, seconds=0.05)
                self.assertEqual(queue.status(job)["status"], "pending")
            stopped = subprocess.run([
                sys.executable, "-c",
                "from pathlib import Path; import os, sys; "
                "sys.path.insert(0, sys.argv[1]); from donkey_queue import VisualQueue; "
                "VisualQueue(Path(sys.argv[2])).work(Path(sys.argv[3]), before_commit=lambda: os._exit(76))",
                str(Path(__file__).resolve().parents[1] / "host"), str(database), str(data),
            ], timeout=60)
            self.assertEqual(stopped.returncode, 76)
            with contextlib.closing(VisualQueue(database)) as queue:
                self.assertEqual(queue.status(job)["status"], "pending")
                self.assertEqual(queue.db.execute("SELECT count(*) FROM visual_artifacts").fetchone(), (0,))
            with contextlib.closing(VisualQueue(database)) as queue:
                receipt = queue.work(data)
                self.assertEqual(receipt["job"], job)
                self.assertFalse(receipt["published"])
                self.assertEqual(queue.submit(data, routes), receipt)
                self.assertIsNone(queue.work(data))
                queue.export(job, root / "bundle")
                report = json.loads((root / "bundle" / "report.json").read_text())
                self.assertEqual(report["manifest_sha256"], job)
                self.assertEqual(set(report["by_route"]["old"]["donkey_cnn"]["by_scene"]), {"room-2"})
                self.assertEqual(set(report["by_route"]["new"]["donkey_cnn"]["by_scene"]), {"room-3"})
                fixture(data, groups=[4])
                second_job = queue.submit(data, routes, previous_job=job)["job"]
                self.assertNotEqual(second_job, job)
                second = queue.work(data)
                self.assertFalse(second["published"])
                queue.export(second_job, root / "second-bundle")
                second_report = json.loads((root / "second-bundle" / "report.json").read_text())
                self.assertEqual(second_report["train"], 27)
                self.assertEqual(report["training"], "from_scratch")
                self.assertEqual(second_report["training"], "lora_folded")
                self.assertEqual(second_report["reference"]["job"], job)
                self.assertIn("prior_donkey", second_report["by_route"]["old"])
                self.assertIn("prior_donkey", second_report["by_route"]["new"])
                self.assertEqual(queue.status(job), receipt)
                from tensorflow import keras
                prior_model = keras.models.load_model(root / "bundle/donkey.keras", compile=False)
                child_model = keras.models.load_model(root / "second-bundle/donkey.keras", compile=False)
                np.testing.assert_array_equal(child_model.get_layer("conv2d_1").kernel,
                                              prior_model.get_layer("conv2d_1").kernel)
                np.testing.assert_array_equal(child_model.get_layer("action").bias,
                                              prior_model.get_layer("action").bias)
                self.assertFalse(child_model.get_layer("action").lora_enabled)
                self.assertFalse(np.array_equal(child_model.get_layer("action").kernel,
                                                prior_model.get_layer("action").kernel))

                # Seed a passing decision to exercise auto-reference selection independently
                # of the candidate quality produced by the tiny synthetic fixture.
                staged = root / "shadow-ready"
                queue.db.execute("UPDATE visual_jobs SET receipt=? WHERE id=?",
                                 (canon(dict(receipt, decision="tie_only")), job))
                with self.assertRaisesRegex(ValueError, "no passing old/new"):
                    queue.stage_shadow(job, staged)
                self.assertFalse((staged / job).exists())
                artifacts = mark_fixture_passing(queue, receipt, report)
                with contextlib.closing(VisualQueue(database)) as reopened:
                    self.assertIn(job, reopened.shadow_jobs())
                    result = reopened.stage_shadow(job, staged)
                    self.assertEqual(result, dict(status="shadow_ready", job=job, bundle=str(staged / job)))
                    provenance, model = load_bundle(staged / job)
                    self.assertEqual((provenance["job"], model.output_shape[-1]), (job, 9))
                    self.assertEqual(provenance["model_sha256"], artifacts["donkey.keras"])
                    self.assertEqual(provenance["offline_report_sha256"], artifacts["report.json"])
                    manifest = json.loads((staged / job / "manifest.json").read_bytes())
                    self.assertEqual(provenance["data_sha256"], digest(canon(manifest["records"])))
                    self.assertIsNone(reopened.stage_shadow(job, staged))
                    self.assertIsNone(reopened.review_state()["job"])
                    log = root / "shadow.jsonl"
                    write_fixture_shadow_log(log, staged / job)
                    first_review = reopened.approve_shadow(staged / job, log)
                    self.assertEqual(first_review["job"], job)
                    self.assertEqual(first_review["evidence"]["log_sha256"], digest(log.read_bytes()))
                    self.assertEqual(reopened.approve_shadow(staged / job, log), first_review)
                self.assertEqual(queue.submit(data, routes, follow_latest=True)["job"], second_job)
                fixture(data, groups=[5])
                automatic = queue.submit(data, routes, follow_latest=True)["job"]
                def reference(which):
                    (body,) = queue.db.execute("SELECT manifest FROM visual_jobs WHERE id=?",
                                               (which,)).fetchone()
                    return json.loads(body)["reference"]["job"]
                self.assertEqual(reference(automatic), job)
                mark_fixture_passing(queue, second, second_report)
                queue.stage_shadow(second_job, staged)
                with self.assertRaisesRegex(ValueError, "does not match"):
                    queue.approve_shadow(staged / second_job, log)
                self.assertEqual(queue.review_state()["job"], job)
                write_fixture_shadow_log(log, staged / second_job)
                self.assertEqual(queue.approve_shadow(staged / second_job, log)["job"], second_job)
                self.assertEqual(queue.rollback_shadow()["job"], job)
                self.assertIsNone(queue.rollback_shadow()["job"])
                self.assertEqual(queue.submit(data, routes, follow_latest=True)["job"], automatic)
                with contextlib.closing(VisualQueue(database)) as reopened:
                    self.assertEqual(reopened.submit(data, routes, follow_latest=True)["job"], automatic)
                fixture(data, groups=[6])
                self.assertEqual(reference(queue.submit(data, routes, follow_latest=True)["job"]),
                                 second_job)


if __name__ == "__main__":
    unittest.main()
