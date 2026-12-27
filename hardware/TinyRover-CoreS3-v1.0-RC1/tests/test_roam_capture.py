"""Only synthetic records in temporary folders. No port or vehicle access."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from roam_capture import RoamCapture, review_contact
from roam_labels import derive

EPOCH = "0123456789ABCDEF"
HELLO = dict(v=1, epoch=EPOCH, session=9, device="Rover-FEED", video_channel=1,
             roam_v=2, roam=1, trial=0, roam_profile=123)
CONTEXT = dict(action="AUTO", profile=123, battery="A", surface="test", origin="north")
META = dict(epoch=EPOCH, session=9, run_id=1, budget_ms=10000, field=True, site="A",
            path="test")
IMAGE = b"stand-in bytes, after station image validation"
MASK = (1 << 32)-1


def series(origin=10000, why=3, flags=3, action=1, length=2000, terminal="complete"):
    def stamp(t):
        return (origin+t) & MASK

    rows = []
    stop = 1000+length
    turn = 600 if action else 0
    for t in range(-3000, stop+2001, 100):
        legs = []
        if t >= 700:
            legs.append([1, 1, 0, stamp(700), stamp(1000) if t >= 1000 else 0,
                         300 if t >= 1000 else 0, 4 if t >= 1000 else 0,
                         0, stamp(700), 0, min(t-700, 300), 3, 1])
        if t >= 1000:
            legs.append([2, 1, action, stamp(1000), stamp(stop) if t >= stop else 0,
                         0, why if t >= stop else 0, 1, stamp(1000), turn,
                         min(t-1000, length), flags, 1])
        run = dict(v=2, run=1, at=origin, why=terminal if t >= stop else "",
                   legs=legs, phase=1 if 700 <= t < stop else 0)
        mm = int(max(0, min(t-700, length+300))*.5)
        key = ("F", "FL", "FR")[action] if 1000 <= t < 1000+turn else "F"
        row = dict(type="frame", session=9, epoch=EPOCH, ms=stamp(t), seq=(t+3000)//100+1,
                   capture_us=(origin+t)*1000, fresh="fresh", gap=0, jpeg_mode="RGB",
                   jpeg_ok=True, sha256=sha256(IMAGE).hexdigest(), imu_ok=1, hit=0, tilt=0,
                   front=[2600-mm, stamp(t)], rear=[600+mm, stamp(t)], vbus=0,
                   front_status=0, rear_status=11, active=key if 700 <= t < stop else "STOP",
                   mode="ROAM" if 0 <= t < stop else "WEB_BENCH")
        if t >= 0:
            row["roam"] = run
        rows.append(row)
    return rows


class Outcomes(unittest.TestCase):
    def test_training_range_is_bounded_and_never_looks_ahead(self):
        rows = series()
        photo = rows[39]
        for front, rear, result in ((2000, 1200, "measured"), (2001, 1201, "far"),
                                    (4001, 2001, "unknown"), (-1, -1, "unknown")):
            photo["front"][0], photo["rear"][0] = front, rear
            scene = derive(META, rows)[1]["forward"][0]["scene"]
            for key, value in (("front", front), ("rear", rear)):
                self.assertEqual(scene[key]["state"], result)
                self.assertEqual(scene[key]["mm"], value if result == "measured" else None)
        photo["front"] = [900, photo["ms"]+1]
        photo["rear"] = [600, photo["ms"]-220]
        scene = derive(META, rows)[1]["forward"][0]["scene"]
        self.assertEqual((scene["front"]["state"], scene["rear"]["state"]), ("unknown", "unknown"))

    def test_only_chosen_head_and_strictly_earlier_exposure(self):
        for steer in range(3):
            summary, groups = derive(META, series(action=steer))
            self.assertEqual(summary["usable"], 1)
            self.assertEqual(summary["powered_ms"], 2300)
            self.assertEqual(summary["longest_ms"], 2200)
            self.assertEqual(summary["motion_ms"], 2200)
            self.assertEqual(groups["body"][0]["reason"], "startup")
            sample, = groups["forward"]
            self.assertEqual(summary["heads"][sample["action"]]["positive"], 1)
            self.assertEqual(sum(summary["planned_power_ms"].values()), 2300)
            self.assertEqual(summary["planned_power_ms"]["F"], 1700 if steer else 2300)
            self.assertEqual(sample["target"], [1 if i == steer else None for i in range(3)])
            self.assertEqual(sample["exposure_us"], 900000)
            self.assertEqual(sample["seq"], 40)

    def test_near_and_exact_boundary(self):
        for length in (600, 2000):
            _, groups = derive(META, series(why=1, flags=7, action=2, length=length))
            self.assertEqual(groups["forward"][0]["target"], [None, None, 0])
            self.assertTrue(groups["incidents"][0]["video_covered"])

    def test_contact_must_be_confirmed_and_first_cause(self):
        rows = series(why=8, flags=19, length=800, terminal="impact")
        s, g = derive(META, rows)
        self.assertEqual(s["usable"], 0)
        self.assertEqual(g["review"][0]["reason"], "review_contact")
        _, g = derive(META, rows, confirmed=[2])
        self.assertEqual(g["forward"][0]["target"], [None, 0, None])
        s, _ = derive(META, series(why=8, flags=19, length=800, terminal="stop"),
                      confirmed=[2])
        self.assertEqual(s["usable"], 0)

    def test_rollover_reordering_and_repeated_logs(self):
        rows = series(origin=MASK-1500)
        s, g = derive(META, list(reversed(rows))+rows)
        self.assertEqual(s["usable"], 1)
        self.assertEqual(g["forward"][0]["exposure_us"], 900000)
        self.assertEqual(s["powered_ms"], 2300)

    def test_exact_wrap_terminal(self):
        for origin in (MASK-999, MASK-2999):
            s, _ = derive(META, series(origin=origin))
            self.assertEqual(s["usable"], 1, s)

    def test_invalid_tof_and_wire_version(self):
        rows = series()
        rows[44]["rear_status"] = 0
        self.assertEqual(derive(META, rows)[0]["usable"], 0)
        rows[44]["roam"]["v"] = 1
        self.assertIn("wire_version", derive(META, rows)[0]["issues"])

    def test_conflicting_and_missing_leg(self):
        rows = series()
        rows[-1]["roam"]["legs"][1][2] = 2
        s, _ = derive(META, rows)
        self.assertIn("leg_conflict", s["issues"])
        self.assertEqual(s["usable"], 0)
        rows = series()
        for r in rows:
            if "roam" in r:
                r["roam"]["legs"] = r["roam"]["legs"][1:]
        self.assertIn("leg_gap", derive(META, rows)[0]["issues"])

    def test_incomplete_and_disconnected_runs_do_not_publish(self):
        self.assertIn("missing_stop", derive(META, series()[:60])[0]["issues"])
        rows = series()
        rows[-1].update(epoch="different")
        s, _ = derive(META, rows)
        self.assertIn("identity", s["issues"])
        self.assertEqual(s["usable"], 0)

    def test_frame_age_and_gaps(self):
        rows = series()
        for r in rows:
            if r["capture_us"] < 11000000:
                r["fresh"] = "gap"
        self.assertEqual(derive(META, rows)[0]["usable"], 0)
        rows = series()
        for r in rows[38:40]:
            r["fresh"] = "expired"
        self.assertEqual(derive(META, rows)[1]["review"][0]["reason"], "frame_too_old")
        rows = series()
        del rows[42:48]
        self.assertEqual(derive(META, rows)[1]["review"][0]["reason"], "telemetry_gap")

    def test_progress_and_protocol_both_required(self):
        for flags in (0, 1, 2):
            self.assertEqual(derive(META, series(flags=flags))[0]["usable"], 0)
        rows = series()
        rows[41]["active"] = "FR"
        self.assertEqual(derive(META, rows)[1]["review"][0]["reason"], "action_mismatch")

    def test_reverse_separated(self):
        rows = series()
        for r in rows:
            for d in r.get("roam", {}).get("legs", []):
                d[1] = 2
                if d[7]:
                    d[7] = 2
        s, g = derive(META, rows)
        self.assertEqual(s["attempted"], 0)
        self.assertEqual([d["action"] for d in g["body"]], ["B", "BL"])

    def test_coasting_after_turn_needs_evidence(self):
        rows = series()
        for r in rows[48:]:
            d = r["roam"]["legs"][1]
            d[10] -= min(300, max(0, d[10]-800))
        for r in rows[48:51]:
            r["active"] = "STOP"
        self.assertEqual(derive(META, rows)[1]["review"][0]["reason"], "coast_unverified")
        for r in rows[48:]:
            r["roam"]["legs"][1][11] |= 8
        self.assertEqual(derive(META, rows)[0]["usable"], 1)
        rows[41]["active"] = "STOP"
        self.assertEqual(derive(META, rows)[0]["usable"], 0)

    def test_output_not_motion(self):
        rows = series()
        for r in rows:
            r["front"][0], r["rear"][0] = 800, 800
        s, _ = derive(META, rows)
        self.assertEqual(s["powered_ms"], 2300)
        self.assertEqual(s["motion_ms"], 0)
        self.assertEqual(s["usable"], 0)

    def test_incident_short_clip_marked(self):
        rows = series(why=2, terminal="stuck")
        s, g = derive(META, rows[:-10])
        self.assertEqual(s["usable"], 0)
        self.assertFalse(g["incidents"][0]["video_covered"])


class Capture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = SimpleNamespace(d=self.root / "captures" / "session", split="bench")
        self.source.d.mkdir(parents=True)
        self.c = RoamCapture()
        self.addCleanup(self.finish)

    def finish(self):
        self.c.close()
        self.assertTrue(self.c.wait(3))
        return self.root / self.c.summary["path"]

    def replay(self, rows, field=True):
        for i, r in enumerate(rows):
            if i == 30:
                self.c.start(self.source, HELLO, 1, 10000, "A", field, CONTEXT)
            image = self.source.d / f"{r['seq']}.jpg"
            if not image.exists():
                image.write_bytes(IMAGE)
            self.c.ingest(r)
        self.c.end("ended")
        return self.finish()

    def test_capture_hardlinks_deduplicates_and_commits_done(self):
        rows = series(why=1, flags=7)
        path = self.replay(rows+[deepcopy(rows[-1])])
        self.assertTrue((path / "DONE").is_file(), self.c.summary)
        self.assertTrue((path / "40.jpg").samefile(self.source.d / "40.jpg"))
        self.assertEqual(json.loads((path / "forward.jsonl").read_text())["target"],
                         [None, 0, None])
        clip = json.loads((path / "incidents.jsonl").read_text())
        self.assertTrue(clip["telemetry_covered"])
        self.assertTrue(clip["video_covered"])
        self.assertEqual(len(clip["frames"]), 51)
        self.assertEqual(path.parent.name, "field")

    def test_diagnostic_never_teaches(self):
        path = self.replay(series(), field=False)
        self.assertEqual(path.parent.name, "diagnostic")
        self.assertEqual((path / "forward.jsonl").read_bytes(), b"")
        self.assertEqual(self.c.summary["usable"], 0)

    def test_contact_review_only_from_verified_copy(self):
        rows = series(why=8, flags=19, length=800, terminal="impact")
        for r in rows[30:]:
            r["roam"].update(seed=9, last=min(11800, r["ms"]))
        path = self.replay(rows)
        self.assertEqual(self.c.summary["seed"], 9)
        out = self.root / "review"
        with self.assertRaises(ValueError):
            review_contact(path, 1, "wrong decision", out)
        with self.assertRaises(ValueError):
            review_contact(path, 2, "in source", path / "bad")
        review_contact(path, 2, "synthetic test", out)
        self.assertEqual((path / "forward.jsonl").read_bytes(), b"")
        self.assertEqual(json.loads((out / "forward.jsonl").read_text())["target"], [None, 0, None])
        with self.assertRaises(FileExistsError):
            review_contact(path, 2, "no overwrite", out)
        (path / "40.jpg").write_bytes(b"test alteration")
        with self.assertRaises(ValueError):
            review_contact(path, 2, "bad image", self.root / "other")
        (path / "telemetry.jsonl").write_text("{}\n")
        with self.assertRaises(ValueError):
            review_contact(path, 2, "bad telemetry", self.root / "other")

    def test_field_guard(self):
        for patch_data in ({"device": "SIM"}, {"roam_v": 1}, {"trial": 1}, {"synthetic": 1}):
            with self.assertRaises(ValueError):
                self.c.start(self.source, dict(HELLO, **patch_data), 1, 10000, "A", True)
        with self.assertRaises(ValueError):
            self.c.start(self.source, HELLO, 1, 10000, "", True)

    def test_diagnostic_action_and_unknown_profile_rejected(self):
        for context in (dict(CONTEXT, action="FL"), dict(CONTEXT, profile=0), {}):
            with self.assertRaises(ValueError):
                self.c.start(self.source, HELLO, 1, 10000, "A", True, context)

    def test_old_stop_must_not_close_new_run(self):
        old = dict(series(1000)[-1], type="pad")
        self.c.ingest(old)
        self.c.start(self.source, HELLO, 1, 10000, "A", True, CONTEXT)
        self.c.ingest(old)
        for r in series()[30:]:
            image = self.source.d / f"{r['seq']}.jpg"
            if not image.exists():
                image.write_bytes(IMAGE)
            self.c.ingest(r)
        self.c.end("ended")  # normal end, not a simulated connection loss
        self.finish()
        self.assertEqual(self.c.summary["usable"], 1)

    def test_disconnect_never_promotes_preceding_data(self):
        self.c.start(self.source, HELLO, 1, 10000, "A", True, CONTEXT)
        for r in series()[30:]:
            (self.source.d / f"{r['seq']}.jpg").write_bytes(IMAGE)
            self.c.ingest(r)
        self.finish()
        self.assertIn("disconnect",self.c.summary["issues"])
        self.assertEqual(self.c.summary["usable"],0)

    def test_no_stop_or_bad_hash_quarantines(self):
        path = self.replay(series()[:42])
        self.assertFalse((path / "DONE").exists())
        self.assertEqual(self.c.summary["state"], "quarantine")
        rows = series()
        rows[39]["sha256"] = "bad"
        path = self.replay(rows)
        self.assertFalse((path / "DONE").exists())
        self.assertIn("frame_hash", self.c.summary["issues"])

    def test_async_io_error_isolated(self):
        with patch("roam_capture.write_lines", side_effect=OSError("drive full")):
            self.c.start(self.source, HELLO, 1, 10000)
            self.assertTrue(self.c.wait(3))
            self.assertEqual(self.c.summary["state"], "error")

    def test_bounded_queue_and_duplicate_start(self):
        from threading import Event
        go = Event()
        with patch.object(self.c, "_link", side_effect=lambda *a: go.wait(1)):
            self.c.start(self.source, HELLO, 1, 10000)
            with self.assertRaises(ValueError):
                self.c.start(self.source, HELLO, 2, 10000)
            item = series()[40]
            for _ in range(1100):
                self.c.ingest(item)
            go.set()
            self.finish()
            self.assertIn("recorder_overflow", self.c.summary["issues"])


if __name__ == "__main__":
    unittest.main()
