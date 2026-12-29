"""Entirely synthetic direction exams. No service or private data."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import test_way as T
import way_model as W


def world(seed, n, strength):
    d = T.world(seed, n=n, groups=8, view=strength)
    d["lane"] = d["eyes"] = np.random.default_rng(seed + 11).uniform(.3, 2.5, (n, 3))
    d["g"] += seed * 8
    return d


def rows(d, origin):
    return [dict(g=int(g), place=f"place-{g}", session=f"session-{g}", capture=f"cap-{g}", ms=900,
                 photo=str(origin + i), front=600, status=0, wall=origin + i * 150, good=int(d["y"][i]), fits=True,
                 way=W.E.ORDER[d["way"][i]], rule=False, why="near" if not d["y"][i] else "drove", outcome="drove")
            for i, g in enumerate(d["g"])]


class Way(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.out = Path(folder.name)
        self.file = self.out / "way-model.json"
        (self.out / "depth.onnx").write_bytes(b"mock depth file")
        self.sha = hashlib.sha256(b"mock depth file").hexdigest()
        self.old, self.new, self.exam = world(1, 480, 0), world(2, 960, 4), world(3, 600, 4)
        self.train = {k: np.concatenate([self.old[k], self.new[k]]) for k in self.old}
        self.batches = [rows(d, (i + 1) * 1000000) for i, d in enumerate((self.old, self.new, self.exam))]

    def revise(self):
        with patch.object(W, "collect", return_value=(self.batches, "fixture")), \
                patch.object(W, "features", side_effect=[self.train, self.exam]):
            return W.revise(self.out, self.out, ["before", "more", "unseen"])

    def test_real_fit_frozen_export_and_rollback(self):
        original = W.train
        with patch.object(W, "train", wraps=original) as fit:
            result = self.revise()
            self.assertEqual([len(c.args[0]["y"]) for c in fit.call_args_list], [1440, 480])
        self.assertEqual(result["status"], "exported", result)
        self.assertGreater(result["exam"]["learned"], result["exam"]["old"])
        saved = W.read(self.file, self.sha)
        model = W.unpack(saved["current"])
        for k, v in original(self.train).items():
            np.testing.assert_allclose(model[k], v)
        sample = {k: self.exam[k][0] for k in ("inner", "lane", "turn", "eyes", "rough")}
        mm = round(self.exam["front"][0] * 1000)
        out = W.predict(self.out, self.sha, sample, mm, 0)
        self.assertEqual(tuple(out), W.E.ORDER)
        for k, w in enumerate(W.E.ORDER):
            way = np.array([k])
            single = {key: value[:1].copy() for key, value in self.exam.items()}
            single["front"][0] = mm / 1000
            self.assertAlmostEqual(out[w], W.score(model, single, way, way)[0])
        with self.assertRaises(ValueError):
            W.predict(self.out, "another depth", sample, mm, 0)
        with self.assertRaises(ValueError):
            W.predict(self.out, self.sha, dict(sample, rough=np.nan), mm, 0)
        before = self.file.read_bytes()
        with self.assertRaises(ValueError):
            self.revise()
        self.assertEqual(self.file.read_bytes(), before)
        with patch.object(W.os, "replace", side_effect=OSError):
            with self.assertRaises(OSError):
                W.revise(self.out, self.out)
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(W.revise(self.out, self.out)["status"], "disabled")
        self.assertIsNone(W.predict(self.out, self.sha, sample, mm, 0))
        with self.assertRaises(ValueError):
            W.revise(self.out, self.out)
        self.assertEqual(W.read(self.file, self.sha)["held"], saved["held"])

    def test_second_version_and_rollback_preserve_the_exam_history(self):
        # Distinct prior numbers for the storage test. The real comparison is exercised separately.
        with patch.object(W.E, "exam", return_value={"word": "passed"}), patch.object(W, "holdout", return_value={"passed": True}):
            self.revise()
            original = W.read(self.file, self.sha)
            self.old = self.train
            self.new, self.exam = world(4, 800, 3), world(5, 600, 4)
            self.train = {k: np.concatenate([self.old[k], self.new[k]]) for k in self.old}
            self.batches = [self.batches[0] + self.batches[1], rows(self.new, 4000000), rows(self.exam, 5000000)]
            with patch.dict(self.batches[0][0], {"front": 901}):
                with self.assertRaisesRegex(ValueError, "changed_history"):
                    self.revise()
            self.revise()
        updated = W.read(self.file, self.sha)
        self.assertNotEqual(updated["current"], original["current"])
        self.assertEqual(updated["previous"], original["current"])
        self.assertEqual(W.revise(self.out, self.out)["status"], "restored")
        restored = W.read(self.file, self.sha)
        self.assertEqual(restored["current"], original["current"])
        self.assertEqual(restored["held"], updated["held"])
        self.assertGreater(len(restored["held"]), len(original["held"]))

    def test_equal_incumbent_and_wrong_side_do_not_pass(self):
        model = W.train(self.train)
        prior = W.train(self.old)
        checked = W.holdout(self.train, self.exam, model, prior, model)
        self.assertFalse(checked["passed"])
        self.assertEqual(checked["current"], checked["learned"])
        opposite = dict(self.exam, way=2 - self.exam["way"])
        self.assertFalse(W.holdout(self.train, opposite, model, prior, None)["passed"])

    def test_bad_provenance_stops_before_training(self):
        for field in ("photo", "session", "capture", "place", "wall"):
            with patch.dict(self.batches[2][0], {field: self.batches[0][0][field]}):
                with self.assertRaisesRegex(ValueError, "overlap|adjacent"):
                    self.revise()
        self.batches[2] = self.batches[2][:50]
        with self.assertRaisesRegex(ValueError, "short"):
            self.revise()
        self.assertFalse(self.file.exists())

    def test_no_export_on_failed_exam(self):
        self.exam["y"] = 1 - self.exam["y"]
        self.batches[2] = rows(self.exam, 3000000)
        result = self.revise()
        self.assertEqual(result["status"], "not_better")
        data = W.read(self.file, self.sha)
        self.assertIsNone(data["current"])
        self.assertTrue(data["held"])
        self.file.write_bytes(self.file.read_bytes().replace(b'way-logistic-1', b'way-logistic-2'))
        damaged = self.file.read_bytes()
        with self.assertRaisesRegex(ValueError, "incompatible"):
            self.revise()
        self.assertEqual(self.file.read_bytes(), damaged)

    def capture(self, start=1000, t0=20000):
        folder = T.record(self.out, T.drive("FL", True, start=start), t0=t0)
        meta = dict(schema=1, device=dict(device="Rover-test", epoch="0123456789ABCDEF", session=1), split="train", group="test-floor")
        (folder / "DONE").touch()
        for overrides in [dict(split="bench"), dict(synthetic=True), dict(group="manual-bench")]:
            (folder / "run.json").write_text(json.dumps(dict(meta, **overrides)))
            with self.assertRaisesRegex(ValueError, "unconfirmed"):
                W.read_run(folder, "train")
        (folder / "run.json").write_text(json.dumps(meta))
        log = folder / "events.jsonl"
        events = [json.loads(s) for s in log.read_text().splitlines()[:-1]]
        for e in events:
            blob = (folder / f"{e['seq']}.jpg").read_bytes()
            e.update(session=1, fresh="fresh", sha256=hashlib.sha256(blob).hexdigest())
        log.write_text("".join(json.dumps(e) + "\n" for e in events))
        return folder

    def test_laser_after_decision_even_with_earlier_photo(self):
        folder = self.capture(start=1070)
        row, = W.C.usable(W.read_run(folder, "train")[0])
        # Choice at 20070. A JPEG from 20060 arrived after the choice.
        self.assertEqual((row["decision_ms"], row["seq"], row["laser_seq"]), (20070, 20, 20))
        self.assertEqual(row["laser_ms"], 20000)
        path = folder / "events.jsonl"
        events = [json.loads(line) for line in path.read_text().splitlines()]
        events[20]["front"][1] = 20071
        path.write_text("".join(json.dumps(e) + "\n" for e in events))
        row, = W.C.usable(W.read_run(folder, "train")[0])
        self.assertEqual((row["seq"], row["laser_seq"], row["laser_ms"]), (20, 19, 19900))
        row["laser_seq"] = 20
        with self.assertRaisesRegex(ValueError, "unconfirmed"):
            W.align([row], folder, "A", events[0], dict(enumerate(events)))

    def test_laser_wrap_and_freshness(self):
        folder = self.capture(t0=2**32 - 990, start=2000)  # choice at 10 after wrap
        path = folder / "events.jsonl"
        events = [json.loads(line) for line in path.read_text().splitlines()]
        for age, valid in [(219, True), (220, False), (-1, False), (0, False), (100, True)]:
            with self.subTest(age=age):
                for e in events[:30]:
                    e["front"][1] = (10 - age) & 0xffffffff
                path.write_text("".join(json.dumps(e) + "\n" for e in events))
                used = W.C.usable(W.read_run(folder, "train")[0])
                self.assertEqual(len(used), int(valid))
                if valid:
                    self.assertEqual(used[0]["laser_ms"], (10 - age) & 0xffffffff)

    def test_calibration_sidecar_excluded(self):
        folder = self.capture()
        sidecar = folder / "context.json"
        sidecar.write_text(json.dumps(dict(profile="RC1", task="body", purpose="calibration")))
        with self.assertRaisesRegex(ValueError, "unconfirmed"):
            W.read_run(folder, "train")
        sidecar.write_text("{}")
        with self.assertRaises(ValueError):
            W.read_run(folder, "train")

    def test_real_capture_reader_with_fake_photos(self):
        folder = self.capture()
        found, _ = W.read_run(folder, "train")
        used = W.C.usable(found)
        self.assertEqual(len(used), 1)
        used[0]["g"] = 0
        d = W.features(used, T.Whole.Eyes().look)
        self.assertEqual(d["inner"].shape, (1, 3, 384))
        (folder / f"{used[0]['seq']}.jpg").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            W.features(used, T.Whole.Eyes().look)
