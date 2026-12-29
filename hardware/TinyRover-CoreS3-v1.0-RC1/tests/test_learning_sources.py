"""Generated JPEGs and recording metadata. Exercises the real offline consumers."""
import json
import gzip
from unittest.mock import patch

import experience as X
import eye_learn
import pack_old_runs as P
import test_way as T
import way_exam as E
import way_model as W


def make(root, number=0, place="A", way="FL"):
    folder = T.floor(T.record(root, T.drive(way, True), number), number)
    log = folder / "events.jsonl"
    events = list(map(json.loads, log.read_text().splitlines()))
    events[0]["place"] = place
    events.insert(1, dict(type="roam_start", gesture=1, logged_ns=3*T.S+1))
    events.insert(2, dict(type="pad_status", mode="WEB_BENCH", active="STOP", logged_ns=3*T.S+2))
    events.append(dict(type="floor_context", floor=False, logged_ns=16*T.S))
    events.append(dict(type="roam_end", gesture=1, why="ended", logged_ns=16*T.S+1))
    write(folder, events)
    return folder, events


def write(folder, events):
    (folder / "events.jsonl").write_text("".join(json.dumps(r)+"\n" for r in events))


class Sources(T.Case):
    def test_pack_to_night_and_repeated_unpack(self):
        folder, _ = make(self.caps)
        tar, first, other = self.d / "drives.tar", self.d / "first", self.d / "other"
        P.pack(self.caps, tar)
        self.assertGreater(P.unpack(tar, first), 0)
        file = first/folder.name/"events.jsonl.gz"
        file.write_bytes(gzip.compress(gzip.decompress(file.read_bytes()), 1, mtime=1))
        self.assertEqual(P.unpack(tar, first), 0)
        for root in (self.caps, first):
            self.assertEqual(E.lesson(None, [root], self.out)["answers"], 1)
            self.assertEqual(len(list(X.closed_roams(root/folder.name))), 1)
        (folder / "kinds.json").write_text(json.dumps(dict(version=1, exam=True, parts=[])))
        second = self.d / "reserved.tar"
        P.pack(self.caps, second)
        P.unpack(second, other)
        self.assertEqual(E.lesson(None, [other], self.out)["answers"], 0)
        with self.assertRaises(ValueError):
            P.unpack(second, first)

    def test_unverified_is_analysis_only(self):
        T.record(self.caps, T.drive("FL", True))
        tar, to = self.d / "old.tar", self.d / "unpacked"
        P.pack(self.caps, tar)
        P.unpack(tar, to)
        self.assertEqual(E.lesson(None, [to], self.out)["answers"], 0)
        n = json.loads((self.out/"count.json").read_text())
        self.assertEqual((n["unverified"], n["broken"]), (1, 0))
        self.assertTrue(X.C.collect([to], self.out)[0])

    def test_equal_picture_different_way_kept_in_one_fold(self):
        one, _ = make(self.caps)
        other, records = make(self.caps, 1, way="FR")
        photo = (one/"19.jpg").read_bytes()
        (other/"19.jpg").write_bytes(photo)
        next(e for e in records if e.get("seq") == 19)["sha256"] = X.hashlib.sha256(photo).hexdigest()
        write(other, records)
        ways = X.C.usable(X.index([self.caps], self.out)[1])
        self.assertEqual([w["way"] for w in ways], ["FL", "FR"])
        self.assertEqual(len({w["g"] for w in ways}), 1)

    def test_plug_after_stopping_and_during_motion(self):
        folder, events = make(self.caps)
        events = events[:-2]
        plug = dict(events[-1], seq=900, vbus=1)
        write(folder, events + [plug])
        self.assertEqual(X.collect(self.caps, self.out)["direction"], 1)
        self.assertEqual(list(X.closed_roams(folder)), [])
        write(folder, [dict(e, vbus=1) if e.get("seq") == 40 else e for e in events])
        self.assertFalse(any(X.collect(self.caps, self.out).values()))

    def test_same_roam_to_eyes_and_independent_direction_exam(self):
        d, events = make(self.caps)
        make(self.caps, 1, place="F")
        held, _ = make(self.caps, 2, place="N")
        self.assertEqual(E.lesson(None, [self.caps], self.out)["answers"], 2)
        self.assertEqual(list(X.closed_roams(held)), [])
        (ctx, rows), = X.closed_roams(d)
        self.assertEqual(ctx["place"], "A")
        with patch.object(eye_learn, "open_log", side_effect=AssertionError), patch.object(eye_learn, "read", side_effect=AssertionError):
            self.assertTrue(eye_learn.pictures(d, rows))
            self.assertFalse(eye_learn.pictures(d, []))
        import numpy as np
        import test_eye_learn as eye_tests
        work = self.d/"eyes"
        work.mkdir()
        np.savez(work/"basis.npz", **eye_tests.BASIS)
        with patch.object(eye_learn, "pictures", side_effect=AssertionError):
            eye_learn.gather(None, work, [d], selected={d.name: []})
            with np.load(work/"seen"/(d.name+".npz")) as result:
                self.assertEqual(len(result["mm"]), 0)
        batches, _ = W.nightly(self.caps, dict(train=None, seen=[], held=[]))
        self.assertEqual([len(b) for b in batches], [1, 1, 1])
        self.assertEqual(batches[2][0]["capture"], held.name)
        for change in [dict(why="page_gone"), dict(gesture=2), dict(logged_ns=0)]:
            write(d, events[:-1] + [dict(events[-1], **change)])
            self.assertEqual(list(X.closed_roams(d)), [])
        write(d, events)
        (d/"EXPERIENCE_CLOSED").unlink()
        self.assertEqual(list(X.closed_roams(d)), [])


    def test_later_old_places_do_not_hide_the_next_batch(self):
        row = lambda t, p: dict(wall=t, ms=900, capture=str(t), place=p, good=1, way="F")
        old = [row(1000, "A"), row(5000, "A")]
        recent = [row(900, "F"), row(1600, "F"), row(9000, "F")]
        exam = [row(1500, "N"), row(2500, "N")]
        with patch.object(W.C, "LEAST", 1), patch.object(W.C, "count", return_value={"enough": True}), patch.object(E, "ORDER", ("F",)):
            batches = W.chronological([old, recent, exam], dict(train=None))
            self.assertEqual([[r["wall"] for r in b] for b in batches], [[1000], [1600], [2500]])

    def test_short_night_does_not_load_photos(self):
        make(self.caps)
        (self.d/"depth.onnx").write_bytes(b"placeholder")
        with patch.object(X.training_list, "Pictures", side_effect=AssertionError):
            self.assertEqual(W.revise(self.out, self.d, night=self.caps), {"status":"short"})

    def test_interrupted_install_retries_the_same_archive(self):
        from pathlib import Path
        d, _ = make(self.caps)
        archive, dest = self.d/"run.tar", self.d/"old"
        P.pack(self.caps, archive)
        with patch.object(Path, "rename", side_effect=InterruptedError) as attempt:
            with self.assertRaises(InterruptedError):
                P.unpack(archive, dest)
            self.assertEqual(attempt.call_args.args[0], dest/d.name)
        self.assertFalse((dest/d.name).exists())
        self.assertGreater(P.unpack(archive, dest), 1)
        self.assertEqual(P.unpack(archive, dest), 0)
        self.assertEqual(E.lesson(None, [dest], self.out)["answers"], 1)

    def test_unclear_early_depth_is_replaced_and_never_refit(self):
        for i, place in enumerate("AAFN"):
            make(self.caps, i, place=place)
        state = dict(train=None, seen=[], held=[])
        batches, _ = W.nightly(self.caps, state)
        original = E.describe
        calls = []
        def first_unclear(*args):
            calls.append(1)
            return None if len(calls) == 1 else original(*args)
        with patch.object(W.C, "LEAST", 1), patch.object(W.C, "count", return_value={"enough": True}), patch.object(E, "describe", first_unclear):
            old, more, exam = W.chronological(batches, state, T.Whole.Eyes().look)
            self.assertEqual([r["capture"] for r in old], [batches[0][1]["capture"]])
            self.assertEqual(len(W.features(old+more+exam, T.Whole.Eyes().look)["y"]), 3)
            self.assertEqual(len(calls), 4)
            with self.assertRaisesRegex(ValueError, "short"):
                W.partition([old, more, exam], dict(state, until=0, answers=0))
        with patch.object(E, "describe", return_value=None):
            with self.assertRaisesRegex(ValueError, "short"):
                W.chronological(batches, state, T.Whole.Eyes().look)
        sample = batches[0][0]
        (sample["folder"]/f"{sample['seq']}.jpg").write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "invalid"):
            W.chronological(batches, state, T.Whole.Eyes().look)
