"""Read-only inventory using only temporary synthetic sidecars and JPEGs."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from PIL import Image

from roam_capture import encode
from roam_labels import derive
from roam_report import report
from test_roam_capture import series, META, CONTEXT, HELLO


class Inventory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.field = Path(tmp.name) / "field"
        self.field.mkdir()

    def write(self, i, *, rows=None, color=None, field=True, budget=10000):
        folder = self.field / str(i)
        folder.mkdir()
        meta = dict(META, schema="outcome_v1", site="area"+str(i), session=i,
                    roam_v=2, device=HELLO["device"], context=CONTEXT, field=field,
                    budget_ms=budget)
        buf = BytesIO()
        Image.new("RGB", (320, 240), (color if color is not None else 25*i, 40, 190)).save(buf, "JPEG")
        jpg = buf.getvalue()
        rows = rows if rows is not None else series()
        for r in rows:
            r.update(sha256=sha256(jpg).hexdigest(), session=i)
            (folder / f"{r['seq']}.jpg").write_bytes(jpg)
        telemetry = b"".join(map(encode, rows))
        receipt, _ = derive(meta, rows)
        receipt.update(telemetry_sha256=sha256(telemetry).hexdigest(),
                       meta_sha256=sha256(encode(meta)).hexdigest(), host_end="ended")
        (folder / "run.json").write_bytes(encode(meta))
        (folder / "summary.json").write_bytes(encode(receipt))
        (folder / "telemetry.jsonl").write_bytes(telemetry)
        (folder / "DONE").touch()
        return folder

    def test_empty_and_mixed(self):
        self.assertIsNone(report(self.field)["M2"]["discard_ratio"])
        self.write(1)
        self.write(2, rows=series(why=1, flags=7, length=600, action=2))
        self.write(3, rows=series(why=8, flags=19, terminal="impact", length=600, action=0))
        before = {p: p.stat().st_mtime_ns for p in self.field.rglob("*")}
        result = report(self.field)
        self.assertEqual(result["heads"]["FL"]["positive"], 1)
        self.assertEqual(result["heads"]["FR"]["negative"], 1)
        self.assertEqual(result["heads"]["F"]["unknown"], 1)
        self.assertEqual(result["suspected_impact_runs"], 1)
        self.assertEqual(result["M2"]["attempted"], 3)
        self.assertEqual(result["M2"]["discard_ratio"], 1/3)
        self.assertEqual(result["M2"]["gap_sites"], 1)
        self.assertEqual(result["M2"]["gap_samples"], 148)
        self.assertEqual(result["actions"]["BR"], 0)
        self.assertEqual(result["M1"]["candidates"], 0)
        self.assertEqual(result["M1"]["rounds"][0]["gap"]["power_ms"], 57700)
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in self.field.rglob("*")})

    def test_duplicates(self):
        a = self.write(1)
        shutil.copytree(a, self.field / "copy")
        self.write(2, color=25)
        result = report(self.field)
        self.assertEqual(result["verified_runs"], 2)
        self.assertEqual(result["duplicate_runs"], 1)
        self.assertEqual(result["duplicate_images"], 1)
        self.assertEqual(result["M2"]["usable"], 1)
        self.assertEqual(result["M2"]["discard_ratio"], .5)

    def test_quarantine_and_hash_recheck(self):
        (self.write(1) / "DONE").unlink()
        (self.write(2) / "40.jpg").write_bytes(b"bad")
        (self.write(3) / "telemetry.jsonl").write_bytes(b"bad")
        (self.write(4) / "run.json").write_bytes(b"bad")
        self.write(5, field=False)
        self.write(6, rows=series()[:45])
        a = self.write(7)
        receipt = json.loads((a / "summary.json").read_bytes())
        receipt.update(usable=100)
        (a / "summary.json").write_bytes(encode(receipt))
        result = report(self.field)
        self.assertEqual(len(result["quarantined"]), 7)
        self.assertEqual(result["verified_runs"], 0)
        self.assertEqual(result["M2"]["attempted"], 0)

    def test_strict_ten_percent_limit(self):
        for i in range(1, 11):
            self.write(i, rows=series(flags=2 if i == 10 else 3))
        metrics = report(self.field)["M2"]
        self.assertEqual(metrics["discard_ratio"], .1)
        self.assertFalse(metrics["below_ten_percent"])
        self.assertEqual(metrics["clean_needed_for_ratio"], 1)

    def test_full_round_is_only_a_candidate(self):
        # Artificial rolling six-leg history. At 120 s the final choice is
        # interrupted by the budget. Ranges repeat for testing only.
        rows = series(length=119000, action=0)
        for r in rows:
            t = r["ms"] - 10000
            if t < 1000:
                continue
            offset = (t % 2000)//2
            r["front"][0], r["rear"][0] = 2600-offset, 600+offset
            end = min(59, (t-1000)//2000)
            legs = r["roam"]["legs"][:1] if end < 5 else []
            for n in range(max(0, end-5), end+1):
                start = 11000 + 2000*n
                stop = min(start+2000, 130000)
                final = r["ms"] >= stop
                legs.append([n+2, 1, 0, start, stop if final else 0, 0,
                             (3 if n < 59 else 8) if final else 0,
                             1, start, 0, min(stop, r["ms"])-start, 3, 1])
            r["roam"]["legs"] = legs
            r["roam"]["last"] = min(r["ms"], 130000)
        self.write(1, rows=rows, budget=120000)
        result = report(self.field)
        self.assertEqual(result["M1"]["candidates"], 1, result["M1"])
        self.assertTrue(result["review_only"])

    def test_manual_labels_cannot_inflate_results(self):
        a = self.write(1)
        (a / "forward.jsonl").write_text("untrusted labels")
        self.assertEqual(report(self.field)["M2"]["usable"], 1)

    def test_no_power_not_in_denominator(self):
        rows = series(why=2, terminal="no_start")
        for r in rows:
            for d in r.get("roam", {}).get("legs", []):
                if d[7] == 1:
                    d[8] = d[10] = 0
        self.write(1, rows=rows)
        result = report(self.field)
        self.assertEqual(result["no_start_runs"], 1)
        self.assertEqual(result["no_output_decisions"], 1)
        self.assertEqual(result["M2"]["attempted"], 0)


if __name__ == "__main__":
    unittest.main()
