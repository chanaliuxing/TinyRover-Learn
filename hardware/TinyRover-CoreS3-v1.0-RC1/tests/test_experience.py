"""Offline Deck candidate index. The camera, clock, actions and receipts are all fixtures."""
import json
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
