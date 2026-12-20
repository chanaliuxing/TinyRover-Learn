import contextlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
from donkey_queue import VisualQueue
from donkey_shadow import load_bundle
from policy import canon, digest
from test_donkey_replay import fixture
from trainer_lifecycle import TrainerDeadline


class VisualQueueTest(unittest.TestCase):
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
                self.assertEqual(second_report["reference"]["job"], job)
                self.assertIn("prior_donkey", second_report["by_route"]["old"])
                self.assertIn("prior_donkey", second_report["by_route"]["new"])
                self.assertEqual(queue.status(job), receipt)

                # Seed a passing decision to exercise auto-reference selection independently
                # of the candidate quality produced by the tiny synthetic fixture.
                staged = root / "shadow-ready"
                queue.db.execute("UPDATE visual_jobs SET receipt=? WHERE id=?",
                                 (canon(dict(receipt, decision="tie_only")), job))
                with self.assertRaisesRegex(ValueError, "no passing old/new"):
                    queue.stage_shadow(job, staged)
                self.assertFalse((staged / job).exists())
                passing_report = canon(dict(report, status="improved"))
                report_hash = digest(passing_report)
                artifacts = {**receipt["artifacts"], "report.json": report_hash}
                queue.db.execute("""
                    UPDATE visual_artifacts SET sha256=?,body=?
                    WHERE job=? AND name='report.json'
                """, (report_hash, passing_report, job))
                queue.db.execute("UPDATE visual_jobs SET receipt=? WHERE id=?",
                                 (canon(dict(receipt, decision="improved", artifacts=artifacts)), job))
                with contextlib.closing(VisualQueue(database)) as reopened:
                    self.assertIn(job, reopened.shadow_jobs())
                    result = reopened.stage_shadow(job, staged)
                    self.assertEqual(result, dict(status="shadow_ready", job=job, bundle=str(staged / job)))
                    provenance, model = load_bundle(staged / job)
                    self.assertEqual((provenance["job"], model.output_shape[-1]), (job, 9))
                    self.assertEqual(provenance["model_sha256"], artifacts["donkey.keras"])
                    self.assertEqual(provenance["offline_report_sha256"], report_hash)
                    manifest = json.loads((staged / job / "manifest.json").read_bytes())
                    self.assertEqual(provenance["data_sha256"], digest(canon(manifest["records"])))
                    self.assertIsNone(reopened.stage_shadow(job, staged))
                self.assertEqual(queue.submit(data, routes, follow_latest=True)["job"], second_job)
                fixture(data, groups=[5])
                automatic = queue.submit(data, routes, follow_latest=True)["job"]
                def reference(which):
                    (body,) = queue.db.execute("SELECT manifest FROM visual_jobs WHERE id=?",
                                               (which,)).fetchone()
                    return json.loads(body)["reference"]["job"]
                self.assertEqual(reference(automatic), job)
                queue.db.execute("UPDATE visual_jobs SET receipt=? WHERE id=?",
                                 (canon(dict(second, decision="improved")), second_job))
                self.assertEqual(queue.submit(data, routes, follow_latest=True)["job"], automatic)
                with contextlib.closing(VisualQueue(database)) as reopened:
                    self.assertEqual(reopened.submit(data, routes, follow_latest=True)["job"], automatic)
                fixture(data, groups=[6])
                self.assertEqual(reference(queue.submit(data, routes, follow_latest=True)["job"]),
                                 second_job)


if __name__ == "__main__":
    unittest.main()
