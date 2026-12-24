"""tinyrover_keep: what is deleted, and many ways of trying to make it delete an accepted clip.

On Linux the real descriptor-based Folder runs; elsewhere a path-based stand-in with the same methods.
"""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

import tinyrover_keep as K
import tinyrover_learn as L
import tinyrover_ready as R
import tinyrover_service as T
import tinyrover_station as S

EPOCH, JOB, UI = "0123456789ABCDEF", "a" * 64, "f" * 32
NOW = 1_800_000_000
POSIX = os.name == "posix"


class PathFolder:
    def __init__(self, path, parent=None):
        self.path = Path(parent.path, path) if parent else Path(path)
        if not os.path.lexists(self.path):
            raise FileNotFoundError(path)
        if self.path.is_symlink() or not self.path.is_dir():
            raise OSError("not a folder of this store")

    __enter__ = lambda self: self
    __exit__ = lambda self, *_a: None
    sub = lambda self, name: type(self)(name, self)
    make = lambda self, name: (self.path / name).mkdir(exist_ok=True)
    unlink = lambda self, name: (self.path / name).unlink()
    rmdir = lambda self, name: (self.path / name).rmdir()

    def entries(self):
        return iter([(e.name, e.is_file(follow_symlinks=False)) for e in os.scandir(self.path)])

    def read(self, name, limit=1 << 20):
        path = self.path / name
        if path.is_symlink():
            raise OSError("link")
        data = path.read_bytes()
        if len(data) > limit:
            raise OSError("too large")
        return data

    def move(self, name, target, folder):
        os.rename(self.path / name, target.path / name)
        folder.path = target.path / name


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "tinyrover"
        for d in ("captures", "state/shadow-ready", "models"):
            (self.root / d).mkdir(parents=True)
        self.wall, self.t, self.lines, self.units, self.opened = NOW, 0.0, [], {}, set()
        for p in (patch.object(T, "private_write", side_effect=lambda p, d: Path(p).write_text(json.dumps(d))),
                  patch.dict(K.CAPS, bench=5000, repeat=3000, shadow=3000),
                  patch.object(R, "allocated", side_effect=lambda path: os.lstat(path).st_size),
                  patch.object(K.shutil, "disk_usage", return_value=Mock(free=100 * 10**9))):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(L.CLEANING.clear)
        self.count = 0
        self.keeper = self.make()

    def make(self, **kw):
        keeper = K.Keeper(self.root, store=lambda: self.root, folder=K.Folder if POSIX else PathFolder, run=self.command,
                          now=lambda: self.wall + self.t, mono=lambda: self.t, pause=lambda _s: None,
                          opened=lambda: self.opened, emit=self.lines.append, **kw)
        return keeper

    def command(self, cmd, **kw):
        if "show" in cmd:
            return Mock(stdout=f"ActiveState={self.units.get(cmd[3], 'inactive')}\nMainPID=9\n")
        if "stop" in cmd:
            self.units[cmd[3]] = "inactive"
        return Mock(stdout="")

    def add(self, split="bench", group="bench", days=0.0, size=900, mark="DONE", labels=None, **run):
        """One round of about `size` bytes, `days` old."""
        self.count += 1
        at = int((self.wall - days * 86400) * 10**9) + self.count
        name = f"{at}-{EPOCH}-{self.count}"
        folder = self.root / "captures" / name
        folder.mkdir()
        (folder / "run.json").write_text(json.dumps(dict({"schema": 1, "split": split, "group": group, "created": at + 1000,
                                                          "device": {"device": "Rover-1", "epoch": EPOCH, "session": self.count}}, **run)))
        (folder / "events.jsonl").write_text(json.dumps({"type": "frame", "seq": 5}) + "\n" + "x" * 50)
        (folder / "5.jpg").write_bytes(b"j" * size)
        if mark:
            (folder / mark).touch()
        if labels is not None:
            (folder / "labels.json").write_text(json.dumps(labels) if isinstance(labels, dict) else labels)
        return name

    def book(self, accepted=(), undone=(), repeat=(), shadow=(), **change):
        clip = lambda name, state: {"episode": name, "pass": 1, "slot": 0, "action": "F", "n": 9, "sha": "", "state": state}
        value = dict({"schema": 1, "pass": 1, "jobs_before": 0, "open": 0, "finished": None, "device": "Rover-1", "trying": None,
                      "clips": [clip(n, "saved") for n in accepted] + [clip(n, "undone") for n in undone],
                      "extra": [{"kind": "repeat", "episode": n, "split": "train", "group": "train-a"} for n in repeat]
                      + [{"kind": "shadow", "episode": n, "job": JOB} for n in shadow]}, **change)
        assert L.valid(value)
        L.record_path(self.root).write_text(json.dumps(value))

    def jobs(self, *rows, review=None):
        db = sqlite3.connect(self.root / "state/training.sqlite")
        db.executescript("CREATE TABLE visual_jobs(seq INTEGER PRIMARY KEY, manifest, receipt);"
                         "CREATE TABLE visual_shadow_reviews(seq INTEGER PRIMARY KEY, job);")
        for names, finished in rows:
            db.execute("INSERT INTO visual_jobs(manifest, receipt) VALUES(?,?)",
                       (json.dumps({"records": [{"episode": n} for n in names]}), "{}" if finished else None))
        if review:
            db.execute("INSERT INTO visual_shadow_reviews(job) VALUES(?)", (review,))
        db.commit()
        db.close()

    def here(self):
        return {p.name for p in (self.root / "captures").iterdir() if p.name != K.TRASH}

    def trash(self):
        path = self.root / "captures" / K.TRASH
        return {p.name for p in path.iterdir()} if path.is_dir() else set()

    def steady(self):
        """Enough even running time for ages to count."""
        self.keeper.even()
        self.t += K.STEADY + 1


class Classes(Base):
    def test_idle_rounds_over_the_cap_go_oldest_first(self):
        old = [self.add(days=9 - i) for i in range(9)]
        self.assertFalse(self.keeper.round())
        kept = self.here()
        self.assertEqual(kept, set(old[-len(kept):]))
        self.assertLessEqual(sum(R.run_size(self.root / "captures" / n)[0] for n in kept), K.CAPS["bench"])
        self.assertGreaterEqual(len(kept), 3)
        self.assertEqual(self.trash(), set())
        self.assertIn("bench:", self.lines[-1])
        self.assertLessEqual(len(self.lines[-1]), 200)
        self.assertEqual(self.keeper.round(), False)
        self.assertEqual(self.here(), kept)         # below the cap: nothing more

    def test_the_newest_and_the_open_round_stay_whatever_their_size(self):
        big = self.add(size=9000)
        self.keeper.round()
        self.assertEqual(self.here(), {big})
        still_open = self.add(size=9000, mark=None, days=-0.001)
        ended = self.add(size=9000, mark=None, days=3)      # a station that was stopped leaves no mark
        self.opened = {still_open}
        self.keeper.round()
        self.assertEqual(self.here(), {still_open})
        self.assertNotIn(ended, self.here())

    def test_unsealed_rounds_stay_when_the_station_cannot_be_asked(self):
        names = {self.add(size=9000, mark=None, days=i) for i in range(4)}
        self.opened = None
        self.keeper.round()
        self.assertEqual(self.here(), names)

    def test_repeats_and_undone_clips_go_after_seven_days_or_over_the_cap(self):
        route = dict(split="train", group="train-a")
        old, young, undone = self.add(days=8, **route), self.add(days=6, **route), self.add(days=9, labels={}, **route)
        self.book(repeat=[old, young], undone=[undone])
        self.keeper.round()
        self.assertEqual(self.here(), {old, young, undone})         # the clock is not trusted yet
        self.steady()
        self.keeper.round()
        self.assertEqual(self.here(), {young})
        many = [self.add(days=1 + i / 10, **route) for i in range(5)]
        self.book(repeat=[young, *many])
        self.keeper.round()
        self.assertEqual(self.here(), set(many[:len(self.here())]))
        self.assertLess(len(self.here()), 5)

    def test_shadow_recordings_stay_while_a_test_or_approval_refers_to_them(self):
        route = dict(group=L.SHADOW_GROUP)
        plain, used = self.add(days=40, **route), self.add(days=41, **route)
        self.book(shadow=[used])
        self.jobs(review=JOB)
        self.steady()
        self.keeper.round()
        self.assertEqual(self.here(), {used})
        self.assertNotIn(plain, self.here())

    def test_the_report_has_use_and_passes_left_and_models_are_only_measured(self):
        names = [self.add("train", "train-a", labels={"5": "F"}) for _ in range(9)]
        self.book(accepted=names)
        bundle = self.root / "state/shadow-ready" / JOB
        bundle.mkdir()
        (bundle / "donkey.keras").write_bytes(b"m" * 700)
        self.keeper.round()
        report = json.loads((self.root / "state/keep.json").read_text())
        self.assertEqual((report["use"]["accepted"][0], report["use"]["models"]), (9, [1, 700]))
        self.assertGreater(report["passes"], 0)
        self.assertTrue((bundle / "donkey.keras").exists())
        with patch.dict(K.CAPS, accepted=100):
            self.assertTrue(L.full(self.root))
        self.assertFalse(L.full(self.root))
        self.assertEqual(self.here(), set(names))


class Attacks(Base):
    """An accepted clip stays, whatever else is wrong."""

    def setUp(self):
        super().setUp()
        self.clip = self.add("train", "train-a", days=400, size=9000, labels={"5": "F"})
        self.exam = self.add("eval", "heldout-old", days=400, size=9000, labels={"5": "B"})
        self.extra = self.add(days=0)      # an idle round, so that these are never simply the newest
        self.book(accepted=[self.clip, self.exam])
        self.steady()

    def check(self, *names):
        for _ in range(3):
            self.keeper.round()
            self.t += 600
        self.assertLessEqual({self.clip, self.exam, *names}, self.here() | self.trash())
        for name in (self.clip, self.exam):
            where = self.root / "captures" / (name if name in self.here() else K.TRASH + "/" + name)
            self.assertTrue((where / "5.jpg").exists() and (where / "run.json").exists())

    def rewrite(self, name, **change):
        path = self.root / "captures" / name / "run.json"
        path.write_text(json.dumps(dict(json.loads(path.read_text()), **change)))

    def test_wrong_empty_or_damaged_labels(self):
        path = self.root / "captures" / self.clip / "labels.json"
        for text in ("{}", "{", '{"5": "SKIP"}', "[]", ""):
            path.write_text(text)
            self.check()
        path.unlink()
        self.check()

    def test_the_index_calls_it_a_repeat(self):
        self.book(repeat=[self.clip], accepted=[self.exam])
        self.check()                                    # it still has labels
        self.book(repeat=[self.clip], accepted=[self.clip, self.exam])
        (self.root / "captures" / self.clip / "labels.json").unlink()
        self.check()                                    # named twice: accepted wins

    def test_a_missing_damaged_or_foreign_index(self):
        idle = [self.add(size=9000, days=1 + i) for i in range(3)]
        for text in ("{", "[]", '{"schema": 2}', ""):
            L.record_path(self.root).write_text(text)
            self.check(*idle)                           # nothing at all is deleted
            self.assertIn("skipped:index_unreadable", self.lines[-1])
        L.record_path(self.root).unlink()
        (self.root / "captures" / self.clip / "labels.json").unlink()
        self.check()                                    # only idle rounds can be told without it
        self.assertNotIn(idle[-1], self.here())

    def test_its_own_run_json_says_bench(self):
        self.rewrite(self.clip, split="bench", group="bench")
        self.check()                                    # accepted by the index
        L.record_path(self.root).unlink()
        self.check()                                    # and it has labels

    def test_a_chosen_place_must_be_a_training_place_in_both_records(self):
        clip = lambda name, slot: {"episode": name, "pass": 1, "slot": slot, "action": "F", "n": 9, "sha": "", "state": "discard"}
        self.book(clips=[clip(self.exam, 2), clip(self.clip, 1)])       # a test round; and a route its run.json denies
        self.check()
        self.book(clips=[clip(self.exam, 0), clip(self.clip, 0)])       # the index calls a test round training
        self.keeper = self.make()
        for _ in range(2):
            self.keeper.round()
        self.assertIn(self.exam, self.here())
        self.assertNotIn(self.clip, self.here())                        # this one the owner chose

    def test_a_job_refers_to_a_round_that_looks_deletable(self):
        idle = self.add(size=9000, days=2)
        self.jobs(([idle, self.clip], True))
        self.check(idle)

    def test_a_training_job_or_an_unreadable_database_stops_everything(self):
        idle = self.add(size=9000, days=2)
        (self.root / "state/training.sqlite").write_bytes(b"not a database, long enough to be looked at" * 40)
        self.check(idle)
        self.assertIn("skipped:database_unreadable", self.lines[-1])
        (self.root / "state/training.sqlite").unlink()
        self.jobs(([self.clip], False))
        self.units[S.WATCH_UNIT] = "active"
        self.check(idle)
        self.assertIn("skipped:training", self.lines[-1])
        self.assertEqual(self.units[S.WATCH_UNIT], "active")

    def test_clock_jumps(self):
        fresh = self.add("train", "train-a", days=0)
        self.book(accepted=[self.clip, self.exam], repeat=[fresh])
        self.keeper.round()
        self.wall += 90 * 86400                         # forwards: seven days seem to be over
        self.keeper.round()
        self.assertIn(fresh, self.here())
        self.wall -= 200 * 86400                        # backwards: rounds from the future
        self.check(fresh)
        self.t += K.STEADY + 1
        self.check(fresh)

    def test_moved_and_renamed_folders(self):
        captures = self.root / "captures"
        # the name of a repeat from the same car session: only the creation time tells the two apart
        spare = f"{(self.wall - 30 * 86400) * 10**9}-{EPOCH}-{self.clip.rsplit('-', 1)[1]}"
        L.record_path(self.root).unlink()
        self.book(repeat=[spare], accepted=[self.exam])
        (captures / self.clip / "labels.json").unlink()
        os.rename(captures / self.clip, captures / spare)       # an unlabelled clip under the name of a repeat
        for _ in range(3):
            self.keeper.round()
        self.assertTrue((captures / spare / "5.jpg").exists())
        os.rename(captures / spare, captures / self.clip)
        self.book(accepted=[self.clip, self.exam])
        (captures / K.TRASH).mkdir(exist_ok=True)
        os.rename(captures / self.clip, captures / K.TRASH / self.clip)     # put into the trash by hand
        self.check()
        self.assertIn("stuck=1", self.lines[-1])
        L.record_path(self.root).unlink()
        self.keeper.stuck.clear()                       # as after a Home start
        (captures / K.TRASH / self.clip / "labels.json").write_text('{"5": "F"}')
        self.rewrite(K.TRASH + "/" + self.clip, split="bench", group="bench")
        self.check()                                    # and without the index, for its labels and its route

    def test_links_and_foreign_files_are_left_alone(self):
        captures = self.root / "captures"
        odd = self.add(size=9000, days=5)
        (captures / odd / "notes.txt").write_text("mine")
        nested = self.add(size=9000, days=6)
        (captures / nested / "folder").mkdir()
        (captures / "something-else").mkdir()
        (captures / "broken").write_text("a file")
        self.check(odd, nested, "something-else", "broken")
        try:
            link = f"{(self.wall - 9 * 86400) * 10**9}-{EPOCH}-9"
            os.symlink(captures / self.clip, captures / link, target_is_directory=True)
            inside = self.add(size=9000, days=7)
            (captures / inside / "5.jpg").unlink()
            os.symlink(captures / self.clip / "5.jpg", captures / inside / "5.jpg")
        except OSError:
            return                                      # Windows without the right to make links
        self.check(link)
        self.assertTrue((captures / self.clip / "5.jpg").read_bytes())
        shutil.rmtree(captures / K.TRASH, ignore_errors=True)
        os.symlink(captures / self.clip, captures / K.TRASH, target_is_directory=True)
        self.add(size=9000, days=0.5), self.add(size=9000, days=0.6)
        self.keeper.due = 0
        self.keeper.step()                              # a trash that is a link: the pass fails, nothing is lost
        self.assertTrue((captures / self.clip / "run.json").exists())

    def test_a_full_disk(self):
        idle = self.add(size=9000, days=2)
        with patch.object(T, "private_write", side_effect=OSError("no space left")):
            self.check()                                # the report cannot be written, deleting still works
        self.assertNotIn(idle, self.here())

        class Full(self.keeper.folder):
            def make(self, name):
                raise OSError("no space left")
        other = self.add(size=9000, days=2)
        self.keeper = self.make()
        self.keeper.folder = Full
        self.check(other)

    def test_a_restart_in_the_middle_of_a_delete(self):
        idle = [self.add(size=9000, days=2 + i) for i in range(2)]
        folder = self.keeper.folder
        for after in (1, 2, 3, 4):
            left = [after]

            class Dies(folder):
                def unlink(self, name):
                    if not left[0]:
                        raise KeyboardInterrupt
                    left[0] -= 1
                    super().unlink(name)
            self.keeper = self.make()
            self.keeper.folder = Dies
            with self.assertRaises(KeyboardInterrupt):
                self.keeper.round()
            self.assertFalse(L.CLEANING.is_set())
            for name in self.trash():                   # what is left still says what it is
                self.assertTrue((self.root / "captures" / K.TRASH / name / "run.json").exists() or after == 4)
            self.assertFalse(list(self.root.glob("captures/.trash/DONE")))       # the watcher's */DONE sees nothing
            idle.append(self.add(size=9000, days=1))
        self.keeper = self.make()
        self.check()
        self.assertEqual(self.trash(), set())
        self.assertEqual(self.here() & set(idle), set())

    def test_accepted_while_the_pass_runs(self):
        repeat = [self.add("train", "train-a", days=30 + i) for i in range(2)]
        self.book(accepted=[self.clip, self.exam], repeat=repeat)
        real = self.keeper.remove

        def remove(*args):      # after the first removal the owner's record names the second as accepted
            self.book(accepted=[self.clip, self.exam, repeat[1]], repeat=repeat[:1])
            return real(*args)
        with patch.object(self.keeper, "remove", side_effect=remove):
            self.keeper.round()
        self.assertIn(repeat[1], self.here())
        self.assertNotIn(repeat[0], self.here())

    def test_a_job_that_appears_while_the_pass_runs(self):
        idle = [self.add(size=9000, days=1 + i) for i in range(3)]
        real = self.keeper.remove

        def remove(*args):
            self.jobs(([idle[1]], True))
            self.keeper.remove = real
            return real(*args)
        self.keeper.remove = remove
        self.keeper.round()
        self.assertEqual(self.here() & set(idle), {idle[1]})

    def test_no_store_no_deletion(self):
        idle = self.add(size=9000, days=2)
        self.keeper.store = Mock(side_effect=T.Stop("steamos_home_mount_unsafe"))
        self.check(idle)
        self.assertIn("skipped:no_store", self.lines[-1])


class Work(Base):
    def test_a_foreign_round_does_not_stop_the_watcher_again_and_again(self):
        odd = self.add(size=9000, days=5)
        (self.root / "captures" / odd / "notes.txt").write_text("mine")
        self.add()
        self.keeper.round()
        for _ in range(3):
            self.units[S.WATCH_UNIT] = "active"
            self.keeper.round()
            self.assertEqual(self.units[S.WATCH_UNIT], "active")
        self.assertIn(odd, self.here())
        self.assertIn("stuck=1", self.lines[-1])

    def test_a_pass_is_bounded_and_goes_on(self):
        for i in range(8):
            self.add(size=900, days=i)
        with patch.object(K, "MAX_FILES", 6):
            self.assertTrue(self.keeper.round())
            count = lambda: sum(1 for _ in self.root.glob("captures/**/*.jpg"))
            self.assertGreaterEqual(count(), 6)
            while self.keeper.round():
                pass
        self.assertEqual(self.trash(), set())
        self.assertLess(len(self.here()), 8)
        with patch.object(K, "NEW_ROUNDS", 2):
            self.keeper = self.make()
            self.assertTrue(self.keeper.round())

    def test_many_old_rounds_without_a_mark_are_all_reached(self):
        names = [self.add(days=i, mark=None, size=600) for i in range(12)]
        with patch.object(K, "NEW_ROUNDS", 5):
            passes = 0
            while self.keeper.round():
                passes += 1
                self.assertLess(passes, 9)
        self.assertLess(len(self.here()), len(names))
        self.assertIn(names[0], self.here())

    def test_the_watcher_is_stopped_only_for_a_pass_that_deletes(self):
        self.units[S.WATCH_UNIT] = "active"
        self.add()
        (self.root / "captures" / K.TRASH).mkdir()      # an empty trash is no work
        self.keeper.round()
        self.assertEqual(self.units[S.WATCH_UNIT], "active")
        for i in range(9):
            self.add(days=1 + i)
        held = []
        quiet = self.keeper.quiet_watcher
        self.keeper.quiet_watcher = lambda root: (held.append(L.hold(root)), quiet(root))
        self.keeper.round()
        self.assertEqual((held, self.units[S.WATCH_UNIT]), (["cleaning"], "inactive"))
        self.assertIsNone(L.hold(self.root))

    def test_a_cleanup_over_several_passes_stops_the_watcher_once(self):
        """12/23 (15:55-16:01Z and four times before): a pass stopped at MAX_FILES, the sync started the watcher
        again, the next pass 60 s later stopped it again, and the sync then waited 300 s: active, failed, active."""
        stops = []
        command = self.command
        self.command = lambda cmd, **kw: (stops.append(cmd[3]) if "stop" in cmd else None, command(cmd, **kw))[1]
        self.keeper = self.make()
        self.units[S.WATCH_UNIT] = "active"
        for i in range(8):
            self.add(size=900, days=i)
        passes = 0
        with patch.object(K, "MAX_FILES", 6):
            while self.keeper.round():
                passes += 1
                self.assertEqual(L.hold(self.root), "cleaning")     # the sync does not start it in between
                self.assertLess(passes, 9)
        self.assertGreater(passes, 1)
        self.assertIsNone(L.hold(self.root))                         # the last pass lets it start again
        self.assertEqual(stops, [S.WATCH_UNIT])
        self.assertEqual(S._SHOWN.pop("watch_by", None), "keep")
        self.assertEqual(self.trash(), set())

    def test_a_pass_that_fails_or_is_busy_never_holds_the_watcher_off(self):
        for i in range(8):
            self.add(size=900, days=i)
        with patch.object(K, "MAX_FILES", 6):
            self.assertTrue(self.keeper.round())
            self.assertEqual(L.hold(self.root), "cleaning")
            self.keeper.due = 0.0
            with patch.object(self.keeper, "look", side_effect=OSError("disk")):
                self.keeper.step()
            self.assertIn("failed=OSError", self.lines[-1])
            self.assertIsNone(L.hold(self.root))
            self.assertTrue(self.keeper.round())
            self.units[S.WATCH_UNIT] = "active"
            self.jobs((sorted(self.here())[:1], False))                 # a job trains now: Busy, nothing deleted
            self.keeper.round()
            self.assertIn("skipped:training", self.lines[-1])
            self.assertIsNone(L.hold(self.root))

    def rotator(self, **state):
        (self.root / "state/ui-token").write_text(UI)
        S.evidence_path(self.root).write_text(json.dumps({"pid": 9, "frames": ["a", "b", "c"]}))
        self.units = {S.STATION_UNIT: "active"}
        self.posts = []
        value = dict({"capture": {"split": "bench", "group": "bench"}, "camera": "live", "finishing": False,
                      "frame": {"active": "STOP"}}, **state)
        return self.make(get=lambda *_a: ({}, json.dumps(value).encode()),
                         post=lambda path, ui: (self.posts.append(path), (200, b""))[1])

    def test_the_idle_round_is_sealed_every_ten_minutes_and_never_in_the_way(self):
        keeper = self.rotator()
        self.assertFalse(keeper.rotate())
        self.t += K.ROTATE
        with L.STATION:
            self.assertFalse(keeper.rotate())           # a clip is running
        self.units[L.SHADOW_UNIT] = "active"
        self.assertFalse(keeper.rotate())
        self.units.pop(L.SHADOW_UNIT)
        S.evidence_path(self.root).write_text(json.dumps({"pid": 9, "frames": ["a"]}))
        self.assertFalse(keeper.rotate())               # Stage B still collects its frames
        S.evidence_path(self.root).write_text(json.dumps({"pid": 8, "frames": ["a", "b", "c"]}))
        self.assertFalse(keeper.rotate())
        S.evidence_path(self.root).write_text(json.dumps({"pid": 9, "frames": ["a", "b", "c"]}))
        self.assertEqual(self.posts, [])
        self.assertTrue(keeper.rotate())
        self.assertEqual(self.posts, ["/input?a=FINISH&next_split=bench&next_group=bench"])
        self.assertTrue(L.REQUESTS.fullmatch(self.posts[0]))
        self.assertFalse(keeper.rotate())
        for state in (dict(frame={"active": "F"}), dict(finishing=True), dict(camera="stalled"), dict(capture=None)):
            keeper = self.rotator(**state)
            self.t += K.ROTATE
            self.assertFalse(keeper.rotate())

    def test_a_route_left_open_by_a_restart_is_sealed_at_once(self):
        keeper = self.rotator(capture={"split": "train", "group": "train-a"})
        self.assertTrue(keeper.rotate())

    def test_the_station_s_open_round_comes_from_its_own_descriptors(self):
        unit = lambda: {"ActiveState": "inactive"}
        self.assertEqual(K.open_rounds(unit=unit), set())
        self.assertIsNone(K.open_rounds(unit=lambda: {}))
        self.assertIsNone(K.open_rounds(unit=lambda: {"ActiveState": "active", "MainPID": "9"}, proc=self.root))
        fd = self.root / "9/fd"
        fd.mkdir(parents=True)
        (fd / "3").touch(), (fd / "4").touch()
        with patch.object(K.os, "readlink", side_effect=["/store/captures/round-1/events.jsonl", "/dev/null"], create=True):
            self.assertEqual(K.open_rounds(unit=lambda: {"ActiveState": "active", "MainPID": "9"}, proc=self.root), {"round-1"})

    def test_a_rotated_round_is_measured_by_its_own_frames(self):
        name = self.add()
        folder = self.root / "captures" / name
        (folder / "events.jsonl").write_text("".join(json.dumps({"type": "frame", "seq": n}) + "\n" for n in range(50001, 50004)))
        for n in range(50001, 50004):
            (folder / f"{n}.jpg").write_bytes(b"j" * 100)
        size, frames, _end = R.run_size(folder)
        self.assertEqual(frames, 3)
        self.assertLess(size, 100_000)


if __name__ == "__main__":
    unittest.main()
