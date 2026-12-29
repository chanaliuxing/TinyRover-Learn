"""Learning which way to go: honest counts, an exam that cannot be passed by a trick, and old recordings carried over whole.
Made-up recordings and a made-up depth model. No console, no car."""
import gzip
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "host"))
import pack_old_runs    # noqa: E402
import way_count        # noqa: E402
import way_exam         # noqa: E402
from roam_labels import WHY as WHYS     # noqa: E402

F, B = 1, 2
WHY = {name: i for i, name in enumerate(WHYS)}
STEER = {"F": 0, "FL": 1, "FR": 2}
S = 10**9


def record(root, legs, number=0, t0=0xffffffff - 4000, front=lambda ms: 3000 - ms % 2400 // 2, minutes=10, eye=(9999, 9999, 9999), hits=(), dull=False,
           after_ms=6000, name=None, moving=True):
    """A recording as the console writes it: it stands, drives its legs [(phase, steer, start, end, rolled, why)], stands again."""
    ns = (1798400000 + number * minutes * 60) * S
    d = Path(root) / (name or f"{ns}-0123456789ABCDEF-{number + 1}")
    d.mkdir(parents=True)
    at, stop, lines = lambda ms: (t0 + ms) & 0xffffffff, max(leg[3] for leg in legs), []
    photo = Image.fromarray(np.random.default_rng(number).integers(0, 255, (24, 32, 3), np.uint8).repeat(10, 0).repeat(10, 1))
    for i, ms in enumerate(range(-2000, stop + after_ms, 100)):
        on, now, active = -200 <= ms <= stop, [], "STOP"
        for n, (phase, steer, start, end, rolled, why) in enumerate(legs, 1):
            if start <= ms:
                over = end <= ms
                now.append([n, phase, steer, at(start), at(end) if over else 0, rolled if ms >= start + rolled else 0, WHY[why] if over else 0])
                if not over:
                    active = (("F", "FL", "FR") if phase == F else ("B", "BL", "BR"))[steer]
        hit = next((h for h in hits if h <= ms < h + 300), None)
        row = dict(type="frame", epoch="0123456789ABCDEF", session=number+1, fresh="fresh", gap=0, imu_ok=1, rear_status=11, ms=at(ms), seq=i, mode="ROAM" if on else "LOCK", vbus=0, jpeg_mode="RGB", capture_us=at(ms - 40) * 1000,
                   front=[front(ms), at(ms)], front_status=0, rear=[900, at(ms)], active=active, hit=int(hit is not None), hit_ms=at(hit or 0),
                   imu=[[at(ms - 90 + 15 * k), .2 * (k % 2) if on else 0, .98, 0, 0, 0, 0] for k in range(6)], logged_ns=(ms + 5000) * 10**6)
        if ms >= -200:
            row["roam"] = dict(run=1, at=at(0), tight=0, why="", eye=[at(ms - 60), *eye], legs=now[-6:])
        if not dull:
            path = d / f"{i}.jpg"
            # Stand still through the decision. Motion must come from the action itself.
            if moving and 500 <= ms <= stop:
                Image.fromarray(np.roll(np.asarray(photo), ms // 100 * 6, axis=1)).save(path)
            else:
                photo.save(path)
            row["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        lines.append(json.dumps(row, separators=(",", ":")))
    (d / "events.jsonl").write_text("\n".join(lines) + '\n{"roam": cut off')
    return d


def drive(way, good, start=1000, why="near"):
    """It rolls straight on, then tries `way`: 2.4 s well, or badly after 0.8 s; then it backs off."""
    end = start + (2400 if good else 800)
    first = [(F, 0, start - 1000, start, 700, "moved")]
    return first + [(F, STEER[way], start, end, 0, "steered" if good else why), (B, 0, end + 100, end + 700, 200, "moved")]


def floor(d, number):
    """Model the Deck closing a confirmed interval. Do not create a formal training receipt."""
    device = dict(epoch="0123456789ABCDEF", session=number+1, device="Rover-CAFE")
    (d / "run.json").write_text(json.dumps(dict(schema=1, split="bench", group="manual-bench", device=device)))
    log = d / "events.jsonl"
    context = dict(type="floor_context", floor=True, place="A", scene="room", logged_ns=3*S)
    log.write_text(json.dumps(context) + "\n" + "\n".join(log.read_text().splitlines()[:-1]))
    (d / "EXPERIENCE_CLOSED").touch()
    return d


def tree(folder):
    return {str(p.relative_to(folder)): (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest()) for p in Path(folder).rglob("*") if p.is_file()}


class Case(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d, self.caps, self.out = Path(t.name), Path(t.name) / "captures", Path(t.name) / "out"

    def counted(self, photos=False, roots=None):
        return way_count.count(*way_count.collect(roots or [self.caps], self.out, photos), photos)


class Count(Case):
    def test_every_way_good_and_bad(self):
        i = 0
        for way, goods, bads in (("FL", 2, 1), ("F", 1, 2), ("FR", 3, 1)):
            for good in [True] * goods + [False] * bads:
                record(self.caps, drive(way, good), i, dull=True)
                i += 1
        n = self.counted()
        # Going on straight after a straight start is a leg of the same way: here it is the made-up one.
        self.assertEqual((n["good"], n["bad"]), (dict(FL=2, F=1, FR=3), dict(FL=1, F=2, FR=1)))
        self.assertEqual((n["recordings"], n["groups"], n["bad_groups"], n["enough"]), (10, 10, 4, False))
        self.assertEqual(n["short"], dict(answers=290, FL=14, F=13, FR=14, groups=1))
        text = way_count.table(n)
        self.assertIn("不够，不试教", text)
        self.assertNotIn("0123456789ABCDEF", text)
        self.assertNotIn(str(self.d), text)

    def test_one_event_counts_once_and_a_broken_link_is_one_drive(self):
        legs, at = drive("FL", False), 3500
        for _ in range(2):                                                    # the same corner again, seconds later
            legs += [(F, 0, at, at + 1000, 700, "moved"), (F, 1, at + 1000, at + 1800, 0, "near"), (B, 0, at + 1900, at + 2500, 200, "moved")]
            at += 3000
        legs += [(F, 0, at + 9000, at + 10000, 700, "moved"), (F, 1, at + 10000, at + 10800, 0, "near")]
        record(self.caps, legs, 0, dull=True)
        record(self.caps, drive("FL", False), 1, minutes=1, dull=True)
        n = self.counted()
        self.assertEqual((n["bad"]["FL"], n["again"]["FL"]), (3, 2))
        self.assertEqual((n["recordings"], n["groups"]), (2, 1))

    def test_the_same_event_across_a_broken_link(self):
        a = record(self.caps, drive("FL", False), 0, after_ms=200, dull=True)
        b = f"{int(a.name.split('-')[0]) + 4500 * 10**6}-0123456789ABCDEF-2"
        record(self.caps, drive("FR", False), 1, name=b, dull=True)
        self.assertEqual((self.counted()["bad"], self.counted()["again"]["FR"]), (dict(FL=1, F=0, FR=0), 1))

    def test_an_answer_that_does_not_count_hides_no_other(self):
        legs = drive("FL", False, why="bumped") + [(F, 0, 2600, 3600, 700, "moved"), (F, 2, 3600, 4400, 0, "near")]
        d = record(self.caps, legs, 0, dull=True)
        log = d / "events.jsonl"
        log.write_text(log.read_text().replace('"active":"FL"', '"active":"STOP"').replace('"active":"F"', '"active":"STOP"'))        # nobody pushed: a hand
        with mock.patch.dict(way_count.FITS, bumped=set()):
            self.assertEqual(self.counted()["bad"]["FR"], 1)

    def test_damaged_recordings_are_skipped_and_told(self):
        for i in range(4):
            record(self.caps, drive("FL", False), i, dull=True)
        a, b, c, _ = sorted(self.caps.iterdir())
        (a / "events.jsonl.gz").write_bytes(gzip.compress((a / "events.jsonl").read_bytes())[:-200])
        (a / "events.jsonl").unlink()
        (b / "events.jsonl").write_text('["roam"]\n' + (b / "events.jsonl").read_text())
        (c / "events.jsonl").write_text((c / "events.jsonl").read_text().replace('"ms":', '"sm":', 40))
        gone = record(self.caps, drive("FL", False), 9, dull=True)                      # the power went while it was unpacked
        (gone / "events.jsonl").unlink()
        (gone / "events.jsonl.gz").write_bytes(b"")
        (self.caps / "1798990000000000000-0123456789ABCDEF-9").mkdir()
        n = self.counted()
        self.assertEqual((n["broken"], n["bad"]["FL"]), (4, 1))
        self.assertIn("4 段读不了", way_count.table(n))

    def test_what_the_two_programs_cannot_both_mean_does_not_count(self):
        record(self.caps, drive("FR", True), 0, hits=(3000,), dull=True)        # well for 2 s, and a knock on the same way
        record(self.caps, drive("FR", False, why="bumped"), 1, dull=True)
        n = self.counted()
        self.assertEqual((n["good"]["FR"], n["differ"]["FR"], n["bad"]["FR"]), (0, 1, 1))
        self.assertEqual(n["differ_why"], {"drove/knock": 1})

    def test_who_chose(self):
        record(self.caps, drive("FL", True), 0, eye=(1400, 600, 500), dull=True)
        record(self.caps, drive("FL", True), 1, eye=(1400, 1600, 500), dull=True)
        record(self.caps, drive("FL", True), 2, eye=(500, 600, 1400), dull=True)        # the rule wanted the other side
        self.assertEqual(self.counted()["dice"]["FL"], 2)

    def test_the_look_that_made_it_turn_is_written_after_the_turn(self):
        """Roam.h turns at once when a new look arrives; and a turn after a straight start was chosen when that began."""
        for i, (first, shown) in enumerate(((1000, dict(FL=1)), (0, dict(FL=1)), (2500, dict(FL=0)))):
            caps, legs = self.d / f"c{i}", drive("FL", True)
            legs[0] = (*legs[0][:5], "moved" if i == 1 else "steered")
            d = record(caps, legs, i, dull=True, eye=(2000, 2000, 2000))
            rows = [json.loads(x) for x in (d / "events.jsonl").read_text().splitlines()[:-1]]
            for e in rows:
                ms = (e["ms"] - rows[20]["ms"] + (1 << 31)) % (1 << 32) - (1 << 31)
                if "roam" in e and first <= ms < first + 600:
                    e["roam"]["eye"][1:] = 1400, 600, 500
            (d / "events.jsonl").write_text("\n".join(map(json.dumps, rows)))
            self.out = self.d / f"o{i}"
            self.assertEqual(self.counted(roots=[caps])["good"]["FL"] - self.counted(roots=[caps])["dice"]["FL"], shown["FL"], i)

    def test_the_way_by_lot_is_told_with_its_chance_and_never_called_the_rule(self):
        """Firmware that draws now and then says for every leg what was free, what the rule wanted and what came out."""
        lot = lambda free, rule, drew: 128 | sum(1 << w for w in free) | rule << 3 | drew << 5
        code = lot((0, 1, 2), 1, 1)                                 # left, which the rule wanted too: it is the lot all the same
        for i, codes in enumerate(((code, code, 0), (0, 0, 0), None)):
            d = record(self.d / f"c{i}", drive("FL", False), 0, eye=(1400, 600, 500), dull=True)
            rows = [json.loads(x) for x in (d / "events.jsonl").read_text().splitlines()[:-1]]
            for e in rows:
                if "roam" in e and codes:
                    e["roam"].update(pick=25, drawn=[codes[leg[0] - 1] for leg in e["roam"]["legs"]])
            (d / "events.jsonl").write_text("\n".join(map(json.dumps, rows)))
        a, b, c = (way_count.legs(next((self.d / f"c{i}").iterdir())) for i in range(3))
        self.assertEqual(a[1]["lot"], dict(free=["F", "FL", "FR"], rule="FL", drew="FL", pick=25, chance=.333))
        self.assertEqual([(r["way"], r.get("drawn"), r["good"]) for r in a], [("F", False, None), ("FL", True, 0)])     # the start is told
        self.assertEqual([r[1]["rule"] for r in (a, b, c)], [False, True, True])
        self.assertEqual([r[1].get("lot") for r in (b, c)], [None, None])
        self.caps = self.d / "c0"
        n = self.counted()
        self.assertEqual((n["drawn"]["bad"]["FL"], n["drawn"]["all"], n["dice_bad"]["FL"]), (1, dict(FL=1, F=0, FR=0), 1))
        self.assertIn("抽签定的", way_count.table(n))
        self.caps, self.out = self.d / "c2", self.d / "o2"
        self.assertNotIn("抽签定的", way_count.table(self.counted()))

    def test_stopped_by_the_camera_but_the_laser_says_too_near(self):
        """That the camera stopped it is an opinion. 20 cm by the laser is not."""
        for i, (way, wall, start, end, bad) in enumerate((("F", 150, 1000, 2200, 1), ("FL", 190, 1000, 2200, 1), ("F", 260, 1000, 2200, 0),
                                                          ("F", 150, 1000, 3300, 0), ("FR", 150, 1000, 1200, 0), ("FL", 190, 1000, 2201, 0))):
            legs = [(F, 0, 0, start, 700, "steered"), (F, STEER[way], start, end, 0, "seenAhead"), (B, 0, end + 800, end + 1400, 200, "moved")]
            record(self.d / f"c{i}", legs, 0, dull=True, front=lambda ms: wall if i == 5 else max(wall, 1500 - max(0, ms) * (1500 - wall) // end))       # the last was that near before
            r = way_count.legs(next((self.d / f"c{i}").iterdir()))[1]
            self.assertEqual((r["way"], r["good"] == 0, r["why"] == "near"), (way, bool(bad), bool(bad)), i)

    def test_enough_is_exactly_the_line(self):
        row = dict(why="near", outcome="unknown", fits=True, ms=1000, wall=0., rule=False, again=False)
        rows = [dict(row, way=w, good=0, g=i % 5, capture=str(i % 5)) for w in way_count.WAYS for i in range(15)]
        rows += [dict(row, way="F", good=1, why="drove", g=0, capture="0")] * 255
        self.assertTrue(way_count.count(rows)["enough"])
        for less in (rows[1:] + rows[-1:], rows[:-1], [dict(r, g=min(r["g"], 3)) for r in rows]):
            self.assertFalse(way_count.count(less)["enough"])

    def test_reads_only_and_again_only_what_is_new(self):
        record(self.caps, drive("FL", False), 0)
        before = tree(self.caps)
        with mock.patch.object(way_count.outcomes, "small", side_effect=AssertionError("opened a picture")):
            first = self.counted()
        self.assertEqual(self.counted(photos=True)["bad"], first["bad"])
        with mock.patch.object(way_count, "legs", side_effect=AssertionError("read again")):
            self.assertEqual(self.counted(), first)
        self.assertEqual(tree(self.caps), before)
        record(self.caps, drive("FR", False), 1)
        self.assertEqual(self.counted()["bad"], dict(FL=1, F=0, FR=1))


class Pack(Case):
    def test_carried_over_it_counts_the_same(self):
        for i, (way, good) in enumerate((("FL", True), ("F", False), ("FR", False))):
            record(self.caps, drive(way, good), i, after_ms=60000)
        (self.caps / "1798300000000000000-0123456789ABCDEF-1").mkdir()              # before V20
        old, tar = tree(self.caps), self.d / "old-runs.tar"
        said = pack_old_runs.pack(self.caps, tar)
        self.assertEqual((said["recordings"], tree(self.caps)), (3, old))
        self.assertEqual(said["sha256"], hashlib.sha256(tar.read_bytes()).hexdigest())
        self.assertLess(said["pictures"], 120)                                    # the minutes of standing stay behind
        with self.assertRaises(FileExistsError):
            pack_old_runs.pack(self.caps, tar)
        self.assertTrue(tar.exists())
        want = self.counted(photos=True)
        logs = self.d / "logs.tar"
        self.assertEqual(pack_old_runs.pack(self.caps, logs, photos=False)["pictures"], 0)
        new = self.d / "captures-old"
        self.assertEqual(pack_old_runs.unpack(logs, new), 3)
        self.out = self.d / "out2"
        self.assertEqual(self.counted(roots=[new])["bad"], want["bad"])
        self.assertEqual(pack_old_runs.unpack(tar, new), said["pictures"])           # the pictures later
        self.assertEqual(self.counted(photos=True, roots=[new]), want)
        self.assertEqual(self.counted(photos=True, roots=[new, self.caps]), want)    # here and there: each once
        lines = gzip.decompress(next(new.glob("1798400000*/events.jsonl.gz")).read_bytes()).splitlines()
        source = next(self.caps.glob("1798400000*/events.jsonl")).read_bytes().splitlines()
        self.assertTrue(set(lines) <= set(source))

    def test_nothing_else_is_unpacked(self):
        import io
        import tarfile
        for name in ("../x.jpg", "1798400000000000000-AB-1/run.json", "/etc/1.jpg"):
            bad = self.d / "bad.tar"
            with tarfile.open(bad, "w") as tar:
                head = tarfile.TarInfo(name)
                head.size = 1
                tar.addfile(head, io.BytesIO(b"x"))
            with self.assertRaises(ValueError):
                pack_old_runs.unpack(bad, self.d / "to")
            self.assertFalse((self.d / "to").exists())


def world(seed=0, n=600, groups=20, view=0., side=0., front=0., when=0., danger=0.):
    """Choices with a planted reason why they went well. Every lane is seen, and the way was thrown by dice.
    view: the free lane of the way it went, in the picture only. side: as view, turns only against the other side.
    front: the laser's range. when: the time since the start. danger: how narrow the place is, whichever way."""
    r = np.random.default_rng(seed)
    lanes, laser, place = r.uniform(.3, 2.5, (n, 3)), r.uniform(.3, 3, n), r.normal(size=n)
    way, g, since = r.integers(0, 3, n), np.sort(r.integers(0, groups, n)), r.uniform(0, 120, n)
    own = np.log(lanes[np.arange(n), way])
    z = 1.7 + view * own + front * np.log(laser) + when * (since / 60 - 1) + danger * place
    inner = r.normal(size=(n, 3, 384)) * .1
    inner[:, :, 0] += place[:, None] * 3
    aside = np.c_[r.integers(8, 13, n), r.integers(0, 250, n), since, r.integers(2, 40, n), g, r.uniform(size=n), since / 60, g]
    return dict(y=(r.uniform(size=n) < 1 / (1 + np.exp(-z))).astype(int), g=g, way=way, dice=np.ones(n, bool), front=laser, nothing=np.zeros(n),
                fault=np.zeros(n), lane=lanes, turn=lanes, eyes=lanes, rough=np.full(n, .02), inner=inner, aside=aside)


class Exam(unittest.TestCase):
    def take(self, d, shuffles=60):
        with mock.patch.object(way_exam, "DRAWS", 200):
            return way_exam.exam(d, shuffles)

    def test_auc(self):
        r = np.random.default_rng(0)
        s, y = r.integers(0, 9, 80).astype(float), r.integers(0, 2, 80)
        slow = np.mean([(a > b) + .5 * (a == b) for a in s[y == 1] for b in s[y == 0]])
        self.assertAlmostEqual(way_exam.auc(s, y), slow)

    def test_nothing_to_learn_is_never_passed(self):
        got = [self.take(world(seed)) for seed in range(6)]
        self.assertNotIn("passed", [r["word"] for r in got])
        self.assertLess(np.mean([r["learned"] for r in got]), .56)
        self.assertNotIn("void", [r["word"] for r in got])                       # two guesses that are alike prove no trick

    def test_learns_a_way_that_the_rule_does_not_see(self):
        d = world(1, view=2.5)
        d["eyes"] = d["lane"] = np.random.default_rng(5).uniform(.3, 2.5, d["lane"].shape)      # only `turn` knows it
        r = self.take(d)
        self.assertEqual((r["word"], all(r["held"].values())), ("passed", True), r)
        self.assertGreater(r["turns_auc"], r["turned_auc"] + .1)

    def test_no_better_than_the_rule_or_the_laser(self):
        r = self.take(world(1, view=2.5))
        self.assertTrue(r["held"]["score"] and r["held"]["sides"])
        self.assertEqual((r["held"]["rule"], r["word"]), (False, "failed"))
        r = self.take(world(2, front=3.))
        self.assertEqual((r["held"]["score"], r["held"]["front"], r["word"]), (True, False, "failed"))

    def test_knowing_danger_is_not_choosing(self):
        r = self.take(world(3, danger=2.5))
        self.assertTrue(r["held"]["score"] and r["held"]["rule"] and r["held"]["shuffled"])
        self.assertEqual((r["held"]["sides"], r["word"]), (False, "failed"))
        self.assertIn("没有证明会选哪一边", way_exam.verdict(r))

    def test_a_narrow_place_where_the_rule_takes_the_freer_side(self):
        """It goes badly there whichever way it turns. Then `the other side is near` is a sign of it, and no reason to turn."""
        passed = 0
        for seed in range(8):
            r, d = np.random.default_rng(seed), world(seed, n=500)
            n, freer = len(d["y"]), np.where(d["turn"][:, 0] >= d["turn"][:, 2], 0, 2)
            rule = r.uniform(size=n) < .7
            d["way"], d["dice"] = np.where(rule, freer, d["way"]), ~rule
            tight = np.log(np.minimum(d["turn"][:, 0], d["turn"][:, 2]))
            d["y"] = (r.uniform(size=n) < 1 / (1 + np.exp(-(3.2 + 3 * tight)))).astype(int)
            d["lane"] = d["eyes"] = r.uniform(.3, 2.5, (n, 3))
            passed += self.take(d, 40)["word"] == "passed"
        self.assertLessEqual(passed, 1)

    def test_too_few_turns_by_dice_tell_nothing(self):
        d = world(1, view=2.5)
        d["eyes"] = d["lane"] = np.random.default_rng(5).uniform(.3, 2.5, d["lane"].shape)
        d["dice"][:] = False
        r = self.take(d)
        self.assertEqual((r["told"], r["word"]), (False, "failed"))
        self.assertIn("说不准", way_exam.verdict(r))

    def test_a_trick_of_the_data_makes_it_void(self):
        r = self.take(world(4, when=3., view=1.))
        self.assertEqual((r["void"], r["word"]), (True, "void"))
        self.assertIn("作废", way_exam.table(r))

    def test_no_drive_is_both_taught_and_asked(self):
        d = world(5, view=2.)
        e, seen = way_exam.Exam(d), []
        real = way_exam.fit

        def watched(x, y, held=way_exam.HELD):
            seen.append(len(y))
            return real(x, y, held)
        with mock.patch.object(way_exam, "fit", watched):
            e.answers(e.x, d["y"])
        self.assertEqual(seen, [int((e.fold != f).sum()) for f in range(5)])
        for k in range(20):
            self.assertEqual(len(set(e.fold[d["g"] == k])), 1)


class Whole(Case):
    """From recordings to a word, with a depth model that is made up."""

    class Eyes:
        looked = 0

        def look(self, images):
            Whole.Eyes.looked += len(images)
            v = np.linspace(0, 1, 240)[:, None] * np.ones((1, 320))
            from depth_view import INVERSE
            return (2 * INVERSE[:, None] + 1 + 0 * v)[None], np.random.default_rng(0).normal(size=(1, 13, 24, 384)).astype(np.float32)

    def test_valid_archive_with_changed_features_is_recomputed(self):
        import depth_view
        floor(record(self.caps, drive("FL", True)), 0)
        rows = way_count.usable(way_exam.experience.index([self.caps], self.out)[1])
        Whole.Eyes.looked = 0
        with mock.patch.object(depth_view, "eyes_of", lambda model: Whole.Eyes()):
            _, first = way_exam.look(rows, "model", self.out)
            file, = (self.out / "looked").glob("*.npz")
            with np.load(file) as saved:
                features = dict(saved)
            features["turn"][:] = 999
            np.savez(file, **features)
            _, second = way_exam.look(rows, "model", self.out)
            self.assertEqual(Whole.Eyes.looked, 2)
            np.testing.assert_equal(second["turn"], first["turn"])

    def test_teaches_only_when_there_is_enough(self):
        import depth_view
        i = 0
        for _ in range(3):
            for way in STEER:
                for good in (True, True, False):
                    floor(record(self.caps, drive(way, good), i), i)
                    i += 1
        Whole.Eyes.looked = 0
        with mock.patch.object(depth_view, "eyes_of", lambda model: Whole.Eyes()):
            said = way_exam.lesson("model", [self.caps], self.out)
            self.assertEqual((said["way"], said["left"], Whole.Eyes.looked), ("short", "6good/3bad", 0))
            self.assertFalse((self.out / "exam.json").exists())
            with mock.patch.multiple(way_count, LEAST=27, LEAST_BAD=3, LEAST_GROUPS=5), mock.patch.object(way_exam, "SHUFFLES", 20):
                said = way_exam.lesson("model", [self.caps], self.out)
                self.assertIn(said["way"], ("failed", "void"))
                self.assertEqual(Whole.Eyes.looked, 27)
                for text in ((self.out / "exam.md").read_text(), json.dumps(said)):
                    self.assertNotIn("0123456789ABCDEF", text)
                self.assertTrue(all(len(str(v)) <= 40 for v in said.values()))
                self.assertEqual(way_exam.lesson("model", [self.caps], self.out)["way"], "examined_before")
                (self.out / "exams.jsonl").unlink()
                broken = sorted((self.out / "looked").iterdir())[0]
                broken.write_bytes(broken.read_bytes()[:500])                       # the power went
                way_exam.lesson("model", [self.caps], self.out)
                self.assertEqual(Whole.Eyes.looked, 28)                             # a stop costs nothing else that was done


if __name__ == "__main__":
    unittest.main()
