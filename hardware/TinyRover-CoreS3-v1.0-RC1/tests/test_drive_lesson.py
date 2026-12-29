"""Synthetic floor records only. No vehicle or published model."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import drive_lesson as lesson
import experience
import test_way as T


def stretch(action="F", human=False, wrap=False):
    start = 0xffffff00 if wrap else 1000
    stamp = lambda t: (start+t) & 0xffffffff
    rows = []
    for seq, ms in enumerate(range(-100, 801, 100), 1):
        mm = min(600, max(0, ms)) // 5 * (1 if action == "F" else -1)
        active = action if 0 <= ms < 600 else "STOP"
        rows.append(dict(type="frame", seq=seq, fresh="fresh", imu_ok=1, gap=0, vbus=0, ms=stamp(ms),
                         id=9, arm=14, end=stamp(600), active=active, mode="WEB_BENCH" if human else "ROAM",
                         roam=dict(at=800), front=[1000-mm, stamp(ms)], rear=[500+mm, stamp(ms)],
                         front_status=0, rear_status=11))
    sample = dict(decision_ms=start, end=stamp(600), seq=1, run=800, pushed_ms=600,
                  kind="forward" if action == "F" else "reverse", outcome="drove")
    if human:
        sample.update(kind="takeover", action=action, id=9, arm=14, outcome="unrated", prior_action="FR",
                      capture="c", session=1, scene="narrow", teaching_id="test", place="A", device="r")
    return rows, sample


def drive(direction, visit, place, rate):
    for ms in range(500, 901, 100):
        yield dict(device="r", kind=direction, session=visit, capture=str(visit), photo=f"{visit}-{ms}",
                   place=place, pushed_ms=ms, range_change_mm=rate*(ms-100))


class Lessons(unittest.TestCase):
    def test_real_reader_to_range_estimate(self):
        with TemporaryDirectory() as root:
            cap = T.floor(T.record(root, T.drive("FL", True)), 0)
            path = cap/"events.jsonl"
            rows = list(map(json.loads, path.read_text().splitlines()))
            for r in rows[1:]:
                ms = (r["seq"] - 20)*100
                mm = min(1000, max(0, ms))//4 - min(600, max(0, ms-3500))//4
                r["front"][0], r["rear"][0] = 1300-mm, 600+mm
            path.write_text("".join(json.dumps(r)+"\n" for r in rows))
            batch = experience.read(cap)
            result = lesson.report(batch)
            brief = {}
            experience.collect(Path(root), Path(root)/"index", brief=brief)
            self.assertEqual(brief["forward"]["samples"], 1)
            self.assertEqual(brief["reverse"]["samples"], 1)
            self.assertEqual([result[k]["samples"] for k in lesson.AUTO], [1, 1])
            json.dumps(result, allow_nan=False)
            (cap/"kinds.json").write_text('{"version":1,"exam":true,"parts":[]}')
            self.assertEqual(experience.read(cap), [])

    def test_pre_start_motion_does_not_teach(self):
        for action, mm in (("F", 60), ("B", -60)):
            for wrap in (False, True):
                events, row = stretch(action, True, wrap)
                for e in events[1:]:
                    e["front"][0], e["rear"][0] = 1000-mm, 500+mm
                for key in ("front", "rear"):
                    events[1][key][1] -= 20
                lesson.annotate(None, events, [row])
                self.assertNotIn("range_change_mm", row)
                self.assertEqual(row["outcome"], "unrated")
                self.assertFalse(lesson.report([row])["teaching"]["corrections"])

    def test_separate_range_clocks(self):
        events, row = stretch("F", True, True)
        # Front baseline is in the second packet, rear baseline in the third.
        events[0]["front"][0] += 60
        events[0]["rear"][0] = events[1]["rear"][0] = 440
        events[1]["rear"][1] -= 20
        events[2]["rear"][1] -= 100
        events[2]["rear"][0] = 500
        lesson.annotate(None, events, [row])
        self.assertEqual(row["range_change_mm"], 120)

    def test_both_ranges_and_time_required(self):
        for action in ("F", "B"):
            events, row = stretch(action, wrap=True)
            lesson.annotate(None, events, [row])
            self.assertEqual(row["range_change_mm"], 120)
        for patch in (dict(vbus=1), dict(gap=1), dict(hit=1), dict(active="BR"), dict(imu_ok=0)):
            events, row = stretch()
            events[3].update(patch)
            lesson.annotate(None, events, [row])
            self.assertNotIn("range_change_mm", row)
        for change in ("wrong", "stale", "future", "jump"):
            events, row = stretch()
            for e in events:
                if change == "wrong":
                    e["rear"][0] = 500
                elif change == "jump" and e["seq"] == 4:
                    e["front"][0] = 100
                elif change in ("stale", "future"):
                    e["rear"][1] += -300 if change == "stale" else 1
            lesson.annotate(None, events, [row])
            self.assertNotIn("range_change_mm", row)

    def test_no_human_credit_without_followup(self):
        for change in ("partial", "arm", "crash", "ok"):
            events, row = stretch("B", human=True)
            if change == "partial":
                del events[-2:]
            if change == "arm":
                events[-2]["arm"] = 8
            if change == "crash":
                events[-2]["hit"] = 1
            lesson.annotate(None, events, [row])
            self.assertEqual(row["outcome"], {"ok":"progress","crash":"adverse"}.get(change,"unrated"))
            self.assertEqual(lesson.report([row])["reverse"]["samples"], 0)
        turn = dict(row, action="FL", outcome="unrated", confirmed_stop=True)
        self.assertFalse(lesson.report([turn])["teaching"]["corrections"])
        lesson2 = [dict(r, capture="d", session=2) for r in (turn, row)]
        result = lesson.report([turn, row] + lesson2)["teaching"]
        self.assertEqual((result["checked"], result["agreed"]), (1,1))
        self.assertEqual(result["corrections"], [dict(scene="narrow", prior_action="FR", actions=["FL","B"], visits=2)])

    def test_fit_then_unseen_place_against_old_and_fixed(self):
        for k in lesson.AUTO:
            training = list(drive(k,1,"A",.1)) + list(drive(k,2,"A",.3))
            exam = list(drive(k,3,"B",.3))
            result = lesson.report(training+exam)[k]
            self.assertEqual(result["status"], "improved")
            worst = result["worst_mm"]
            self.assertLessEqual(worst["candidate"], min(worst["prior"], worst["rule"]))
            self.assertEqual(worst["rule"], 900*.5 - 800*.3)
            self.assertLess(result["candidate_mm"], min(result["prior_mm"], result["rule_mm"]))
            old_wins = lesson.report(training+list(drive(k,3,"B",.1)))[k]
            self.assertEqual(old_wins["status"], "not_proven")
            self.assertEqual(old_wins["fit"], result["fit"])
            for patch in (dict(device="other"), dict(place="A"), dict(place="N"), dict(session=1),
                          dict(capture="1"), dict(photo="1-500"), dict(pushed_ms=990)):
                bad = [dict(r, **patch) for r in exam]
                self.assertEqual(lesson.report(training+bad)[k]["status"], "short")
