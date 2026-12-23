"""The still read's ToF fields: CoreS3 /state `rear`/`front` = [mm, device ms of the read], -1 = no valid range.

Regression (2026-12-23 STILL line rear_valid=0/None/None/None): the summary and the journal line must say WHY a
sensor had no valid reading (no_echo = fresh -1 from the rover, stale, missing field), so a rover that truly reports
nothing is told apart from a Deck read of the wrong key, index or age.
"""
import unittest

import tinyrover_ready as R
import tinyrover_shadow_order as O
import tinyrover_still as S

MS = 5_000


def message(rear, front=(412, MS - 30), ms=MS, **extra):
    m = {"type": "frame", "epoch": "a1b2c3d4e5f60718", "session": 719790241, "seq": 1, "ms": ms,
         "active": "STOP", "imu_ok": 1, "imu": [[ms, 0, 0, 1, 0, 0, 0]], "imu_drop": 0, "tilt": False, "hit": False,
         "front": list(front), "sonar": [-1, ms - 100]}
    if rear is not None:
        m["rear"] = list(rear) if isinstance(rear, tuple) else rear
    m.update(extra)
    return m


class SensorTest(unittest.TestCase):
    def test_reads_mm_from_index_0_and_read_time_from_index_1(self):
        got = S.sensor(message((812, MS - 40)), "rear", S.TOF_FRESH_MS)
        self.assertEqual(got, {"mm": 812, "read_ms": MS - 40, "age_ms": 40, "valid": True})

    def test_fresh_minus_one_is_not_valid(self):
        got = S.sensor(message((-1, MS - 40)), "rear", S.TOF_FRESH_MS)
        self.assertEqual((got["mm"], got["age_ms"], got["valid"]), (-1, 40, False))

    def test_age_wraps_with_the_uint32_device_clock(self):
        got = S.sensor(message((500, 0xFFFFFFF0), ms=0x10), "rear", S.TOF_FRESH_MS)
        self.assertEqual((got["age_ms"], got["valid"]), (0x20, True))

    def test_missing_or_malformed_field_is_none(self):
        for rear in (None, [500], [500.0, MS], "500", [500, MS, 1]):
            self.assertIsNone(S.sensor(message(rear), "rear", S.TOF_FRESH_MS), rear)

    def test_same_validity_rule_as_homes_judge(self):
        for pair in ((812, MS - 40), (-1, MS - 40), (0, MS - 40), (812, MS - 219), (812, MS - 220), (812, MS - 900)):
            m = message(pair)
            self.assertEqual(S.sensor(m, "rear", S.TOF_FRESH_MS)["valid"], R.distance(m, "rear") is not None, pair)


class SummaryTest(unittest.TestCase):
    def rows(self, rears):
        return [S.still_row(message(r, seq=i + 1), False) for i, r in enumerate(rears)]

    def test_counts_why_readings_are_not_valid(self):
        rows = self.rows([(-1, MS - 40)] * 5 + [(-1, MS - 300)] * 2 + [None] * 3 + [(640, MS - 50)])
        t = S.tof_summary(rows, "rear")
        self.assertEqual((t["rows"], t["valid"], t["no_echo"], t["stale"], t["missing"]), (8, 1, 5, 2, 3))
        self.assertEqual((t["mm_min"], t["mm_max"], t["age_ms_max"], t["last_mm"]), (640, 640, 50, 640))

    def test_rover_reporting_minus_one_gives_a_no_echo_line(self):
        """The 2026-12-23 still read: 268 rows, front 73-80 mm, rear always a fresh -1."""
        rows = [S.still_row(message((-1, MS + i - 40), front=(73 + i % 8, MS + i - 63), ms=MS + i, seq=20836 + i),
                            False) for i in range(268)]
        s = dict(S.summarize(rows, {"GET /": 1, "GET /state": 300}), t_utc="x")
        self.assertEqual(s["rear"]["valid"], 0)
        self.assertEqual((s["rear"]["no_echo"], s["rear"]["stale"], s["rear"]["missing"]), (268, 0, 0))
        self.assertEqual(s["rear"]["last_mm"], -1)
        self.assertEqual(s["action_commands_sent"], 0)
        got = parse(O.still_lines("0c5da534aa", s))
        self.assertEqual(got["STILL"]["session"], "719790241")
        self.assertEqual(got["STILL"]["seq"], "20836-21103")
        self.assertEqual(got["STILL_TOF"], {"run": "0c5da534", "front_valid": "268/73/80/63", "rear_valid": "0"})
        self.assertEqual(got["STILL_BAD"], {"run": "0c5da534", "front_bad": {}, "rear_bad": {"no_echo": 268}})

    def test_codex_repro_keeps_reason_and_count(self):
        """Codex review of 6e01fa8e: the one-line form was cut at 190 chars, at `rear_bad=no_echo` and at `re`."""
        for rear, bad in ((tof(0, None, None, None, no_echo=268), {"no_echo": 268}),
                          (tof(267, 412, 510, 150, no_echo=1), {"no_echo": 1})):
            s = codex(rear)
            got = parse(O.still_lines("local-20261223023716", s))
            self.assertEqual(got["STILL"], {"run": "20261223023716", "rows": "268", "active_all_stop": "1",
                                            "imu_ready": "268", "tilt": "0", "crash": "0", "session": "1130142941",
                                            "seq": "20836-21136"})
            self.assertEqual(got["STILL_TOF"]["front_valid"], "268/412/510/150")
            self.assertEqual(got["STILL_TOF"]["rear_valid"], "0" if rear["valid"] == 0 else "267/412/510/150")
            self.assertEqual(got["STILL_BAD"], {"run": "20261223023716", "front_bad": {}, "rear_bad": bad})

    def test_worst_case_mixed_window_parses_back_exactly(self):
        """Both sides bad for every reason at once, the largest numbers the fields can carry."""
        big = 4294967295
        front = tof(big, 4000, 4000, 219, no_echo=big, stale=big, missing=big)
        rear = tof(big, 2000, 2000, 219, no_echo=big, stale=big, missing=big)
        s = codex(rear, front=front, rows=big, imu_ready=big, tilt=big, crash=big,
                  sessions=[["e", str(big)]], seq_first=big, seq_last=big)
        got = parse(O.still_lines("local-20261223023716", s))
        self.assertEqual(got["STILL"]["seq"], f"{big}-{big}")
        self.assertEqual(got["STILL_TOF"]["rear_valid"], f"{big}/2000/2000/219")
        every = dict.fromkeys(O.BAD_WORDS, big)
        self.assertEqual((got["STILL_BAD"]["front_bad"], got["STILL_BAD"]["rear_bad"]), (every, every))

    def test_mixed_reasons_from_real_rows(self):
        rows = self.rows([None] * 4 + [(-1, MS - 500)] * 3 + [(-1, MS - 10)] * 2 + [(700, MS - 10)])
        got = parse(O.still_lines("local-20261223023716", dict(S.summarize(rows, {}), t_utc="x")))
        self.assertEqual(got["STILL_BAD"]["rear_bad"], {"no_echo": 2, "stale": 3, "missing": 4})
        self.assertEqual(got["STILL_TOF"]["rear_valid"], "1/700/700/10")

    def test_no_bad_line_when_every_reading_is_valid(self):
        rows = self.rows([(640, MS - 50)] * 3)
        lines = O.still_lines("abcdef1234", dict(S.summarize(rows, {}), t_utc="x"))
        self.assertEqual([x.split()[0] for x in lines], ["DECKAI_TINYROVER_STILL", "DECKAI_TINYROVER_STILL_TOF"])
        parse(lines)

    def test_old_summary_without_counts_still_formats(self):
        old = {"rows": 2, "active_all_stop": True, "imu_ready": 2, "tilt": 0, "crash": 0,
               "front": {"rows": 2, "valid": 2, "mm_min": 1, "mm_max": 2, "age_ms_max": 3},
               "rear": {"rows": 2, "valid": 0, "mm_min": None, "mm_max": None, "age_ms_max": None},
               "sessions": [["e", "9"]], "seq_first": 1, "seq_last": 2}
        got = parse(O.still_lines("abcdef12", old))
        self.assertEqual(got["STILL_TOF"], {"run": "abcdef12", "front_valid": "2/1/2/3", "rear_valid": "0"})
        self.assertNotIn("STILL_BAD", got)


# ---------------------------------------------------------------- helpers

LOGGED = len(" logged=HH:MM:SSZ")     # tinyrover_overlay.PacedLog
TAIL = 384                            # what one-wifi-release-v2 --logs-seconds returns per poll


def tof(valid, lo, hi, age, **bad):
    return dict({"rows": valid + sum(bad.values()), "valid": valid, "mm_min": lo, "mm_max": hi, "age_ms_max": age,
                 "no_echo": 0, "stale": 0, "missing": 0, "last_mm": None}, **bad)


def codex(rear, front=None, **extra):
    return dict({"status": "still_summary", "rows": 268, "active_all_stop": True, "imu_ready": 268, "tilt": 0,
                 "crash": 0, "front": front or tof(268, 412, 510, 150), "rear": rear,
                 "sessions": [["a1b2c3d4e5f60718", "1130142941"]], "seq_first": 20836, "seq_last": 21136}, **extra)


def parse(lines):
    """{kind: {key: value}} from the journal lines alone; every line whole, under the cap, with margin."""
    out = {}
    for line in lines:
        assert line.isascii() and len(line) < O.MAX_LINE, (len(line), line)    # < : nothing was cut
        assert len(line) + LOGGED + 1 <= TAIL // 2 + 32, line                    # the reader's tail, with margin
        kind, *pairs = line.split(" ")
        fields = dict(pair.split("=", 1) for pair in pairs)
        for key in ("front_bad", "rear_bad"):
            if key in fields:
                value = fields[key]
                fields[key] = {} if value == "none" else {w: int(n) for w, n in (x.split(":") for x in value.split(","))}
                assert set(fields[key]) <= set(O.BAD_WORDS), value
        out[kind.removeprefix("DECKAI_TINYROVER_")] = fields
    return out


if __name__ == "__main__":
    unittest.main()
