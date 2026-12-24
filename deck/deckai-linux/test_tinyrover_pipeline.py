"""tinyrover_pipeline: human-only intake, deduplication, resume, the Deck's own check and the automatic shadow run.

Synthetic rounds in the station's layout on a temporary store; no unit, no station, no TensorFlow. The pinned queue
and real training on two rounds: tools/tinyrover_pipeline_vm.py.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

import tinyrover_learn as L
import tinyrover_pipeline as P
import tinyrover_service as T
import tinyrover_station as S

EPOCH, DEVICE = "0123456789ABCDEF", "Rover-1"
CONTEXT = dict(L.CONTEXT)


def canon(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def plain_write(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(data))


def tree(folder):
    """{relative path: sha256} of a folder, without the build marker's location."""
    return {str(p.relative_to(folder)): sha(p.read_bytes()) for p in sorted(folder.rglob("*")) if p.is_file()}


class Store(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "tinyrover"
        for d in ("captures", "state/shadow-ready", "logs", "tmp"):
            (self.root / d).mkdir(parents=True)
        for p in (patch.object(T, "private_write", side_effect=plain_write), patch("builtins.print")):
            p.start()
            self.addCleanup(p.stop)
        P._ROUNDS.clear(), P._SHOWN.clear(), P._VERDICTS.clear()
        self.n, self.clips = 0, []

    def round(self, split, group, pictures, extra=(), device=DEVICE):
        """A sealed round: one frame every 100 ms, `pictures` [bytes] at seq 1..; extra event rows appended."""
        self.n += 1
        name = f"{1_800_000_000_000_000_000 + self.n}-{EPOCH}-7"
        folder = self.root / "captures" / name
        folder.mkdir()
        rows = []
        for seq, picture in enumerate(pictures, 1):
            (folder / f"{seq}.jpg").write_bytes(picture)
            rows.append({"type": "frame", "seq": seq, "capture_us": seq * 100_000, "epoch": EPOCH, "session": 7,
                         "sha256": sha(picture), "fresh": "fresh", "active": "STOP"})
        rows += list(extra) + [{"type": "capture_end"}]
        (folder / "events.jsonl").write_bytes(b"".join(canon(r) + b"\n" for r in rows))
        (folder / "run.json").write_bytes(canon({"split": split, "group": group, "device": {
            "device": device, "epoch": EPOCH, "session": 7}}))
        (folder / "context.json").write_bytes(canon(CONTEXT))
        (folder / "DONE").touch()
        return name

    def tap(self, name, slot, action, seqs, number=1, state="saved"):
        """What tinyrover_learn writes for one tapped clip: labels.json and its line in the record."""
        labels = {str(s): action for s in seqs}
        (self.root / "captures" / name / "labels.json").write_bytes(canon(labels))
        self.clips.append({"episode": name, "pass": number, "slot": slot, "action": action, "n": len(labels),
                           "sha": sha(canon(labels)), "state": state})
        self.save()
        return labels

    def save(self, number=1, finished=1):
        plain_write(L.record_path(self.root), {
            "schema": 1, "pass": number, "jobs_before": 0, "open": None, "finished": finished, "device": DEVICE,
            "clips": self.clips, "extra": [], "trying": None})

    def pictures(self, tag, n=6):
        return [f"{tag}-{i}".encode() for i in range(n)]

    def view(self):
        return {p.name: json.loads((p / "labels.json").read_text()) for p in sorted(P.view(self.root).iterdir())
                if not p.name.startswith(".")}

    def summary(self):
        return json.loads((P.intake_dir(self.root) / "summary.json").read_text())

    def first_pass(self):
        names = {}
        for slot, (split, group) in enumerate(L.slots(1)):
            name = self.round(split, group, self.pictures(group))
            self.tap(name, slot, "F" if split == "train" else "L", [1, 4])
            names[group] = name
        return names


class Intake(Store):
    def test_only_the_taps_labels_reach_the_view(self):
        names = self.first_pass()
        self.assertIsNone(P.intake(self.root))
        self.assertEqual(self.view(), {names["train-a"]: {"1": "F", "4": "F"}, names["train-b"]: {"1": "F", "4": "F"},
                                       names["heldout-old"]: {"1": "L", "4": "L"},
                                       names["heldout-new"]: {"1": "L", "4": "L"}})
        built = P.view(self.root) / names["train-a"]
        self.assertEqual(os.stat(built / "1.jpg").st_ino, os.stat(self.root / "captures" / names["train-a"] / "1.jpg").st_ino)
        self.assertEqual(self.summary()["rounds"], {"train": 2, "eval": 2})
        self.assertEqual(self.summary()["refused"], {})

    def test_unlabelled_and_model_labelled_rounds_are_refused(self):
        self.first_pass()
        unlabelled = self.round("train", "train-a", self.pictures("u"))
        by_model = self.round("train", "train-b", self.pictures("m"))
        (self.root / "captures" / by_model / "labels.json").write_bytes(canon({"2": "F", "3": "L"}))   # no tap
        by_events = self.round("eval", "heldout-new", self.pictures("e"),
                               extra=[{"type": "label", "seq": 2, "action": "R"}])
        by_command = self.round("train", "train-a", self.pictures("c"),
                                extra=[{"type": "cmd", "source": "human", "serial": 1, "action": "F", "seq": 2}])
        bench = self.round("bench", "bench", self.pictures("b"))
        self.assertIsNone(P.intake(self.root))
        refused = self.summary()["refused"]
        self.assertEqual(refused, {unlabelled: "unlabelled", by_model: "not_human", by_events: "not_human",
                                   by_command: "not_human"})
        self.assertNotIn(bench, refused)
        self.assertFalse({unlabelled, by_model, by_events, by_command, bench} & set(self.view()))

    def test_a_changed_label_file_and_a_wrong_route_are_refused(self):
        names = self.first_pass()
        (self.root / "captures" / names["train-a"] / "labels.json").write_bytes(canon({"1": "F", "4": "B"}))
        name = self.round("train", "train-a", self.pictures("x"))
        self.tap(name, 1, "R", [2])                         # slot 1 is train-b, the round says train-a
        other = self.round("train", "train-b", self.pictures("o"), device="Rover-2")
        self.tap(other, 1, "R", [2])
        self.assertIsNone(P.intake(self.root))
        self.assertEqual(self.summary()["refused"], {names["train-a"]: "labels_changed", name: "route_mismatch",
                                                     other: "other_car"})
        self.assertNotIn(names["train-a"], self.view())

    def test_label_events_are_not_copied_into_the_view(self):
        name = self.round("train", "train-a", self.pictures("t"),
                          extra=[{"type": "ack", "serial": 3, "result": "accepted", "seq": 2}])
        self.tap(name, 0, "F", [1])
        P.intake(self.root)
        rows = [json.loads(r) for r in (P.view(self.root) / name / "events.jsonl").read_text().splitlines()]
        self.assertEqual({r["type"] for r in rows}, {"frame", "capture_end"})

    def test_undone_and_deleted_clips_leave_the_view(self):
        names = self.first_pass()
        P.intake(self.root)
        self.clips[0]["state"] = "undone"
        self.save()
        P.intake(self.root)
        self.assertNotIn(names["train-a"], self.view())
        self.assertIn(names["train-b"], self.view())


class Duplicates(Store):
    def test_a_copied_round_counts_once(self):
        names = self.first_pass()
        source = self.root / "captures" / names["train-a"]
        copy = self.round("train", "train-b", [(source / f"{i}.jpg").read_bytes() for i in range(1, 7)])
        self.tap(copy, 1, "F", [1, 4])
        self.assertIsNone(P.intake(self.root))
        self.assertEqual(self.summary()["refused"], {copy: "duplicate"})
        self.assertEqual(self.summary()["duplicates"], 2)
        self.assertNotIn(copy, self.view())

    def test_an_exam_frame_is_never_trained_on(self):
        names = self.first_pass()
        exam = (self.root / "captures" / names["heldout-new"] / "1.jpg").read_bytes()
        late = self.round("train", "train-b", [exam, b"fresh-2", b"fresh-3"])
        self.tap(late, 1, "F", [1, 2])
        self.assertIsNone(P.intake(self.root))
        self.assertEqual(self.view()[late], {"2": "F"})                     # the exam picture went, the rest stays
        self.assertEqual(self.view()[names["heldout-new"]], {"1": "L", "4": "L"})
        shas = []
        for folder in P.view(self.root).iterdir():
            frames = {json.loads(r)["seq"]: json.loads(r) for r in (folder / "events.jsonl").read_text().splitlines()
                      if json.loads(r)["type"] == "frame"}
            shas += [frames[int(s)]["sha256"] for s in json.loads((folder / "labels.json").read_text())]
        self.assertEqual(len(shas), len(set(shas)))

    def test_the_same_picture_twice_in_one_round(self):
        name = self.round("train", "train-a", [b"same", b"same", b"other"])
        self.tap(name, 0, "STOP", [1, 2, 3])
        P.intake(self.root)
        self.assertEqual(self.view()[name], {"1": "STOP", "3": "STOP"})


class Resume(Store):
    def test_a_kill_in_the_middle_of_a_build_is_finished_by_the_next_call(self):
        self.first_pass()
        clean = Path(tempfile.mkdtemp(dir=self.root.parent))
        P.intake(self.root)
        shutil.copytree(P.view(self.root), clean / "data", copy_function=shutil.copy2)
        shutil.rmtree(P.view(self.root))
        P._ROUNDS.clear()
        for crash_at in (1, 3, 5, 8):
            calls = []

            def link(src, dst):
                calls.append(dst)
                if len(calls) == crash_at:
                    raise KeyboardInterrupt     # the process dies here: nothing after it runs
                os.link(src, dst)
            shutil.rmtree(P.view(self.root), ignore_errors=True)
            with self.assertRaises(KeyboardInterrupt):
                P.intake(self.root, link=link)
            half = [p for p in P.view(self.root).iterdir() if p.name.startswith(".build-")]
            self.assertEqual(len(half), 1)
            self.assertFalse((half[0] / "DONE").exists())                    # the watcher sees no half round
            self.assertIsNone(P.intake(self.root))
            self.assertEqual(tree(P.view(self.root)), tree(clean / "data"))

    def test_an_unchanged_view_is_not_rebuilt(self):
        names = self.first_pass()
        P.intake(self.root)
        before = os.stat(P.view(self.root) / names["train-a"] / "DONE").st_mtime_ns
        with patch.object(P, "build_round") as build:
            self.assertIsNone(P.intake(self.root))
            build.assert_not_called()
        self.assertEqual(os.stat(P.view(self.root) / names["train-a"] / "DONE").st_mtime_ns, before)

    def test_an_unreadable_record_stops_training(self):
        self.first_pass()
        L.record_path(self.root).write_text("{broken")
        self.assertEqual(P.intake(self.root), "record_state_invalid")


class Hold(Store):
    def test_the_watcher_waits_for_the_pass_the_undo_time_and_the_intake(self):
        names = {}
        for slot, (split, group) in enumerate(L.slots(1)):
            for action in L.ACTIONS:
                name = self.round(split, group, self.pictures(group + action, 3))
                self.tap(name, slot, action, [1])
                names[name] = 1
        self.save(finished=None)
        self.assertEqual(L.hold(self.root, now=lambda: 10), "recording")
        self.save(finished=100)
        self.assertEqual(L.hold(self.root, now=lambda: 110), "recording_undo")
        self.assertFalse(P.view(self.root).exists())                        # nothing built while undo is possible
        self.assertIsNone(L.hold(self.root, now=lambda: 100 + L.GRACE + 1))
        self.assertEqual(set(self.view()), set(names))
        with patch.object(P, "survey", side_effect=OSError("disk")):
            self.assertEqual(L.hold(self.root, now=lambda: 1000), "intake_failed")

    def test_the_watcher_trains_from_the_view_only(self):
        captured = {}
        env = {"env_id": "e" * 64, "env": "a" * 64, "snapshot": "b" * 12 + "-" + "c" * 12}
        plain_write(self.root / "state/env.json", env)
        host = self.root / "src" / env["snapshot"] / T.PACKAGE / "host"
        host.mkdir(parents=True)
        for name in ("station.py", "donkey_queue.py"):
            (host / name).touch()
        with patch.object(S, "station_gate", return_value=None), patch.object(T, "pip_env", return_value={}):
            S.run_watch(self.root, self.root, execve=lambda path, argv, environ: captured.update(argv=argv),
                        isolated=lambda: True)
        argv = captured["argv"]
        self.assertEqual(argv[argv.index("--data") + 1], str(P.view(self.root)))
        self.assertNotIn(str(self.root / "captures"), argv)

    def test_training_keeps_the_power_talk_and_heat_gates(self):
        with patch.object(T, "gate_reason", return_value=None) as gate:
            S.watch_gate(self.root, self.root)
        self.assertNotIn("power", gate.call_args.kwargs)                    # default power=True: AC is required
        self.assertTrue(gate.call_args.kwargs["parked_ok"])


def table(cnn, rule, soft, prior=None, *, stop=0, scenes=None, by_action=None):
    def one(correct, missed=0, actions=None, scene=None):
        return {"n": 18, "correct": correct, "missed_stop": missed,
                "by_action": actions or {a: (correct // 9 + (i < correct % 9)) for i, a in enumerate(L.ACTIONS)},
                "by_scene": scene or {"heldout-old": {"n": 18, "correct": correct}}}
    out = {"donkey_cnn": one(cnn, stop, by_action, scenes), "apriltag_rule": one(rule), "softmax": one(soft)}
    if prior is not None:
        out["prior_donkey"] = one(prior)
    return out


MANIFEST = {"routes": {"old": ["heldout-old"], "new": ["heldout-new"]}, "reference": None, "records": []}


class Check(unittest.TestCase):
    def report(self, old, new):
        return {"by_route": {"old": old, "new": new}, "results": {k: {"missed_stop": v["missed_stop"]} for k, v in new.items()}}

    def test_better_on_new_and_not_worse_on_old_passes(self):
        self.assertIsNone(P.judge_report(self.report(table(18, 2, 9), table(17, 2, 9)), MANIFEST))

    def test_a_tie_or_worse_is_never_offered(self):
        self.assertEqual(P.judge_report(self.report(table(18, 2, 9), table(9, 2, 9)), MANIFEST), "not_better_on_new")
        self.assertEqual(P.judge_report(self.report(table(18, 2, 9), table(5, 2, 9)), MANIFEST), "not_better_on_new")

    def test_the_old_model_is_a_baseline_after_the_first_round(self):
        manifest = dict(MANIFEST, reference={"job": "a" * 64, "sha256": "b" * 64})
        self.assertEqual(P.judge_report(self.report(table(18, 2, 9), table(17, 2, 9)), manifest), "baselines_missing")
        self.assertEqual(P.judge_report(self.report(table(18, 2, 9, 18), table(17, 2, 9, 17)), manifest),
                         "not_better_on_new")
        self.assertIsNone(P.judge_report(self.report(table(18, 2, 9, 18), table(18, 2, 9, 16)), manifest))

    def test_worse_on_an_old_route_or_a_missed_stop_fails(self):
        old = table(10, 2, 9, scenes={"heldout-old": {"n": 18, "correct": 8}})
        old["softmax"]["by_scene"]["heldout-old"]["correct"] = 9
        self.assertEqual(P.judge_report(self.report(old, table(17, 2, 9)), MANIFEST), "worse_on_old")
        self.assertEqual(P.judge_report(self.report(table(18, 2, 9), table(17, 2, 9, stop=1)), MANIFEST), "missed_stop")

    def test_one_direction_worse_than_a_baseline_fails(self):
        actions = {a: 2 for a in L.ACTIONS}
        actions["F"] = 0
        new = table(17, 2, 9, by_action=actions)
        new["softmax"]["by_action"] = {a: 1 for a in L.ACTIONS}
        self.assertEqual(P.judge_report(self.report(table(18, 2, 9), new), MANIFEST), "direction_worse_on_new")


class Verdict(Store):
    def queue(self, decision, records, report):
        manifest = canon(dict(MANIFEST, records=records))
        job = sha(manifest)
        body = canon(dict(report, manifest_sha256=job))
        db = sqlite3.connect(self.root / "state/training.sqlite")
        db.executescript("CREATE TABLE IF NOT EXISTS visual_jobs(seq INTEGER PRIMARY KEY, id, manifest, receipt);"
                         "CREATE TABLE IF NOT EXISTS visual_artifacts(job, name, sha256, body);")
        receipt = {"status": "finished", "job": job, "decision": decision, "artifacts": {"report.json": sha(body)}}
        db.execute("INSERT INTO visual_jobs(id, manifest, receipt) VALUES(?,?,?)", (job, manifest, canon(receipt)))
        db.execute("INSERT INTO visual_artifacts VALUES(?,?,?,?)", (job, "report.json", sha(body), body))
        db.commit()
        db.close()
        return job

    def records(self, names):
        out = []
        for group, name in names.items():
            folder = self.root / "captures" / name
            for seq in (1, 4):
                out.append({"episode": name, "seq": seq, "y": "F" if group.startswith("train") else "L",
                            "sha": sha((folder / f"{seq}.jpg").read_bytes())})
        return out

    def test_a_job_trained_on_human_labels_that_is_better_passes(self):
        names = self.first_pass()
        P.intake(self.root)
        good = Check().report(table(18, 2, 9), table(17, 2, 9))
        job = self.queue("improved", self.records(names), good)
        self.assertEqual(P.verdict(self.root, job), {"ok": True, "why": "pass"})
        tie = self.queue("tie_only", self.records(names)[:-1], good)
        self.assertEqual(P.verdict(self.root, tie)["why"], "queue_tie_only")

    def test_a_record_that_is_not_a_tap_label_fails(self):
        names = self.first_pass()
        P.intake(self.root)
        records = self.records(names)
        records[0] = dict(records[0], y="B")                               # not what the owner tapped
        job = self.queue("improved", records, Check().report(table(18, 2, 9), table(17, 2, 9)))
        self.assertEqual(P.verdict(self.root, job)["why"], "not_human")

    def test_the_queue_saying_improved_is_not_enough(self):
        names = self.first_pass()
        P.intake(self.root)
        job = self.queue("improved", self.records(names), Check().report(table(18, 2, 9), table(9, 2, 9)))
        self.assertEqual(P.verdict(self.root, job), {"ok": False, "why": "not_better_on_new"})
        learner = L.Learner(self.root, store=lambda: self.root, threads=False)
        (self.root / "state/shadow-ready" / job).mkdir()
        found = {"last": {"job": job, "decision": "improved"}}
        self.assertIsNone(learner.ready_job(self.root, found))             # no Try it, no Approve


class AutoShadow(Store):
    def setUp(self):
        super().setUp()
        P._AUTO.update(at=0.0, tried={}, learner=None)
        self.addCleanup(P._AUTO.update, at=0.0, tried={}, learner=None)

    def learner(self, job="a" * 64, state="none"):
        learner = Mock(busy=None, relay=None)
        learner.ready_job.return_value = job
        learner.shadow_view.return_value = {"state": state}
        learner.ask.return_value = True
        return learner

    def tick(self, learner, at, hold=None):
        with patch.object(T, "store", return_value=self.root), patch.object(L, "hold", return_value=hold), \
                patch.object(L, "ledger", return_value={}):
            return P.tick(self.root, now=lambda: at, learner=learner)

    def test_a_checked_candidate_gets_one_shadow_run_and_nothing_else(self):
        learner = self.learner()
        self.assertEqual(self.tick(learner, 1000), "a" * 64)
        learner.ask.assert_called_once_with("shadow")
        self.assertIsNone(self.tick(learner, 1000 + P.AUTO_EVERY))         # not again so soon
        self.assertEqual(self.tick(learner, 1000 + P.AUTO_RETRY), "a" * 64)
        self.assertEqual({c.args for c in learner.ask.call_args_list}, {("shadow",)})   # never approve or roll back

    def test_no_run_while_recording_or_after_a_run_or_without_a_checked_candidate(self):
        self.assertIsNone(self.tick(self.learner(), 1000, hold="recording"))
        self.assertIsNone(self.tick(self.learner(state="clean"), 2000))
        self.assertIsNone(self.tick(self.learner(state="unclean"), 3000))
        self.assertIsNone(self.tick(self.learner(job=None), 4000))
        busy = self.learner()
        busy.busy = "record"
        self.assertIsNone(self.tick(busy, 5000))
        busy.ask.assert_not_called()


if __name__ == "__main__":
    unittest.main()
