"""tinyrover_drive_capture: labels from the CoreS3's clock and the applied action, and the human-drive store."""
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

import tinyrover_drive_build
import tinyrover_drive_capture as D
import tinyrover_service as T

MASK = 0xFFFFFFFF


class Round:
    """Events the way station.py --manual-hold logs them, on a CoreS3 clock that may wrap."""

    def __init__(self, t0_ms=1_000_000):
        self.rows, self.serial, self.seq, self.number, self.t0 = [], 0, 0, 0, t0_ms

    def ms(self, t):
        return (self.t0 + t) & MASK

    def us(self, t):
        return (self.t0 + t) * 1000          # capture_us is 64 bit: it does not wrap, its ms do

    def hold(self, gesture, action, at, result="accepted", arm=5, source="human"):
        self.serial += 1
        self.rows.append({"type": "drive_hold", "serial": self.serial, "gesture": gesture, "arm": arm,
                          "action": action, "source": source})
        if result == "accepted":
            self.number += 1
        self.rows.append({"type": "ack", "serial": self.serial, "seq": gesture, "id": self.number,
                          "rx_us": self.us(at), "result": result})

    def frame(self, capture, active, start, end, why="hold", mode="WEB_BENCH", arm=5, number=None, **extra):
        self.seq += 1
        row = {"type": "frame", "seq": self.seq, "capture_us": self.us(capture), "ms": self.ms(capture + 20),
               "active": active, "id": self.number if number is None else number, "start": self.ms(start),
               "end": self.ms(end), "why": why, "mode": mode, "arm": arm, "fresh": "fresh", "gap": 0, "imu_ok": 1,
               "hit": 0, "tilt": 0, "sha256": f"{self.seq:064x}", "action_seq": 0}
        row.update(extra)
        self.rows.append(row)
        return self.seq

    def end(self, gesture, why="released", action="F", arm=5):
        self.rows.append({"type": "drive_end", "gesture": gesture, "arm": arm, "action": action, "why": why})


def one_hold(t0=1_000_000, end_why="released", deck_why="released"):
    """A frame taken before the press and delivered during the hold, frames in the hold, the end, STOP frames."""
    r = Round(t0)
    before = r.frame(-30, "STOP", 0, 0, why="ready", number=0)
    r.hold(1, "F", 0)
    late = r.frame(-10, "F", 0, 0, number=1)        # captured 10 ms before the press, sent during the hold
    inside = [r.frame(t, "F", 0, 0) for t in (100, 400, 700)]
    straddle = r.frame(990, "STOP", 0, 1000, why=end_why)   # taken before the end, sent after it
    r.end(1, deck_why)
    after = [r.frame(t, "STOP", 0, 1000, why=end_why) for t in (1100, 1450, 1800)]
    beyond = r.frame(2200, "STOP", 0, 1000, why=end_why)
    return r, {"before": before, "late": late, "inside": inside, "straddle": straddle, "after": after,
               "beyond": beyond}


class LabelTest(unittest.TestCase):
    def check(self, t0):
        r, f = one_hold(t0)
        labels, why = D.label(r.rows)
        self.assertEqual({s: labels[s] for s in f["inside"]}, {s: "F" for s in f["inside"]})
        self.assertEqual([labels.get(s) for s in f["after"]], ["STOP", "STOP", "STOP"])
        for name in ("before", "late", "beyond"):
            self.assertNotIn(f[name], labels, name)
        self.assertNotEqual(labels.get(f["straddle"]), "STOP")     # taken while moving: never a STOP picture
        self.assertEqual(why.get("before_start"), 1)        # the late picture
        return labels

    def test_pictures_are_labelled_by_their_capture_time(self):
        self.check(1_000_000)

    def test_the_ms_clock_wraps_inside_the_hold(self):
        self.assertEqual(self.check(MASK - 500), self.check(1_000_000))

    def test_late_picture_regression(self):
        """Codex 12-24 #6: a picture captured before the press but delivered during the hold is not the hold's, and
        one captured before the stop but delivered after it is not STOP."""
        r, f = one_hold()
        labels, _why = D.label(r.rows)
        late = next(e for e in r.rows if e.get("seq") == f["late"])
        self.assertEqual(late["active"], "F")              # what the row says when sent...
        self.assertNotIn(f["late"], labels)                 # ...does not label it
        straddle = next(e for e in r.rows if e.get("seq") == f["straddle"])
        self.assertEqual(straddle["active"], "STOP")
        self.assertNotIn(f["straddle"], labels)             # (thinned here, next to the 700 ms one)
        r.rows = [e for e in r.rows if e.get("seq") != f["inside"][-1]]
        labels, _why = D.label(r.rows)
        self.assertEqual(labels[f["straddle"]], "F")         # the car was still applying F when it was taken

    def test_only_confirmed_human_holds(self):
        for result in ("busy", "locked", "stale", "invalid", "holding"):
            r = Round()
            r.hold(1, "F", 0, result=result)
            r.frame(100, "STOP", 0, 0, why="ready")
            r.end(1)
            self.assertEqual(D.label(r.rows)[0], {}, result)
        r, _f = one_hold()
        for row in r.rows:
            if row.get("type") == "drive_hold":
                row["source"] = "model"
        labels, why = D.label(r.rows)
        self.assertEqual(labels, {})
        self.assertEqual(why.get("not_human"), 1)

    def test_blocked_and_odd_endings_are_excluded(self):
        cases = {"refused": lambda r: r.rows.append({"type": "drive_refused", "gesture": 1, "why": "front_close"}),
                 "s3_end_link_timeout": "link_timeout", "s3_end_disconnect": "disconnect",
                 "deck_end_stalled": ("deck", "stalled"), "deck_end_late": ("deck", "late"),
                 "deck_end_frame_stale": ("deck", "frame_stale"), "deck_end_front_close": ("deck", "front_close")}
        for word, change in cases.items():
            with self.subTest(word=word):
                if callable(change):
                    r, _f = one_hold()
                    change(r)
                elif isinstance(change, tuple):
                    r, _f = one_hold(deck_why=change[1])
                else:
                    r, _f = one_hold(end_why=change)
                labels, why = D.label(r.rows)
                self.assertEqual(labels, {})
                self.assertEqual(why.get(word), 1, why)

    def test_good_endings(self):
        for s3 in ("released", "hold_timeout", "stop", "ready"):     # "ready": the next heartbeat's word
            for deck in ("released", "changed", "cancel", "blur", "exit", "talk", "button", "opposite"):
                r, f = one_hold(end_why=s3, deck_why=deck)
                self.assertEqual(len(D.label(r.rows)[0]), 6, (s3, deck))

    def test_unusable_pictures(self):
        for change in ({"fresh": "expired"}, {"gap": 2}, {"imu_ok": 0}, {"hit": 1}, {"tilt": 1}):
            r = Round()
            r.hold(1, "L", 0)
            seq = r.frame(100, "L", 0, 0, **change)
            r.frame(400, "L", 0, 0)
            r.end(1, action="L")
            r.frame(1100, "STOP", 0, 1000, why="released")
            labels, _why = D.label(r.rows)
            self.assertNotIn(seq, labels, change)
            self.assertIn("L", labels.values())

    def test_a_later_hold_does_not_lend_its_pictures(self):
        r, f = one_hold()
        r.hold(2, "R", 3000, arm=7)
        r.frame(2900, "STOP", 0, 1000, why="released", number=1)
        moving = r.frame(3100, "R", 3000, 1000, arm=7)
        r.end(2, action="R", arm=7)
        r.frame(3600, "STOP", 3000, 3500, why="released", arm=8)
        labels, _why = D.label(r.rows)
        self.assertEqual(labels[moving], "R")
        self.assertEqual(sum(a == "F" for a in labels.values()), 3)

    def test_action_seq_is_never_used(self):
        r, _f = one_hold()
        for row in r.rows:
            if row.get("type") == "frame":
                row["action_seq"] = 999
        self.assertEqual(len(D.label(r.rows)[0]), 6)

    def test_clock_mismatch(self):
        r, _f = one_hold()
        next(e for e in r.rows if e.get("type") == "ack")["rx_us"] += 500_000
        self.assertEqual(D.label(r.rows)[0], {})

    def test_after_wraps(self):
        self.assertEqual(D.after(5, MASK - 4), 10)
        self.assertEqual(D.after(MASK - 4, 5), -10)
        self.assertEqual(D.after(7, 7), 0)


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="trdrive-"))
        self.addCleanup(shutil.rmtree, self.root, True)

    def capture(self, name="1798000000000000000-0123456789ABCDEF-77", rows=None, sealed="DISCONNECTED"):
        folder = self.root / "captures" / name
        folder.mkdir(parents=True)
        (folder / "run.json").write_bytes(T.canon({"schema": 1, "device": {"device": "Rover-X", "epoch": "0123456789ABCDEF",
                                                                          "session": 77}, "split": "bench",
                                                   "group": "bench", "created": 1798000000000000000}))
        r, _f = one_hold()
        for row in rows or r.rows:
            if row.get("type") == "frame":
                (folder / f"{row['seq']}.jpg").write_bytes(b"\xff\xd8 picture %d \xff\xd9" % row["seq"])
        (folder / "events.jsonl").write_bytes(b"".join(T.canon(e) + b"\n" for e in rows or r.rows))
        if sealed:
            (folder / sealed).touch()
        return name

    def test_make_and_rounds(self):
        name = self.capture()
        record = D.make(self.root, name)
        self.assertEqual(record["labels"], 6)
        self.assertEqual(record["actions"], {"F": 3, "STOP": 3})
        folder = self.root / "state" / "drive" / name
        run = json.loads((folder / "run.json").read_text())
        self.assertEqual((run["split"], run["group"], run["label_class"]), ("train", "drive", "human_drive"))
        self.assertTrue((folder / "DONE").is_file())
        self.assertEqual(sorted(p.name for p in folder.glob("*.jpg")),
                         sorted(f"{s}.jpg" for s in json.loads((folder / "labels.json").read_text())))
        rows = [json.loads(x) for x in (folder / "events.jsonl").read_text().splitlines()]
        self.assertEqual({r["type"] for r in rows}, {"frame"})      # no cmd, ack or label rows to be read as labels
        found = D.rounds(self.root)
        self.assertEqual(set(found), {name})
        (folder / "labels.json").write_text(json.dumps({"1": "F"}))  # edited elsewhere: no longer counts
        self.assertEqual(D.rounds(self.root), {})

    def test_collect_only_sealed_drive_rounds(self):
        self.capture("1798000000000000000-0123456789ABCDEF-1")
        self.capture("1798000000000000001-0123456789ABCDEF-2", sealed=None)          # still open
        self.capture("1798000000000000002-0123456789ABCDEF-3",
                     rows=[{"type": "frame", "seq": 1, "capture_us": 1, "sha256": "0" * 64}])   # a plain bench round
        made = D.collect(self.root, emit=lambda text: None)
        self.assertEqual(set(made), {"1798000000000000000-0123456789ABCDEF-1"})
        self.assertEqual(D.collect(self.root, emit=lambda text: None), {})          # done once

    def test_cap(self):
        self.capture()
        lines = []
        with mock.patch.object(D, "CAP", 0):
            self.assertEqual(D.collect(self.root, emit=lines.append), {})
        self.assertTrue(lines and lines[0].startswith("DECKAI_TINYROVER_DRIVE full="))

    def test_pipeline_survey_only_in_the_manual_build(self):
        import tinyrover_pipeline as Pl
        name = self.capture()
        D.make(self.root, name)
        plans, _refused, _dropped = Pl.survey(self.root, None)
        self.assertEqual(plans, {}, "the default build ignores the drive store")
        with mock.patch.object(tinyrover_drive_build, "MANUAL_DRIVE", True):
            plans, refused, dropped = Pl.survey(self.root, None)
        self.assertEqual(set(plans), {"drive-" + name})
        plan = plans["drive-" + name]
        self.assertEqual((plan["split"], plan["group"], len(plan["labels"])), ("train", "drive", 6))
        self.assertNotIn(name, refused)        # the bench round itself is never training data
        self.assertEqual(dropped, 0)

    def test_pipeline_intake_builds_the_view(self):
        import tinyrover_pipeline as Pl
        name = self.capture()
        with mock.patch.object(tinyrover_drive_build, "MANUAL_DRIVE", True), \
                mock.patch.object(Pl.L, "load", return_value=None):
            self.assertIsNone(Pl.intake(self.root, emit=lambda text: None))
        view = Pl.view(self.root) / ("drive-" + name)
        self.assertTrue((view / "DONE").is_file())
        self.assertEqual(json.loads((view / "run.json").read_text())["label_class"], "human_drive")
        self.assertEqual(len(json.loads((view / "labels.json").read_text())), 6)


class BuildTest(unittest.TestCase):
    """The opt-in is a separate build: only it reads tinyrover/manual-drive.patch, and so has its own snapshot."""

    def test_pins_and_snapshot(self):
        here = Path(__file__).resolve().parent
        read = lambda name: (here / name).read_bytes()
        _lock, _source, plain = T.load_pins(read)
        self.assertEqual(plain, read(T.PATCH_MEMBER).replace(b"\r\n", b"\n"))
        self.assertNotIn(b"--manual-hold", plain)
        with mock.patch.object(tinyrover_drive_build, "MANUAL_DRIVE", True):
            _lock, _source, manual = T.load_pins(read)
        self.assertTrue(manual.startswith(plain) and b"--manual-hold" in manual[len(plain):])
        self.assertNotEqual(T.snapshot_id(plain), T.snapshot_id(manual))

    def test_overlay_builder_sets_the_flag_only_with_manual_drive(self):
        import build_tinyrover_overlay as B
        for name in ("tinyrover_drive_build.py", "tinyrover_drive_panel.py", "tinyrover_drive_capture.py"):
            self.assertIn(name, B.MODULES["stage-b"])
        source = (Path(__file__).resolve().parent / B.DRIVE_BUILD).read_bytes()
        self.assertEqual(source.replace(b"\r\n", b"\n").count(b"\nMANUAL_DRIVE = False\n"), 1)
        self.assertIn(b"\nMODEL_DRIVE = False", source.replace(b"\r\n", b"\n"))
        self.assertEqual(B.MANUAL_PATCH, T.MANUAL_PATCH_MEMBER)


if __name__ == "__main__":
    unittest.main()
