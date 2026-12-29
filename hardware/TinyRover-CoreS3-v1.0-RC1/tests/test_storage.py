"""Less rubbish on the disk, and nothing lost that matters: compressing, choosing stretches, and what may ever be deleted.
Made-up recordings in a temporary folder. No console, no hardware."""
import contextlib
import gzip
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image, ImageFilter

HOST = Path(__file__).resolve().parent.parent / "host"
sys.path.insert(0, str(HOST))
import event_log    # noqa: E402
import tidy         # noqa: E402
import training_list as tl    # noqa: E402
from photo_kinds import kinds, write_kinds    # noqa: E402
from standing import AFTER, BACK, EVERY, Standing    # noqa: E402

S = 1_000_000_000


def room(seed=0, wide=1200):
    """A made-up room, wider than the picture: patches with edges."""
    r = np.random.default_rng(seed)
    a = np.full((240, wide, 3), 120, np.uint8)
    for _ in range(140):
        x, y, w, h = r.integers(0, wide), r.integers(0, 240), r.integers(10, 90), r.integers(10, 90)
        a[y:y + h, x:x + w] = r.integers(30, 230, 3)
    return Image.fromarray(a)


def recording(captures, day=0, seconds=60, drive=(10, 50), knock=None, front=lambda t: 1500, moves=True, fps=5, vbus=0,
              spoil=lambda i, im: im, no=0):
    """Stands, drives forward through the room, stands."""
    ns = time.time_ns() - int(day * 86400 * S) + no
    d = captures / f"{ns:019d}-0123456789ABCDEF-{no + 1}"
    d.mkdir(parents=True)
    view = room(no)
    with open(d / "events.jsonl", "w") as f:
        for i in range(seconds * fps):
            t = i / fps
            ms, on = 1000 + int(t * 1000), drive[0] <= t < drive[1]
            hit = int(knock is not None and knock <= t < knock + .6)
            f.write(json.dumps(dict(type="frame", seq=i + 1, capture_us=(ms - 50) * 1000, ms=ms, logged_ns=ms * 10**6, hit=hit, tilt=0,
                                    active="F" if on else "STOP", why="impact" if hit else "ready", vbus=vbus, jpeg_mode="RGB",
                                    front=[int(front(t)), ms], rear=[900, ms], mode="ROAM")) + "\n")
            x = int((min(max(t, drive[0]), drive[1]) - drive[0]) * 20) if moves else 0
            spoil(i, view.crop((x, 0, x + 320, 240))).save(d / f"{i + 1}.jpg", quality=80)
    old = time.time() - 3600
    os.utime(d / "events.jsonl", (old, old))
    return d


class Case(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name) / "captures"

    def run_tool(self, tool, *args):
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["x", str(self.d), *map(str, args)]), contextlib.redirect_stdout(out):
            tool.main()
        return out.getvalue()


class Log(Case):
    def test_compressed_it_reads_the_same_and_the_learner_does_not_start_over(self):
        d = recording(self.d, seconds=20, drive=(5, 15), knock=12)
        raw, size, before = (d / "events.jsonl").read_bytes(), event_log.log_size(d), kinds(d)
        with open(d / "events.jsonl", "rb") as reading:         # somebody is in the middle of it
            reading.read(100)
            was, now = event_log.compress(d)
            self.assertEqual(raw[100:], reading.read())
        self.assertEqual([p.name for p in d.glob("events*")], ["events.jsonl.gz"])
        self.assertLess(now * 3, was)
        with event_log.open_log(d, binary=True) as f:
            self.assertEqual(f.read(), raw)
        with event_log.open_log(d) as f:
            self.assertEqual(f.read(), raw.decode())
        self.assertEqual((event_log.log_size(d), kinds(d)), (size, before))
        self.assertIsNone(event_log.compress(d))                # a second time changes nothing

    def test_a_log_that_still_grows_or_a_bad_copy_leaves_the_plain_one(self):
        d = recording(self.d, seconds=4, drive=(1, 3))
        raw = (d / "events.jsonl").read_bytes()
        real = gzip.open

        def grows(path, *a, **k):
            with open(d / "events.jsonl", "ab") as f:
                f.write(b"{}\n")
            return real(path, *a, **k)
        with mock.patch.object(event_log.gzip, "open", grows):
            self.assertIsNone(event_log.compress(d))
        self.assertEqual((d / "events.jsonl").read_bytes(), raw + b"{}\n")
        with mock.patch.object(event_log.gzip, "open", lambda *a, **k: io.BytesIO(b"other")):
            self.assertIsNone(event_log.compress(d))
        with mock.patch.object(event_log.os, "replace", side_effect=OSError), self.assertRaises(OSError):
            event_log.compress(d)
        self.assertEqual([p.name for p in d.glob("events*")], ["events.jsonl"])


class Shelf(unittest.TestCase):
    def test_what_wakes_it_and_what_does_not(self):
        s = Standing()
        calm = dict(active="STOP", mode="WEB_BENCH", hit=0, tilt=0, hit_ms=50, tilt_ms=0, why="released")
        s.notice(calm, 0)
        s.notice(calm, S)
        self.assertEqual(s.until, 0)
        for n, change in enumerate((dict(active="F"), dict(mode="ROAM"), dict(hit=1), dict(tilt=1), dict(hit_ms=60), dict(why="link_timeout")), 1):
            at = n * 100 * S
            s.notice(dict(calm, **change), at)
            self.assertEqual(s.until, at + AFTER, change)
            s.notice(calm, at + S)
        s.notice(dict(calm, tilt=1), 1000 * S)
        s.notice(dict(calm, tilt=1), 2000 * S)                  # it lies on its side for long: not news
        self.assertLess(s.until, 1100 * S)

    def test_only_the_last_seconds_are_held_and_one_is_due_now_and_then(self):
        s = Standing()
        self.assertTrue(s.due(0))
        s.kept = 0
        self.assertFalse(s.due(EVERY - 1))
        self.assertTrue(s.due(EVERY))
        for t in range(0, 20):
            s.hold(t * S, Path(str(t)), b"x")
        self.assertEqual([p.name for p, _ in s.take()], [str(t) for t in range(19 - BACK // S, 20)])
        self.assertEqual(s.take(), [])


class Stretches(Case):
    def of(self, d):
        return {s: p for p in kinds(d) for s in range(p["first"], p["last"] + 1)}

    def test_a_near_miss_is_told_from_a_knock_a_wall_while_standing_and_one_odd_reading(self):
        close = lambda t: 1500 - max(0, 1 - abs(t - 30) / 8) * 1220
        near = [p for p in kinds(recording(self.d, front=close)) if p["kind"] == "near"]
        self.assertEqual({(p["why"], p["mm"]) for p in near}, {("front", 280)})
        self.assertTrue(near[0]["first"] <= 137 and near[-1]["last"] >= 154, near)
        for no, how in enumerate((dict(front=close, knock=30.4), dict(front=lambda t: 200 if t < 8 else 1500),
                                  dict(front=lambda t: 200 if abs(t - 30) < .05 else 1500)), 1):
            self.assertNotIn("near", {p["kind"] for p in kinds(recording(self.d, no=no, **how))}, how)

    def test_a_near_miss_right_before_the_link_is_lost_is_still_one(self):
        d = recording(self.d, drive=(10, 60), front=lambda t: 200 if 57.2 <= t < 57.8 else 1500)
        k = self.of(d)
        self.assertEqual({k[s]["kind"] for s in range(273, 285)}, {"near"})
        self.assertEqual(k[300]["why"], "link_timeout")

    def test_the_list_keeps_what_moves_and_says_why(self):
        some, left = tl.clips(recording(self.d, knock=30))
        self.assertEqual({c["kind"] for c in some}, {"event", "compare", "drive"})
        self.assertIn("碰撞前 3 秒", next(c["reason"] for c in some if c["kind"] == "event"))
        self.assertTrue(all(c["first"] >= 40 and c["last"] <= 262 for c in some))
        for no, (how, why) in enumerate(((dict(moves=False), "stood"), (dict(vbus=1), "usb"),
                                         (dict(spoil=lambda i, im: Image.new("RGB", im.size, (25, 25, 25))), "bad")), 1):
            some, left = tl.clips(recording(self.d, no=no, **how))
            self.assertEqual(some, [], why)
            self.assertGreater(left[why], 100)
        d = recording(self.d, no=9)
        write_kinds(d, exam=True)
        self.assertEqual(tl.clips(d), ([], dict(exam=1)))

    def test_blurred_pictures_are_named_and_sharp_ones_are_not(self):
        spoilt = lambda i, im: im.filter(ImageFilter.GaussianBlur(3)) if i % 25 == 7 else im
        some, _ = tl.clips(recording(self.d, spoil=spoilt))
        bad = {int(s) - 1 for c in some for s, why in c["bad"].items() if why == "blurred"}
        inside = {s - 1 for c in some for s in range(c["first"], c["last"] + 1)}
        self.assertEqual(bad, {i for i in inside if i % 25 == 7})

    def test_the_command_writes_one_list_and_a_page_with_pictures(self):
        first = recording(self.d, day=2, knock=30)
        recording(self.d, day=1)
        page = self.d.parent / "page.html"
        self.run_tool(tl, "--page", page)
        listed = [json.loads(x) for x in (self.d / "training-list.jsonl").read_text().splitlines()]
        self.assertEqual({c["capture"] for c in listed}, {first.name})      # the newest may still be written
        self.assertEqual(listed[0]["kind"], "event")
        self.assertIn(first.name, page.read_text())


class Cleaner(Case):
    def test_the_plan_follows_the_agreed_rules_and_deletes_nothing(self):
        old = recording(self.d, day=40, knock=30, no=1)
        exam = recording(self.d, day=39, no=2)
        labelled = recording(self.d, day=38, no=3)
        (labelled / "labels.json").write_text("{}")
        new = recording(self.d, day=1, no=4)
        (new / "9999.jpg").write_bytes(b"x")                    # no row in the log
        recording(self.d, no=5)                                 # still written
        stand = tidy.sorted_out(new)["stand"]
        room_for = sum(sorted(((s, n) for s, n in stand.items()), reverse=True)[i][1] for i in range(10))
        exams, listed = self.d.parent / "exam.txt", self.d.parent / "list.jsonl"
        exams.write_text(exam.name + "\n")
        files = sorted(self.d.glob("*/*"))
        with mock.patch.object(tidy, "STAND", room_for):
            text = self.run_tool(tidy, "--exam", exams, "--list", listed)
        self.assertIn("什么都没删", text)
        self.assertEqual(sorted(self.d.glob("*/*")), files)
        plan = {(o["capture"], o["kind"]): o["seqs"] for o in map(json.loads, listed.read_text().splitlines())}
        self.assertEqual(set(plan), {(old.name, "stand"), (old.name, "drive"), (new.name, "stand")})
        self.assertEqual(plan[new.name, "stand"], sorted(stand)[:-10])          # the oldest go first
        k = {s: p["kind"] for p in kinds(old) for s in range(p["first"], p["last"] + 1)}
        self.assertFalse([s for s in plan[old.name, "drive"] if k[s] != "drive"])

        # Between the list and the yes somebody chose one of them for an exam.
        write_kinds(new, exam=True)
        self.run_tool(tidy, "--delete", listed)
        gone = set(files) - set(self.d.glob("*/*"))
        self.assertEqual(gone, {old / f"{s}.jpg" for key in (("stand"), ("drive")) for s in plan[old.name, key]})
        self.assertTrue((old / "events.jsonl").exists())

    def test_it_needs_the_exam_list_and_never_follows_a_strange_name(self):
        recording(self.d, day=40, no=1)
        recording(self.d, no=2)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.run_tool(tidy, "--list", self.d.parent / "l")
        outside = self.d.parent / "1.jpg"
        outside.write_bytes(b"x")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(tidy.delete(self.d, [dict(capture="..", kind="stand", seqs=[1])]), (0, 0))
        self.assertTrue(outside.exists())

    def test_finish_does_only_marked_recordings(self):
        mine, other = recording(self.d, day=3, no=1), recording(self.d, day=2, no=2)
        now = recording(self.d, no=3)
        broken = self.d / "broken"
        broken.mkdir()
        for d in (mine, now, broken):
            (d / "TIDY").touch()
        self.run_tool(tidy, "--finish", "--but", now.name)
        self.assertEqual({p.name for p in mine.iterdir() if p.suffix != ".jpg"}, {"events.jsonl.gz", "kinds.json", "training.json"})
        self.assertEqual({p.name for p in other.iterdir() if p.suffix != ".jpg"}, {"events.jsonl"})
        self.assertTrue((now / "events.jsonl").exists() and (now / "TIDY").exists())
        self.assertFalse((broken / "TIDY").exists())
        self.assertIn("已压缩", self.run_tool(tidy))
        self.assertIsNotNone(tl.read_clips(mine))
        (mine / "100.jpg").unlink()
        self.assertIsNone(tl.read_clips(mine))
        tl.write_clips(mine)
        path = mine / "training.json"
        cache = json.loads(path.read_text())
        cache["clips"] = []
        path.write_text(json.dumps(cache))
        self.assertIsNone(tl.read_clips(mine))

    def test_bad_exam_marker_is_never_rewritten_or_cleared(self):
        d = recording(self.d, day=40, seconds=5)
        recording(self.d, seconds=5)
        raw = '{"version":1,"exam":true,"exam":false,"parts":[]}'
        marker = d / "kinds.json"
        marker.write_text(raw)
        (d / "TIDY").touch()
        self.run_tool(tidy, "--finish")
        self.assertEqual(marker.read_text(), raw)
        self.assertFalse((d / "training.json").exists())
        self.assertEqual(tl.clips(d), ([], dict(exam=1)))
        self.assertEqual(tidy.plan(self.d, set())[0], [])
        self.assertEqual(tidy.delete(self.d, [dict(capture=d.name, kind="drive", seqs=[1])]), (0, 0))
        self.assertTrue((d / "1.jpg").exists())


if __name__ == "__main__":
    unittest.main()
