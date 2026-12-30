"""Offline Deck candidate index. The camera, clock, actions and receipts are all fixtures."""
import hashlib
import json
from PIL import Image, ImageFilter
import subprocess
import sys
from unittest import mock

import test_way as T
import experience as E
import way_exam


def teach(d, kind):
    log = d / "events.jsonl"
    frame = json.loads(log.read_text().splitlines()[25])
    prior = dict(frame, seq=21, mode="ROAM", ms=501)
    ctx = dict(floor=True, place="A", scene="narrow")
    info = dict(ctx, teach=kind, teaching_id="test", prior_run=prior["roam"]["at"] if kind == "takeover" else 0,
                prior_seq=21, stop_serial=8, stop_command=7)
    photo = dict(frame, seq=22, mode="WEB_BENCH", ms=950, active="STOP", capture_us=920000,
                 rear=[680, 900], front=[800, 915], arm=11, id=12)
    photo.pop("roam")
    events = [prior, dict(type="ack", serial=7, result="stop", session=1),
              dict(type="pad_status", serial=8, active="STOP"),
              dict(type="floor_context", **ctx), dict(type="teaching_start", **info), photo,
              dict(type="drive_hold", source="human", session=1, arm=11, gesture=3, action="B", serial=9, **info),
              dict(type="ack", result="accepted", session=1, serial=9, id=13, seq=3, rx_us=1000000),
              dict(photo, seq=23, active="B", id=13, start=1000, ms=1100),
              dict(type="drive_end", gesture=3, why="released"),
              dict(photo, seq=24, id=13, end=1300, ms=1350, why="released"),
              dict(type="teaching_end", why="finished", **info)]
    log.write_text("\n".join(map(json.dumps, events)))
    return events


class Capture(T.Case):
    def setUp(self):
        super().setUp()
        self.folder = T.floor(T.record(self.caps, T.drive("FL", True)), 0)
        self.log = self.folder / "events.jsonl"

    def scan(self):
        return E.collect(self.caps, self.out)

    def write(self, events):
        self.log.write_text("\n".join(map(json.dumps, events)))

    def test_consumer_uses_pre_launch_and_clock_wrap(self):
        self.assertEqual(self.scan(), dict(direction=1, forward=1, reverse=1, demo=0, takeover=0, unknown=1))
        with mock.patch.object(E, "read", side_effect=AssertionError("repeated work")):
            self.assertEqual(self.scan()["reverse"], 1)
        _, rows, broken = E.index([self.caps], self.out)
        self.assertEqual(broken, 0)
        row, = E.C.usable(rows)
        self.assertEqual((row["seq"], row["laser_seq"], row["age_ms"]), (19, 19, 140))
        self.assertEqual(row["decision_ms"], row["run"])
        self.assertEqual(row["place"], "A")
        self.assertEqual(row["scene"], "room")
        self.assertEqual(way_exam.lesson("unused", [self.caps], self.out)["answers"], 1)

    def test_duplicate_prefers_measured_motion_in_visit_order(self):
        for kind in ("forward", "reverse"):
            base = next(r for r in E.read(self.folder) if r["kind"] == kind)
            base.pop("range_change_mm", None)
            measured = dict(base, session=2, range_change_mm=120)
            with mock.patch.object(E, "cached", return_value=[base, dict(base, range_change_mm=120)]):
                rows, _, _ = E.index([self.caps], self.out)
                self.assertEqual(len(rows), 1)
                self.assertNotIn("range_change_mm", rows[0])
            other = dict(base, session=3, photo="other")
            for first, last, expected in ((base, measured, [3, 2]), (measured, base, [2, 3])):
                with mock.patch.object(E, "cached", return_value=[first, other, last]):
                    self.assertEqual(self.scan()[kind], 2)
                report = json.loads((self.out / "index.json").read_text())
                self.assertEqual([r["session"] for r in report["samples"]], expected)
                self.assertEqual(report["lesson"][kind]["samples"], 1)
                self.assertEqual(report["duplicates"][kind], 1)

    def test_idle_counts_match_full_across_history_and_interrupted_replay(self):
        folders = [self.folder.with_name(str(1900000000000000000+i)+self.folder.name[19:]) for i in range(32)]
        for d in folders:
            d.mkdir()
            for name in ("run.json", "DONE"):
                (d / name).touch()

        def sample(d, out, trips):
            i = folders.index(d)
            trips[d.name, i] = [i, 0, 0, 0, 0, 0]
            base = dict(capture=d.name, run=i, epoch="x", device="D", session=i, leg=1, end=100*i)
            return [dict(base, kind="direction", good=int(i % 4 == 0), fits=True,
                         wall=(31-i)*2, ms=20, photo=str(i), way="F"),
                    dict(base, kind="forward", outcome="knock", range_change_mm=1, photo=str(i))]

        with mock.patch.object(E.C, "recordings", return_value=folders), mock.patch.object(E, "cached", sample):
            trips = {}
            E.index([], self.out, trips=trips)
            E.collect(self.caps, self.out, trips_only=True)
            path = self.out / "trips.json"
            self.assertEqual(json.loads(path.read_text())["recent"], list(trips.values())[-20:])
            before = path.read_bytes()
            with mock.patch.object(E, "cached", side_effect=MemoryError), self.assertRaises(MemoryError):
                E.collect(self.caps, self.out, trips_only=True)
            self.assertEqual(path.read_bytes(), before)

    def test_trip_credits_after_filtering_and_replay(self):
        # The first trip has a direction answer but lacks two-ended range evidence.
        E.collect(self.caps, self.out, trips_only=True)
        recent = lambda: json.loads((self.out / "trips.json").read_text())["recent"]
        self.assertEqual([r[1:] for r in recent()], [[1, 0, 0, 0, 0]])
        self.assertFalse((self.out / "index.json").exists())
        # A second trip with identical decisions but verified movement recovers both distances.
        for number in (1, 2):
            folder = T.floor(T.record(self.caps, T.drive("FL", True), number), number)
            events = list(map(json.loads, self.log.read_text().splitlines()))
            for r in events[1:]:
                seq = r["seq"]
                r["session"] = number + 1
                (folder / f"{seq}.jpg").write_bytes((self.folder / f"{seq}.jpg").read_bytes())
                ms = (seq - 20)*100
                mm = min(1000, max(0, ms))//4 - min(600, max(0, ms-3500))//4
                r["front"][0], r["rear"][0] = 1300-mm, 600+mm
            (folder / "events.jsonl").write_text("\n".join(map(json.dumps, events)))
        for _ in range(2):
            self.scan()
            report = json.loads((self.out / "index.json").read_text())
            E.collect(self.caps, self.out, trips_only=True)
            self.assertEqual(recent(), report["trips"])
            self.assertEqual([r[1:] for r in recent()], [[1,0,0,0,0], [0,1,1,1,1], [0,0,0,0,0]])
            self.assertEqual([sum(r[i] for r in recent()) for i in (1,2,3)],
                             [report["counts"]["direction"], report["lesson"]["forward"]["samples"],
                              report["lesson"]["reverse"]["samples"]])

    def test_idle_tidy_multiple_runs_in_one_capture(self):
        events = list(map(json.loads, self.log.read_text().splitlines()))
        # Second run has no completed leg and should still be visible as zero.
        last = events[-1]
        events.append(dict(last, mode="ROAM", seq=999, roam=dict(at=999, run=2, legs=[])))
        self.write(events)
        (self.folder / "TIDY").touch()
        subprocess.run([sys.executable, "-B", str(E.Path(E.__file__).with_name("tidy.py")),
                        str(self.caps), "--finish", "--trips"], check=True)
        page = json.loads((self.caps.parent / "experience/trips.json").read_text())
        self.assertEqual([r[1:4] for r in page["recent"]], [[1,0,0], [0,0,0]])
        self.assertNotIn(self.folder.name, json.dumps(page))

    def test_wrap_and_no_use_of_future_or_invalid_ranges(self):
        row = json.loads(self.log.read_text().splitlines()[20])
        row.update(ms=0xffffffff, capture_us=0xfffffff0 * 1000, front=[1000, 0xfffffffe])
        result = E.C.aligned(self.folder, [row], 10)
        self.assertEqual((result["age_ms"], result["laser_ms"]), (26, 0xfffffffe))
        for patch in (dict(vbus=1), dict(gap=1), dict(imu_ok=0), dict(front=[1000, 11]),
                      dict(front_status=11), dict(front=[100000, 0xfffffffe]), dict(ms=11),
                      dict(capture_us=11000), dict(fresh="expired")):
            self.assertIsNone(E.C.aligned(self.folder, [dict(row, **patch)], 10))

    def test_closed_but_bad_or_reserved_does_not_train(self):
        valid = self.log.read_text()
        self.log.write_text(valid+"\n{")
        self.assertFalse(any(self.scan().values()))
        self.log.write_text(valid)
        path = self.folder / "run.json"
        meta = json.loads(path.read_text())
        path.write_text(json.dumps(dict(meta, split="eval")))
        self.assertFalse(any(self.scan().values()))
        path.write_text(json.dumps(meta))
        import gzip
        (self.folder / "events.jsonl.gz").write_bytes(gzip.compress(valid.encode()))
        self.log.unlink()
        self.assertEqual(self.scan()["direction"], 1)

    def test_independent_front_and_photo_before_decision(self):
        events = list(map(json.loads, self.log.read_text().splitlines()))
        by = {e.get("seq"): e for e in events}
        by[19]["front"][1] = by[20]["ms"] + 1
        self.write(events)
        row, = E.C.usable(E.index([self.caps], self.out)[1])
        self.assertEqual((row["seq"], row["laser_seq"]), (19, 18))
        by[18]["front"][1] = by[20]["ms"] - 220
        self.write(events)
        self.assertEqual(self.scan()["direction"], 0)
        self.assertEqual(way_exam.lesson("unused", [self.caps], self.out)["answers"], 0)

    def test_wrong_frame_or_unconfirmed_floor_never_passes(self):
        events = list(map(json.loads, self.log.read_text().splitlines()))
        self.assertEqual(self.scan()["direction"], 1)
        photo = self.folder / "19.jpg"
        original = photo.read_bytes()
        photo.write_bytes(b"!" + original[1:])
        row, = E.C.usable(E.index([self.caps], self.out)[1])
        self.assertEqual(row["seq"], 18)
        (self.folder / "18.jpg").write_bytes(b"!" + original[1:])
        self.assertEqual(self.scan()["direction"], 0)
        photo.write_bytes(original)
        (self.folder / "18.jpg").write_bytes(original)
        for first in (dict(events[0], floor=False), dict(events[0], synthetic=True)):
            self.write([first] + events[1:])
            self.assertEqual(self.scan()["direction"], 0)
        self.write(events)
        (self.folder / "EXPERIENCE_CLOSED").unlink()
        self.assertFalse(any(self.scan().values()))

    def test_human_holds_need_end_and_stop_confirmation(self):
        original = self.log.read_bytes()
        for kind in ("demo", "takeover"):
            self.log.write_bytes(original)
            events = teach(self.folder, kind)
            self.assertEqual(self.scan()[kind], 1)
            self.assertEqual(self.scan()["direction"], 0)
            for i, patch in [(1, dict(result="refused")), (2, dict(active="B")),
                             (7, dict(result="holding")), (11, dict(why="disconnect"))]:
                altered = events.copy()
                altered[i] = dict(altered[i], **patch)
                self.write(altered)
                self.assertEqual(self.scan()[kind], 0)
        self.write(events[1:])
        self.assertEqual(self.scan()["takeover"], 0)

    def test_actual_turn_required_during_scored_leg(self):
        original = list(map(json.loads, self.log.read_text().splitlines()))
        for replacement in ("STOP", "B", "F", "FR"):
            self.write([dict(e, active=replacement) if e.get("active") == "FL" else e for e in original])
            self.assertEqual(self.scan()["direction"], 0)
            self.assertEqual(way_exam.lesson("unused", [self.caps], self.out)["answers"], 0)
        turning = [e for e in original if e.get("active") == "FL"]
        self.assertEqual(len(turning), 24)
        turning[0]["active"] = "B"
        self.write(original)
        self.assertEqual(self.scan()["direction"], 0)
        turning[0]["active"] = "STOP"
        self.write(original)
        self.assertEqual(self.scan()["direction"], 1)
        for a in ("STOP", "B"):
            self.write([dict(e, active=a) if e["type"] == "frame" else e for e in original])
            self.assertEqual(self.scan()["direction"], 0)

    def test_corrupt_or_ambiguous_exam_never_enters_index(self):
        self.assertEqual(self.scan()["direction"], 1)
        path = self.folder / "kinds.json"
        for raw in ('{"exam":true,', '{}', '{"version":1,"exam":"false","parts":[]}',
                    '{"version":1,"exam":true,"exam":false,"parts":[]}',
                    '{"version":1,"exam":false,"parts":[{"kind":"exam"}]}'):
            path.write_text(raw)
            self.assertFalse(any(self.scan().values()))
            self.assertEqual(E.index([self.caps], self.out)[2], 1)
            self.assertEqual(way_exam.lesson("unused", [self.caps], self.out)["answers"], 0)
        path.write_text('{"version":1,"exam":true,"parts":[]}')
        self.assertFalse(any(self.scan().values()))
        self.assertEqual(E.index([self.caps], self.out)[2], 0)
        path.write_text('{"version":1,"exam":false,"parts":[]}')
        self.assertEqual(self.scan()["direction"], 1)

    def test_private_cli_and_repeated_input(self):
        r = subprocess.check_output([sys.executable, "-I", "-B", E.__file__, self.caps, "--out", self.out], text=True)
        self.assertEqual(r, "EXPERIENCE " + json.dumps(self.scan()) + "\n")
        self.assertEqual(len(E.C.usable(E.index([self.caps, self.caps], self.out)[1])), 1)

    def test_shared_blur_dark_and_old_or_corrupt_cache(self):
        events = list(map(json.loads, self.log.read_text().splitlines()))
        by = {e.get("seq"): e for e in events}
        self.assertEqual(self.scan()["direction"], 1)
        cache = self.out / "closed" / (self.folder.name + ".json")
        bad = json.loads(cache.read_text())
        bad["samples"] = [{"kind": "demo"}]
        cache.write_text(json.dumps(bad))
        self.assertEqual(self.scan()["demo"], 0)
        # A previous clip list cannot make a bad input eligible.
        (self.folder / "training.json").write_text('{"version":1,"clips":[{}],"left":{}}')
        with Image.open(self.folder / "19.jpg") as original:
            blurred = original.filter(ImageFilter.GaussianBlur(3))
        for seq, image in [(19, blurred), (18, Image.new("RGB", (320, 240)))]:
            picture = self.folder / f"{seq}.jpg"
            image.save(picture)
            by[seq]["sha256"] = hashlib.sha256(picture.read_bytes()).hexdigest()
            self.write(events)
            if seq == 19:
                row, = E.C.usable(E.index([self.caps], self.out)[1])
                self.assertEqual((row["seq"], row["laser_seq"], row["quality"]["rejected"]), (18, 19, {"19": "blurred"}))
        report = E.index([self.caps], self.out)[1][-1]["quality"]
        self.assertEqual(report["rejected"], {"19": "blurred", "18": "dark"})
        self.assertEqual((self.scan()["direction"], self.scan()["forward"]), (0, 0))
        self.assertEqual(way_exam.lesson("unused", [self.caps], self.out)["answers"], 0)

    def test_sparse_frames_keep_laser_and_real_motion_endpoints(self):
        events = list(map(json.loads, self.log.read_text().splitlines()))
        by = {e.get("seq"): e for e in events}
        for seq in (19, 31, 53):
            by[seq].update(held=1, drive_duplicate=1, duplicate_of=seq - 1)
            (self.folder / f"{seq}.jpg").unlink()
        self.write(events)
        row, = E.C.usable(E.index([self.caps], self.out)[1])
        self.assertEqual((row["seq"], row["laser_seq"]), (18, 19))
        self.assertEqual(row["quality"]["omitted_before"], [19])
        self.assertEqual(row["quality"]["omitted"], [31, 53])
        self.assertEqual(row["quality"]["bad"], {})
        moves = E.C.outcomes.sort(self.folder)
        self.assertGreater(moves[1]["picture_change"], E.C.outcomes.CHANGED)
        self.write(events + [dict(type="drive_restore", seqs=[31])])
        row, = E.C.usable(E.index([self.caps], self.out)[1])
        self.assertEqual(row["quality"]["bad"], {"31": "missing"})
        self.assertEqual(row["quality"]["omitted"], [53])

    def test_stationary_success_never_counts_but_stuck_and_knock_do(self):
        for i, why in enumerate(("steered", "stood", "bumped"), 1):
            caps = self.d / f"other{i}"
            legs = T.drive("FL", True if i == 1 else False, why=why)
            if why == "stood":
                legs = legs[:1] + [(T.F, 1, 1000, 2700, 0, "stood")]
            opts = dict(front=lambda ms: 300) if why == "stood" else {}
            T.floor(T.record(caps, legs, i, moving=False, **opts), i)
            counts = E.collect(caps, self.out)
            self.assertEqual((counts["direction"], counts["forward"], counts["reverse"]), (int(i != 1), 0, 0))
            row = E.index([caps], self.out)[1][-1]
            self.assertEqual(row["quality"]["verdict"], "stood")
            self.assertEqual(row["quality"].get("exception"), None if i == 1 else why)

    def test_usb_or_majority_missing_cannot_teach_motion(self):
        events = list(map(json.loads, self.log.read_text().splitlines()))
        self.write([dict(e, vbus=1) if e.get("seq") == 43 else e for e in events])
        self.assertFalse(any(self.scan().values()))
        self.write(events)
        for seq in range(34, 49):
            (self.folder / f"{seq}.jpg").unlink()
        self.assertEqual(self.scan()["direction"], 0)
        self.assertEqual(E.index([self.caps], self.out)[1][-1]["quality"]["verdict"], "bad")

    def test_teaching_still_needs_a_real_good_input(self):
        events = teach(self.folder, "demo")
        self.assertEqual(self.scan()["demo"], 1)
        photo = self.folder / "22.jpg"
        Image.new("RGB", (320, 240)).save(photo)
        events[5]["sha256"] = hashlib.sha256(photo.read_bytes()).hexdigest()
        self.write(events)
        self.assertEqual(self.scan()["demo"], 0)
        self.assertEqual(E.index([self.caps], self.out)[0][0]["quality"]["rejected"], {"22": "dark"})

    def test_missing_frames_cannot_bypass_the_majority_rule(self):
        events = list(map(json.loads, self.log.read_text().splitlines()))
        by = {e.get("seq"): e for e in events}
        for seq in range(34, 49):
            by[seq].update(held=1, drive_duplicate=1, duplicate_of=-123)
            (self.folder / f"{seq}.jpg").unlink()
        self.write(events)
        self.assertEqual(self.scan()["direction"], 0)
        report = E.index([self.caps], self.out)[1][-1]["quality"]
        self.assertEqual((report["pictures"], report["omitted"], report["verdict"]), (9, [], "bad"))
        self.assertEqual(report["bad"], {str(s): "missing" for s in range(34, 49)})
        for seq in range(34, 49):
            by[seq]["duplicate_of"] = seq - 1
        self.write(events)
        self.assertEqual(self.scan()["direction"], 0)
        report = E.index([self.caps], self.out)[1][-1]["quality"]
        self.assertEqual(report["omitted"], [34])
        self.assertEqual(len(report["bad"]), 14)

    def test_omission_requires_same_drive_and_verified_previous_picture(self):
        events = list(map(json.loads, self.log.read_text().splitlines()))
        by = {e.get("seq"): e for e in events}
        frame = by[35]
        frame.update(held=1, drive_duplicate=1, duplicate_of=34)
        (self.folder / "35.jpg").unlink()
        self.write(events)
        self.assertEqual(E.training_list.clips(self.folder)[1]["omitted"], 1)
        for patch in (dict(gap=1), dict(mode="LOCK"), dict(roam=dict(frame["roam"], at=900)),
                      dict(active="B"), dict(duplicate_of=None)):
            q = E.training_list.Pictures(self.folder, [by[34], dict(frame, **patch)])
            self.assertEqual(q.bad, {35: "missing"})
        (self.folder / "34.jpg").write_bytes(b"corrupt")
        q = E.training_list.Pictures(self.folder, [by[34], frame])
        self.assertEqual(q.bad, {34: "checksum", 35: "missing"})
        self.assertEqual(E.training_list.clips(self.folder)[1]["omitted"], 0)
