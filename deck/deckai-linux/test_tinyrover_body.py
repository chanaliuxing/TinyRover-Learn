"""TinyRover body records: contract checks, joins, acceptance statistics, export. Synthetic data only."""
import csv
import json
import os
from pathlib import Path
import tempfile
import unittest

import tinyrover_body as B


def by_type(records, kind):
    return [r for r in records if r["type"] == kind]


class BodyRecords(unittest.TestCase):
    def test_synthetic_fixture_follows_the_contract_and_passes(self):
        records = B.synthetic_records(seed=3)
        for record in records:
            B.check(record)
        result = B.acceptance(records)
        self.assertEqual(result["real"], {})
        cal = result["synthetic"]["synthetic-cal-1"]
        self.assertEqual(cal["problems"], [])
        self.assertEqual(cal["overall"], "pass")
        self.assertEqual({a: (i["hits"], i["n"]) for a, i in cal["items"].items()},
                         {a: (10, 10) for a in ("F", "B", "L", "R")})
        self.assertEqual(cal["trials"], len(B.ACTIONS) * len(B.BUCKETS) * (B.TRUST_ATTEMPTS + 1))
        self.assertTrue(cal["model"]["trusted_buckets"])

    def test_eight_of_ten_passes_seven_fails_and_fewer_is_pending(self):
        def errors(misses):
            return lambda action, i: (50.0 if action in ("F", "B") else 9.0) if i < misses else 1.0
        for misses, status in ((2, "pass"), (3, "fail")):
            cal = B.acceptance(B.synthetic_records(validation_error=errors(misses)))["synthetic"]["synthetic-cal-1"]
            self.assertEqual(cal["items"]["F"]["status"], status)
            self.assertEqual(cal["items"]["F"]["hits"], 10 - misses)
            self.assertEqual(cal["overall"], status)
        records = [r for r in B.synthetic_records() if not (r["type"] == "body_validation" and r["action"] == "L"
                                                            and r["trial"] % 2)]
        cal = B.acceptance(records)["synthetic"]["synthetic-cal-1"]
        self.assertEqual(cal["items"]["L"]["status"], "pending")
        self.assertEqual(cal["overall"], "pending")
        cal = B.acceptance(records, steerable=False)["synthetic"]["synthetic-cal-1"]
        self.assertEqual(cal["items"]["L"], {"status": "not_steerable"})
        self.assertEqual(cal["overall"], "pass")

    def test_tolerances_are_the_owner_targets(self):
        self.assertEqual(B.TARGETS, {"F": (300.0, 40.0), "B": (-200.0, 40.0), "L": (45.0, 8.0), "R": (-45.0, 8.0)})
        self.assertTrue(B.within("F", 340.0) and not B.within("F", 340.5))
        self.assertTrue(B.within("L", 37.0) and not B.within("L", -45.0))  # wrong direction never passes
        self.assertTrue(B.within("B", -160.0) and not B.within("B", 200.0))

    def test_contract_violations_are_rejected(self):
        trial = by_type(B.synthetic_records(), "body_trial")[0]
        for change, reason in ((dict(result="moved", measured=None), "trial_measured"),
                               (dict(result="rejected", measured=None, reject_reason=None), "trial_reject_reason"),
                               (dict(result="no_start", measured=None, reject_reason="x"), "trial_reject_reason"),
                               (dict(unit="deg"), "trial_values"),
                               (dict(action="AUTO"), "trial_values"),
                               (dict(source="vision"), "bad_source"),
                               (dict(calibration_id="../x"), "bad_calibration_id"),
                               (dict(extra=1), "trial_fields")):
            with self.assertRaises(B.Invalid) as caught:
                B.check(dict(trial, **change))
            self.assertEqual(caught.exception.args[0], reason, change)
        validation = by_type(B.synthetic_records(), "body_validation")[0]
        for change, reason in ((dict(error=validation["error"] + 1), "validation_error_differs"),
                               (dict(**{"pass": not validation["pass"]}), "validation_pass_differs"),
                               (dict(measured_by="tape"), "validation_measured_by"),
                               (dict(action="FL"), "validation_values")):
            with self.assertRaises(B.Invalid) as caught:
                B.check(dict(validation, **change))
            self.assertEqual(caught.exception.args[0], reason, change)
        model = by_type(B.synthetic_records(), "body_model")[0]
        with self.assertRaises(B.Invalid):
            B.check(dict(model, rows=model["rows"] + model["rows"][:1]))  # one bucket twice
        with self.assertRaises(B.Invalid):
            B.check(dict(model, rows=[dict(model["rows"][0], bucket_ms=60)]))

    def test_joins_report_reused_trials_and_model_counts(self):
        records = B.synthetic_records()
        validation = by_type(records, "body_validation")[0]
        reused = dict(validation, trial=1)  # trial 1 is a calibration sample
        cal = B.acceptance(records + [reused])["synthetic"]["synthetic-cal-1"]
        self.assertIn("validation_reuses_calibration_trial:1:1", cal["problems"])
        self.assertEqual(cal["overall"], "invalid")
        model = by_type(records, "body_model")[0]
        rows = [dict(model["rows"][0], attempts=model["rows"][0]["attempts"] + 1)] + model["rows"][1:]
        bad = [r for r in records if r["type"] != "body_model"] + [dict(model, rows=rows)]
        problems = B.acceptance(bad)["synthetic"]["synthetic-cal-1"]["problems"]
        self.assertEqual(problems, [f"model_counts_differ:{rows[0]['action']}:{rows[0]['bucket_ms']}"])

    def test_synthetic_and_real_are_reported_separately(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "owner-measurements.jsonl"
            for i in range(10):
                B.record_measurement(path, calibration_id="synthetic-cal-1", session=2, trial=100 + i, action="F",
                                     measured=330.0 if i < 8 else 360.0, measured_by="tape")
            if os.name == "posix":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            real, bad = B.read_jsonl(path)
            self.assertEqual(bad, [])
            self.assertEqual({r["source"] for r in real}, {"real"})
            result = B.acceptance(B.synthetic_records() + real)
            self.assertEqual(result["real"]["synthetic-cal-1"]["items"]["F"]["hits"], 8)
            self.assertEqual(result["real"]["synthetic-cal-1"]["items"]["B"]["status"], "pending")
            self.assertEqual(result["synthetic"]["synthetic-cal-1"]["overall"], "pass")
            rows = B.display(B.synthetic_records() + real)
            self.assertEqual({(r["source"], r["label"]) for r in rows},
                             {("synthetic", "SYNTHETIC (software only)"), ("real", "REAL (owner measured)")})
            with self.assertRaises(B.Invalid):
                B.record_measurement(path, calibration_id="c", session=1, trial=1, action="FL", measured=1,
                                     measured_by="tape")

    def test_export_writes_csv_jsonl_and_acceptance(self):
        records = B.synthetic_records(seed=1)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "export"
            report = B.export(records, out)
            self.assertEqual(sorted(p.name for p in out.iterdir()),
                             ["acceptance.json", "body_model.csv", "body_records.jsonl", "body_trial.csv",
                              "body_validation.csv"])
            with open(out / "body_trial.csv", newline="", encoding="utf-8") as f:
                trials = list(csv.DictReader(f))
            self.assertEqual(len(trials), len(by_type(records, "body_trial")))
            self.assertEqual(tuple(trials[0]), B.TRIAL_COLUMNS)
            with open(out / "body_model.csv", newline="", encoding="utf-8") as f:
                self.assertEqual(len(list(csv.DictReader(f))), len(B.ACTIONS) * len(B.BUCKETS))
            back, bad = B.read_jsonl(out / "body_records.jsonl")
            self.assertEqual((len(back), bad), (len(records), []))
            saved = json.loads((out / "acceptance.json").read_text())
            self.assertEqual(saved["acceptance"], json.loads(json.dumps(report["acceptance"])))
            self.assertEqual(saved["targets"]["F"], {"target": 300.0, "tolerance": 40.0, "unit": "mm", "need": "8/10"})

    def test_bad_lines_are_counted_not_fatal(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "r.jsonl"
            good = B.synthetic_records()[0]
            path.write_text(json.dumps(good) + "\n{nope\n" + json.dumps(dict(good, type="x")) + "\n\n")
            records, bad = B.read_jsonl(path)
            self.assertEqual((len(records), bad), (1, [(2, "bad_json"), (3, "unknown_type")]))

    def test_module_has_no_control_surface(self):
        text = Path(B.__file__).read_text(encoding="utf-8")
        for word in ("socket", "websocket", "aiohttp", "urllib", "subprocess", "/input", "8765", "hmac"):
            self.assertNotIn(word, text)


if __name__ == "__main__":
    unittest.main()
