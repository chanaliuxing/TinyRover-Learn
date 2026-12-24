"""tinyrover_learn: hand-pushed clips against a fake station that seals, labels and drops like the pinned one.

No unit, socket (but the shadow relay's loopback one) or real station; time is the fake station's own.
tools/tinyrover_record_loop.py runs the same page logic against the pinned station, queue and shadow client.
"""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import tinyrover_learn as L
import tinyrover_pipeline as P
import tinyrover_service as T
import tinyrover_station as S

EPOCH, UI = "0123456789ABCDEF", "f" * 32
JOB, JOB2 = "a" * 64, "b" * 64


def plain_write(path, data):
    Path(path).write_text(json.dumps(data))


class FakeStation:
    """The pinned station's console and capture folders, at about nine frames a second of fake time."""

    def __init__(self, root):
        self.root, self.t, self.wall = root, 100.0, 1_800_000_000
        self.session, self.seq, self.count = 7, 0, 0
        self.telemetry = dict(front=800, rear=900, sonar=-1, hit=0, tilt=0, imu_ok=1, why="ready", active="STOP",
                              fresh="fresh", imu_drop=0, silent=())
        self.device, self.linked, self.next_frame, self.cut, self.next, self.completed = "Rover-1", True, 0.0, 0, None, None
        self.at = {}            # {time: function(self)} things that happen while the owner waits
        self.posts, self.refuse_labels = [], False
        self.open("bench", "bench")

    def open(self, split, group):
        self.count += 1
        self.capture = {"split": split, "group": group}
        self.dir = self.root / "captures" / f"{int((self.wall + self.t) * 10**9) + self.count}-{EPOCH}-{self.session}"
        self.dir.mkdir()
        plain_write(self.dir / "run.json", {"schema": 1, "created": int(self.dir.name.split("-")[0]), "split": split, "group": group, "device": {
            "device": self.device, "epoch": EPOCH, "session": self.session}})
        context = self.root / "state/capture-context.json"
        if context.exists():
            shutil.copyfile(context, self.dir / "context.json")
        self.events, self.frame, self.newest = [], None, 0

    def close(self, word):
        (self.dir / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in self.events))
        (self.dir / word).touch()

    def drop(self):
        self.close("DISCONNECTED")
        self.linked, self.capture, self.frame, self.newest, self.cut = False, None, None, 0, 0

    def relink(self):
        self.linked, self.session, self.seq = True, self.session + 1, 0
        self.open("bench", "bench")

    def sleep(self, seconds):
        for _ in range(max(1, round(seconds / 0.05))):
            self.t = round(self.t + 0.05, 2)
            for when in [w for w in self.at if w <= self.t]:
                self.at.pop(when)(self)
            if self.linked and self.t >= self.next_frame:
                self.next_frame = self.t + 0.11
                self.seq += 1
                ms, have = int(self.t * 1000), self.telemetry
                self.frame = dict(type="frame", epoch=EPOCH, session=self.session, seq=self.seq, ms=ms, gap=0,
                                  capture_us=ms * 1000, mode="WEB_BENCH", imu=[[ms, 0, 0, 1, 0, 0, 0]],
                                  **{k: v for k, v in have.items() if k not in ("front", "rear", "sonar", "silent")},
                                  **{k: [have[k], ms - (5000 if k in have["silent"] else 20)] for k in ("front", "rear", "sonar")})
                self.newest = self.seq
                self.events.append(dict(self.frame))
                if self.cut and self.t >= self.cut:
                    self.events.append({"type": "capture_end"})
                    self.close("DONE")
                    self.completed, self.cut = self.dir.name, 0
                    self.open(*self.next)

    def get(self, path, ui, timeout=3):
        if ui != UI:
            raise OSError("403")
        return {}, json.dumps({"capture": self.capture, "completed_capture": self.completed, "finishing": bool(self.cut),
                               "camera": "live" if self.newest else "waiting", "seq": self.newest,
                               # as the pinned /state: a frame looks older than it was when it arrived
                               "frame": dict(self.frame, fresh="expired") if self.frame else {}}).encode()

    def post(self, path, ui, body=b"", timeout=5):
        assert L.REQUESTS.fullmatch(path), path
        self.posts.append(path)
        if path.startswith("/input"):
            if not self.linked:
                return 409, b""
            part = dict(x.split("=") for x in path.partition("?")[2].split("&"))
            self.cut, self.next = self.t + 1.1, (part["next_split"], part["next_group"])
            return 200, b"ok"
        folder = self.root / "captures" / path.split("/")[2]
        split = json.loads((folder / "run.json").read_text())["split"]
        if self.refuse_labels or split == "bench" or not (folder / "DONE").exists():
            return 403, b""
        have = T.read_json(folder / "labels.json") or {}
        asked = json.loads(body)
        if asked["revision"] != L.digest(T.canon(have)):
            return 409, b""
        (folder / "labels.json").write_bytes(T.canon(asked["labels"]))
        return 200, b"{}"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "tinyrover"
        for d in ("state/shadow-ready", "tmp", "captures", "logs"):
            (self.root / d).mkdir(parents=True)
        (self.root / "state/ui-token").write_text(UI)
        self.units, self.calls = {}, []
        # The Deck's own check of a candidate has its tests in test_tinyrover_pipeline; here the fake reports pass it.
        for p in (patch.object(T, "private_write", side_effect=plain_write), patch("builtins.print"),
                  patch.object(P, "verdict", return_value={"ok": True, "why": "pass"})):
            p.start()
            self.addCleanup(p.stop)
        S._READY.pop("watch", None), S._READY.pop("reason", None)
        self.station = FakeStation(self.root)
        self.learner = self.make()
        self.station_restarts()

    def make(self):
        s = self.station
        return L.Learner(self.root, store=lambda: self.root, get=s.get, post=s.post, run=self.run_command,
                         now=lambda: s.wall + s.t, mono=lambda: s.t, sleep=s.sleep, talking=lambda: self.talk, threads=False)

    talk = False

    def run_command(self, cmd, **kw):
        self.calls.append([str(x) for x in cmd])
        out = ""
        if "show" in cmd:
            out = f"ActiveState={'active' if self.units.get(cmd[3]) else 'inactive'}\n"
        elif "stop" in cmd:
            self.units[cmd[3]] = False
        return Mock(stdout=out, returncode=0)

    def station_restarts(self):
        context = self.root / "state/capture-context.json"
        plain_write(self.root / "state/station.json", {"argv": ["station.py", *(["--capture-context", str(context)] if context.exists() else [])]})

    def do(self, name, *args):
        self.learner.command(name, *args)
        self.learner.refresh()
        return self.learner.last

    def begin(self):
        self.assertEqual(self.do("begin"), (True, None, "begun"))
        self.station_restarts()
        self.station.drop()
        self.station.relink()
        self.station.sleep(1)

    def book(self):
        return json.loads(L.record_path(self.root).read_text())

    def labelled(self):
        return {p.parent.name: json.loads(p.read_text()) for p in self.root.glob("captures/*/labels.json")}

    def route(self):
        for action in L.ACTIONS:
            self.assertEqual(self.do("record", action), (True, action, "saved"))

    def ledger(self, *jobs, review=None):
        """The queue's tables with finished jobs: [(id, decision)]."""
        db = sqlite3.connect(self.root / "state/training.sqlite")
        db.executescript("DROP TABLE IF EXISTS visual_jobs; DROP TABLE IF EXISTS visual_artifacts;"
                         "DROP TABLE IF EXISTS visual_shadow_reviews;"
                         "CREATE TABLE visual_jobs(seq INTEGER PRIMARY KEY, id, manifest, receipt);"
                         "CREATE TABLE visual_artifacts(job, name, sha256, body);"
                         "CREATE TABLE visual_shadow_reviews(seq INTEGER PRIMARY KEY, job);")
        score = lambda n: {"correct": n, "n": 27}
        for job, decision in jobs:
            db.execute("INSERT INTO visual_jobs(id, manifest, receipt) VALUES(?,?,?)",
                       (job, '{"records": []}', json.dumps({"decision": decision})))
            table = {"donkey_cnn": score(20), "softmax": score(9), "apriltag_rule": score(3)}
            db.execute("INSERT INTO visual_artifacts VALUES(?,?,?,?)", (job, "report.json", "", json.dumps(
                {"by_route": {"old": table, "new": table}, "results": {"donkey_cnn": {"missed_stop": 0}}})))
        if review:
            db.execute("INSERT INTO visual_shadow_reviews(job) VALUES(?)", (review,))
        db.commit()
        db.close()


class Recording(Base):
    def test_first_start_writes_the_context_once_and_waits_for_the_station_to_carry_it(self):
        self.do("begin")
        path = self.root / "state/capture-context.json"
        self.assertEqual(json.loads(path.read_text()), L.CONTEXT)
        self.assertEqual(self.learner.view["link"], "context_wait")
        self.assertEqual(self.do("record", "F"), (False, "F", "context_wait"))
        self.assertEqual(self.labelled(), {})
        self.station_restarts()
        self.station.drop(), self.station.relink(), self.station.sleep(1)
        self.assertEqual(self.do("record", "F"), (True, "F", "saved"))
        path.write_text(json.dumps(dict(L.CONTEXT, task="other")))      # never written again, whatever it says
        self.do("begin")
        self.assertEqual(json.loads(path.read_text())["task"], "other")

    def test_a_clip_is_one_sealed_round_labelled_only_inside_the_push(self):
        self.begin()
        self.assertEqual(self.do("record", "BL"), (True, "BL", "saved"))
        (name, labels), = self.labelled().items()
        self.assertEqual(set(labels.values()), {"BL"})
        self.assertGreaterEqual(len(labels), L.MIN_USABLE)
        run = json.loads((self.root / "captures" / name / "run.json").read_text())
        self.assertEqual((run["split"], run["group"]), ("train", "train-a"))
        events = [json.loads(x) for x in (self.root / "captures" / name / "events.jsonl").read_text().splitlines()]
        frames = [e for e in events if e["type"] == "frame"]
        times = [f["capture_us"] / 1e6 for f in frames if str(f["seq"]) in labels]
        self.assertLessEqual(max(times) - min(times), L.PUSH)
        self.assertGreater(min(times) - frames[0]["capture_us"] / 1e6, 0.3)     # the lead-in is not labelled
        self.assertTrue(all(b - a > 0.299 for a, b in zip(times, times[1:])))
        self.assertEqual(self.station.capture["split"], "bench")                # and the station is back on bench
        self.assertEqual({p.split("?")[0].split("/")[1] for p in self.station.posts}, {"input", "review"})
        self.assertEqual(self.learner.view["done"], ["BL"])

    def test_distance_is_checked_before_and_after_with_the_reason(self):
        self.begin()
        have = self.station.telemetry
        for change, action, why in ((dict(front=200), "F", "front_close"), (dict(front=-1), "FL", "front_no_echo"),
                                    (dict(silent=("front",)), "FR", "front_silent"), (dict(sonar=200), "F", "sonar_close"),
                                    (dict(rear=250), "B", "rear_close"), (dict(rear=-1), "BL", "rear_no_echo"),
                                    (dict(silent=("rear",)), "BR", "rear_silent"), (dict(tilt=1), "L", "tilt")):
            with self.subTest(why=why):
                self.station.telemetry = dict(have, **change)
                self.station.sleep(1)
                self.assertEqual(self.do("record", action), (False, action, why))
                self.assertEqual(self.learner.view["blocked"][action], why)
        self.station.telemetry = dict(have, front=-1, rear=-1)
        self.station.sleep(1)
        self.assertEqual(self.do("record", "STOP"), (True, "STOP", "saved"))    # needs no distance
        self.station.telemetry = dict(have)
        self.station.sleep(1)
        self.station.at[self.station.t + 2.5] = lambda s: s.telemetry.update(rear=-1)
        self.assertEqual(self.do("record", "B"), (False, "B", "rear_no_echo"))  # lost during the push
        self.assertEqual(len(self.labelled()), 1)

    def test_a_poor_recording_is_not_labelled(self):
        self.begin()
        for change, why in ((dict(fresh="expired"), "stale"), (dict(hit=1), "impact"), (dict(imu_drop=2), "imu_lost"),
                            (dict(active="F"), "car_button")):
            with self.subTest(why=why):
                good = dict(self.station.telemetry)
                self.station.at[self.station.t + 2.2] = lambda s, c=change: s.telemetry.update(c)
                self.assertEqual(self.do("record", "F"), (False, "F", why))
                self.station.telemetry = good
                self.station.sleep(1)
        self.assertEqual(self.labelled(), {})
        self.assertEqual(self.learner.view["done"], [])

    def test_a_dropped_link_costs_only_that_clip(self):
        self.begin()
        self.do("record", "F")
        self.station.at[self.station.t + 3.5] = FakeStation.drop
        self.assertEqual(self.do("record", "L"), (False, "L", "link"))
        self.assertEqual(self.learner.view["link"], "link")
        lost, = self.book()["extra"]
        self.assertEqual((lost["kind"], lost["group"], lost["episode"] in self.labelled()), ("repeat", "train-a", False))
        self.station.relink()
        self.station.sleep(1)
        self.assertEqual(self.learner.view["done"], ["F"])
        self.assertEqual(self.do("record", "L"), (True, "L", "saved"))
        # a drop and reconnect within one poll gives the same split only on bench: another session is refused too
        self.station.at[self.station.t + 3.5] = lambda s: (s.drop(), s.relink())
        self.assertEqual(self.do("record", "R"), (False, "R", "link"))
        self.assertEqual(len(self.labelled()), 2)

    def test_talk_is_named(self):
        self.begin()
        (self.root / "state/ui-token").unlink()
        self.talk = True
        self.assertEqual(self.do("record", "F"), (False, "F", "talk"))

    def test_a_round_the_station_did_not_seal_for_this_route_is_refused(self):
        self.begin()
        self.do("record", "F")
        name, = self.labelled()
        folder, identity = self.root / "captures" / name, (EPOCH, self.station.session)
        check = lambda **k: L.sealed_round(self.root, k.get("name", name), "train", k.get("group", "train-a"),
                                           k.get("identity", identity), k.get("context", L.CONTEXT))
        self.assertEqual(check()[1], "Rover-1")
        for change, why in ((dict(group="train-b"), "seal"), (dict(identity=(EPOCH, 99)), "seal"), (dict(name="../x"), "seal"),
                            (dict(context=dict(L.CONTEXT, task="x")), "context")):
            with self.subTest(change=change), self.assertRaises(L.Repeat) as got:
                check(**change)
            self.assertEqual(got.exception.args[0], why)
        (folder / "DONE").unlink()
        with self.assertRaises(L.Repeat):
            check()

    def test_another_car_is_refused_before_its_scope_mixes(self):
        self.begin()
        self.do("record", "F")
        self.station.drop()
        self.station.device = "Rover-2"
        self.station.relink()
        self.station.sleep(1)
        self.assertEqual(self.do("record", "B"), (False, "B", "other_car"))
        self.assertEqual(len(self.labelled()), 1)

    def test_undo_empties_the_labels_and_keeps_the_recording(self):
        self.begin()
        self.do("record", "F")
        self.do("record", "B")
        folders = sorted(p.name for p in (self.root / "captures").iterdir())
        self.assertEqual(self.do("undo"), (True, None, "undone"))
        self.assertEqual(self.learner.view["done"], ["F"])
        self.assertEqual(sorted(map(len, self.labelled().values()))[0], 0)
        self.assertEqual(sorted(p.name for p in (self.root / "captures").iterdir()), folders)
        self.do("undo")
        self.assertEqual(self.do("undo"), (False, None, "busy"))
        self.assertEqual(self.learner.view["done"], [])

    def test_progress_and_half_made_changes_survive_a_restart(self):
        self.begin()
        self.do("record", "F")
        self.do("record", "B")
        book = self.book()
        book["clips"][0]["state"] = "undoing"       # stopped before its labels were emptied
        book["clips"][1]["state"] = "saving"        # stopped after its labels were written
        book["clips"].append(dict(book["clips"][1], episode=f"1-{EPOCH}-1", action="L"))   # before they were
        plain_write(L.record_path(self.root), book)
        self.learner = self.make()
        self.learner.refresh()
        self.assertEqual(self.learner.view["done"], ["B", "F"])
        self.assertEqual([c["state"] for c in self.book()["clips"]], ["saved", "saved"])
        self.assertTrue(self.learner.view["open"])

    def test_labels_the_station_refuses_leave_nothing_behind(self):
        self.begin()
        self.station.refuse_labels = True
        self.assertEqual(self.do("record", "F"), (False, "F", "seal"))
        self.assertEqual((self.book()["clips"], self.labelled()), ([], {}))

    def test_a_round_left_by_a_restart_in_the_push_is_named_as_a_repeat(self):
        self.begin()
        with patch.object(self.learner, "clip_round", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.learner.do_record("F")
        self.station.open("train", "train-a")
        name = self.station.dir.name
        self.learner = self.make()
        self.learner.refresh()
        self.assertEqual([e["episode"] for e in self.book()["extra"]], [name])
        self.assertIsNone(self.book()["trying"])

    def test_no_new_clip_when_the_kept_ones_are_full(self):
        self.begin()
        plain_write(self.root / "state/keep.json", {"use": {"accepted": [900, 5_000_000_000]}, "passes": 0})
        self.assertEqual(self.do("record", "F"), (False, "F", "full"))
        self.assertEqual(self.do("begin"), (False, None, "full"))

    def test_an_unreadable_record_is_never_started_over(self):
        L.record_path(self.root).write_text("{")
        self.learner.refresh()
        self.assertEqual(self.learner.view, {"phase": "unavailable", "why": "record_state_invalid"})
        self.assertEqual(self.do("begin"), (False, None, "record_state_invalid"))
        self.assertEqual(L.record_path(self.root).read_text(), "{")
        self.assertEqual(L.hold(self.root), "record_state_invalid")


class Passes(Base):
    def finish_pass(self, routes=4):
        for i in range(routes):
            if i:
                self.assertFalse(self.learner.view["open"])
                self.assertEqual(self.do("begin"), (True, None, "begun"))
            self.route()

    def test_the_watcher_waits_until_all_four_routes_are_complete(self):
        self.assertIsNone(L.hold(self.root))
        self.units[S.WATCH_UNIT] = True
        self.begin()
        self.assertFalse(self.units[S.WATCH_UNIT])          # one that ran is stopped
        self.finish_pass()
        clock = self.learner.now
        self.assertEqual(L.hold(self.root, clock), "recording_undo")
        self.assertEqual((self.learner.view["phase"], self.learner.view["why"], self.learner.view["undo"]),
                         ("training", "undo", True))
        self.do("undo")
        self.assertEqual(L.hold(self.root, clock), "recording")
        self.assertEqual((self.learner.view["phase"], self.learner.view["slot"], self.learner.view["open"]), ("record", 3, True))
        self.do("record", "BR")
        self.station.sleep(L.GRACE + 1)
        self.assertIsNone(L.hold(self.root, clock))
        self.assertEqual(self.do("undo"), (False, None, "busy"))
        groups = {json.loads((self.root / "captures" / n / "run.json").read_text())["group"] for n, x in self.labelled().items() if x}
        self.assertEqual(groups, {"train-a", "train-b", "heldout-old", "heldout-new"})
        S._READY["watch"] = "external_power_required"
        self.learner.refresh()
        self.assertEqual(self.learner.view["why"], "power")

    def test_result_shadow_approve_roll_back_and_another_pass(self):
        self.ledger((JOB2, "no_improvement"))               # an older result is not this pass's
        self.begin()
        self.finish_pass()
        self.station.sleep(L.GRACE + 1)
        self.learner.refresh()
        self.assertEqual(self.learner.view["phase"], "training")
        self.ledger((JOB2, "no_improvement"), (JOB, "improved"))
        self.learner.ledger_at = 0
        self.learner.refresh()
        self.assertEqual((self.learner.view["phase"], self.learner.view["ready"]), ("result", None))    # not staged yet
        self.assertEqual(self.learner.view["last"]["new"], {"now": 20, "n": 27, "best": 9})
        (self.root / "state/shadow-ready" / JOB).mkdir()
        self.assertEqual(self.do("approve", JOB), (False, None, "busy"))        # no shadow run yet
        S._READY["launch"] = (Path(__file__), "c" * 64)
        self.addCleanup(S._READY.pop, "launch", None)
        with patch.object(S, "runtime_gate", return_value=None), patch.object(L, "relay") as relay:
            self.assertEqual(self.do("shadow"), (True, None, "shadow"))
            relay.assert_called_once()
        shadow = [e for e in self.book()["extra"] if e["kind"] == "shadow"]     # the unit "ended" at once here
        self.assertEqual([e["job"] for e in shadow], [JOB])
        self.assertEqual(json.loads((self.root / "captures" / shadow[0]["episode"] / "run.json").read_text())["group"], "shadow")
        self.assertEqual(self.station.capture, {"split": "bench", "group": "bench"})
        started = next(c for c in self.calls if c[0].endswith("systemd-run"))
        for part in ("PrivateNetwork=yes", "NoNewPrivileges=yes", f"RuntimeMaxSec={L.SHADOW_SECONDS + 180}"):
            self.assertIn(part, started)
        self.assertEqual(started[-4:-1], ["--tinyrover", "shadow", "c" * 64])
        log = L.shadow_log(self.root, json.loads((self.root / "state/shadow.json").read_text()))
        rows = [{"status": "started", "job": JOB}, {"status": "summary", "job": JOB, "predictions": 9, "stalls": 1,
                                                    "recoveries": 0, "stream_stalled_at_end": True,
                                                    "inference_p95_ms": 40.0, "frame_age_upper_p95_ms": 100.0}]
        log.write_text("\n".join(map(json.dumps, rows)))
        self.assertEqual(self.do("approve", JOB), (False, None, "busy"))        # the picture was lost: not clean
        rows[1].update(recoveries=1, stream_stalled_at_end=False)
        log.write_text("\n".join(map(json.dumps, rows)))
        self.learner.refresh()
        self.assertEqual(self.learner.view["shadow"]["state"], "clean")
        asked = []

        def queue(root, *args):
            asked.append(args[0])
            self.ledger((JOB2, "no_improvement"), (JOB, "improved"), review=JOB if args[0] == "approve-shadow" else None)
        with patch.object(self.learner, "ask_queue", side_effect=queue):
            self.assertEqual(self.do("approve", JOB), (True, None, "approved"))
            self.assertEqual(self.learner.view["review"], JOB)
            self.assertEqual(self.do("rollback", JOB2), (False, None, "busy"))
            self.assertEqual(self.do("rollback", JOB), (True, None, "rolled_back"))
        self.assertEqual(asked, ["approve-shadow", "rollback-shadow"])
        self.assertFalse((self.root / "models").exists())                       # nothing for the station to drive with
        self.assertEqual(self.do("again"), (True, None, "again"))
        self.assertEqual((self.learner.view["phase"], self.learner.view["number"], self.learner.view["slots"]), ("record", 2, 2))
        self.assertEqual(L.hold(self.root), "recording")
        self.do("begin")
        self.finish_pass(2)
        self.assertEqual(self.learner.view["phase"], "training")                # the old result is not shown again

    def test_the_owner_deletes_a_training_place_but_never_the_test_set(self):
        import tinyrover_keep as K
        from test_tinyrover_keep import PathFolder
        self.begin()
        self.route()
        self.assertEqual(self.do("delete", (1, 0)), (False, None, "unfinished"))
        for _ in range(3):
            self.do("begin")
            self.route()
        self.station.sleep(L.GRACE + 1)
        self.assertEqual(self.do("delete", (1, 0)), (False, None, "two_stay"))      # the queue needs two
        self.ledger((JOB, "improved"))
        self.learner.ledger_at = 0
        self.do("again"), self.do("begin")
        self.route()
        self.assertEqual(self.do("delete", (2, 0)), (False, None, "unfinished"))
        self.do("begin")
        self.route()
        self.station.sleep(L.GRACE + 1)
        clips = {(c["pass"], c["slot"], c["episode"]) for c in self.book()["clips"]}
        first = {name for number, slot, name in clips if (number, slot) == (1, 0)}
        db = sqlite3.connect(self.root / "state/training.sqlite")
        db.execute("UPDATE visual_jobs SET manifest=?", (json.dumps({"records": [{"episode": n} for n in first]}),))
        db.commit()
        self.learner.want_places = True
        self.learner.refresh()
        places = self.learner.view["places"]
        self.assertEqual([(p["pass"], p["slot"], p["kind"], p["clips"], p["used"]) for p in places],
                         [(1, 0, "train", 9, True), (1, 1, "train", 9, False), (1, 2, "eval", 9, False), (1, 3, "eval", 9, False),
                          (2, 0, "train", 9, False), (2, 1, "train", 9, False)])
        self.assertTrue(all(p["size"] > 0 for p in places))
        for place, why in (((1, 2), "exam_stays"), ((1, 3), "exam_stays"), ((3, 0), "busy"), ((0, 0), "busy"), ((1, 9), "busy")):
            self.assertEqual(self.do("delete", place), (False, None, why))
        db.execute("INSERT INTO visual_jobs(id, manifest) VALUES('x', '{\"records\": []}')")
        db.commit()
        self.assertEqual(self.do("delete", (1, 0)), (False, None, "in_training"))
        db.execute("DELETE FROM visual_jobs WHERE id='x'")
        db.commit()
        db.close()
        self.assertEqual(self.do("delete", (1, 0)), (True, None, "deleting"))
        self.assertTrue(self.learner.view["places"][0]["going"])
        self.assertEqual(L.hold(self.root, self.learner.now), "deleting")
        self.learner = self.make()                      # a restart before anything is deleted
        folder = K.Folder if os.name == "posix" else PathFolder
        keeper = K.Keeper(self.root, store=lambda: self.root, folder=folder, run=self.run_command, now=self.learner.now,
                          mono=lambda: self.station.t, pause=lambda _s: None, opened=lambda: set(), emit=lambda _t: None)
        while keeper.round():
            pass
        here = {p.name for p in (self.root / "captures").iterdir()}
        self.assertFalse(first & here)
        self.assertLessEqual({name for _p, _s, name in clips} - first, here)
        self.assertEqual({(c["pass"], c["slot"]) for c in self.book()["clips"]}, {(1, 1), (1, 2), (1, 3), (2, 0), (2, 1)})
        self.station.sleep(L.GRACE + 1)
        self.assertIsNone(L.hold(self.root, self.learner.now))
        self.learner.refresh()
        self.assertEqual(self.learner.view["phase"], "training")        # the pass stays complete

    def test_a_tie_keeps_the_old_version_and_offers_no_approval(self):
        self.begin()
        self.finish_pass()
        self.station.sleep(L.GRACE + 1)
        self.ledger((JOB, "tie_only"))
        (self.root / "state/shadow-ready" / JOB).mkdir()
        self.learner.ledger_at = 0
        self.learner.refresh()
        self.assertEqual((self.learner.view["last"]["decision"], self.learner.view["ready"]), ("tie_only", None))
        self.assertEqual(self.do("shadow"), (False, None, "busy"))


class Parts(Base):
    def test_only_two_requests_can_be_posted(self):
        for path in ("/input?a=F&seq=1", "/input?a=AUTO", "/bench?op=begin&a=F", "/input?a=MOVE", "/input?a=FINISH",
                     "/input?a=FINISH&next_split=train&next_group=x&a=F", "/review/../labels"):
            with self.assertRaises(ValueError):
                L.console_post(path, UI)

    def test_the_sync_holds_the_watcher_and_passes_on_what_the_page_needs(self):
        text = Path(S.__file__).read_text(encoding="utf-8")
        self.assertIn("tinyrover_learn.hold(root, now)", text)
        self.assertIn('_READY["launch"] = (launcher, release)', text)
        self.assertIn('"--split", "bench", "--group", "bench"', text)           # the station still starts on bench
        self.assertIn('"--no-remote-drive"', text)

    def test_relay_answers_three_reads_without_the_token(self):
        seen = []

        def get(path, ui, timeout):
            seen.append((path, ui))
            return {"X-Frame": "12"}, b"picture" if path == "/image" else b"{}"
        home = L.relay(self.root, get, address=("127.0.0.1", 0))
        import socket
        unit = L.forwarder(lambda: socket.create_connection(home.server_address, timeout=2))
        self.addCleanup(lambda: [(x.shutdown(), x.server_close()) for x in (unit, home)])
        base = f"http://127.0.0.1:{unit.server_address[1]}"
        page = urlopen(base + "/", timeout=5).read()
        self.assertRegex(page, rb"'X-Station':'[0-9a-f]{32}'")                  # what donkey_shadow looks for
        self.assertNotIn(UI.encode(), page)
        with urlopen(base + "/image", timeout=5) as image:
            self.assertEqual((image.headers["X-Frame"], image.read()), ("12", b"picture"))
        self.assertEqual(seen, [("/image", UI)])
        for request in (Request(base + "/input?a=STOP", method="POST", data=b""), Request(base + "/input?a=FINISH"),
                        Request(base + "/reviews"), Request(base + "/state", method="POST", data=b"{}"),
                        Request(base + "/image", method="PUT", data=b""), Request(base + "/state", method="DELETE"),
                        Request(base + "/state?a=FINISH"), Request(base + "/review/x/labels")):
            with self.assertRaises(HTTPError):
                urlopen(request, timeout=5)
        self.assertEqual(len(seen), 1)

    def test_a_look_through_the_relay_makes_no_tls_context(self):
        """Every relayed read once built a TLS context (100 ms); three reads then used up the 280 ms a frame may take."""
        import http.client
        import http.server
        seen = []

        class Station(http.server.BaseHTTPRequestHandler):
            def answer(self):
                seen.append((self.command, self.path, self.headers["X-Station"]))
                self.send_response(403 if self.path.startswith("/review") else 200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
            do_GET = do_POST = answer
            log_message = lambda *_a: None
        station = L.serve(http.server.HTTPServer, ("127.0.0.1", 0), Station, "station")
        self.addCleanup(lambda: (station.shutdown(), station.server_close()))
        with patch.object(S, "CONSOLE", f"http://127.0.0.1:{station.server_address[1]}"),                 patch.object(http.client, "_create_https_context", side_effect=AssertionError("TLS")),                 patch.dict(os.environ, http_proxy="http://127.0.0.1:9"):
            home = L.relay(self.root, S.console_get, address=("127.0.0.1", 0))
            self.addCleanup(lambda: (home.shutdown(), home.server_close()))
            for path in ("/state", "/image", "/state"):
                look = http.client.HTTPConnection(*home.server_address, timeout=5)
                look.request("GET", path)
                self.assertEqual(look.getresponse().read(), b"{}")
                look.close()
            self.assertEqual(L.console_post("/input?a=FINISH&next_split=bench&next_group=bench", UI), (200, b"{}"))
            self.assertEqual(L.console_post(f"/review/1-{EPOCH}-1/labels", UI)[0], 403)     # a refusal is an answer
        self.assertEqual([s[:2] for s in seen[:3]], [("GET", "/state"), ("GET", "/image"), ("GET", "/state")])
        self.assertEqual({s[2] for s in seen}, {UI})

    def test_the_shadow_unit_checks_the_gate_isolation_and_request(self):
        env = {"env_id": "e" * 64, "env": "e" * 64, "snapshot": "fec654b0c8af-" + "1" * 12}
        host = self.root / "src" / env["snapshot"] / T.PACKAGE / "host"
        host.mkdir(parents=True)
        for name in ("station.py", "donkey_queue.py"):
            (host / name).touch()
        plain_write(self.root / "state/env.json", env)
        with self.assertRaisesRegex(T.Stop, "acceptance_missing"):
            L.run_shadow(self.root, self.root)
        with patch.object(S, "station_gate", return_value=None):
            with self.assertRaisesRegex(T.Stop, "network_isolation_unavailable"):
                L.run_shadow(self.root, self.root, isolated=lambda: False)
            for bad in (None, {"job": "../x", "at": 1}, {"job": JOB}):
                plain_write(self.root / "state/shadow.json", bad)
                with self.assertRaisesRegex(T.Stop, "shadow_request_invalid"):
                    L.run_shadow(self.root, self.root, isolated=lambda: True)
            plain_write(self.root / "state/shadow.json", {"job": JOB, "at": 5})
            with self.assertRaisesRegex(T.Stop, "shadow_bundle_missing"):
                L.run_shadow(self.root, self.root, isolated=lambda: True)
            (self.root / "state/shadow-ready" / JOB).mkdir()
            run = Mock(return_value=Mock(returncode=0))
            self.assertEqual(L.run_shadow(self.root, self.root, isolated=lambda: True, connect=Mock(), run=run), 0)
        argv = run.call_args.args[0]
        self.assertEqual(argv[5], str(self.root / "state/shadow-ready" / JOB))
        self.assertRegex(argv[7], r"^http://127\.0\.0\.1:\d+$")
        self.assertTrue((self.root / "logs" / f"shadow-{JOB[:12]}-5.jsonl").exists())

    def test_nothing_here_deletes_or_moves_the_car(self):
        source = Path(L.__file__).read_text(encoding="utf-8")
        self.assertNotRegex(source, r"rmtree|rmdir|MOVE|AUTO|allow-drive")

    def test_the_worker_thread_runs_commands_and_ends_after_the_page_closes(self):
        learner = L.Learner(self.root, store=lambda: self.root, get=self.station.get, post=self.station.post,
                            run=self.run_command, talking=lambda: False)
        learner.do_begin = Mock(return_value="begun")
        learner.enter()
        self.assertTrue(learner.ask("begin"))
        self.assertFalse(learner.ask("begin") and learner.ask("begin"))
        learner.leave()
        thread = learner.thread
        if thread:
            thread.join(10)
        self.assertIsNone(learner.thread)
        self.assertEqual(learner.last, (True, None, "begun"))


if __name__ == "__main__":
    unittest.main()
