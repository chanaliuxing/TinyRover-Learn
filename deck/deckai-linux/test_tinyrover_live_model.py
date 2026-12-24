"""tinyrover_live.Models: the live view judges with the approved Donkey model only, else the diagnostic weights.

Synthetic only: candidate bundles are made here in the pinned queue's layout (receipt, manifest, report, donkey.keras)
with a store database of the pinned schema; no picture, no real model file, no network. The approve and roll back rows
follow the pinned donkey_queue.approve_shadow / rollback_shadow. Without TINYROVER_HOST the bundle check is a copy of
the pinned verify_bundle and the "model" is a stub loader; with it (the VM) the pinned verify_bundle itself is used.
The real worker on tensorflow with real .keras files and the pinned queue: test_tinyrover_live_model_vm.py.
"""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import home_theme  # noqa: E402
import learn_panel as P  # noqa: E402
import tinyrover_live as L  # noqa: E402
import test_learn_panel as TP  # noqa: E402
import test_tinyrover_live as TL  # noqa: E402

HOST = os.environ.get("TINYROVER_HOST")
ACTIONS = TL.ACTIONS
DIAG_SHA = "6e976488e1d2" + "0" * 52
SCHEMA = """
    CREATE TABLE IF NOT EXISTS visual_jobs(
        seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE,
        manifest BLOB NOT NULL, receipt BLOB);
    CREATE TABLE IF NOT EXISTS visual_artifacts(
        job TEXT NOT NULL REFERENCES visual_jobs(id), name TEXT NOT NULL,
        sha256 TEXT NOT NULL, body BLOB NOT NULL, PRIMARY KEY(job,name));
    CREATE TABLE IF NOT EXISTS visual_shadow_reviews(
        seq INTEGER PRIMARY KEY, job TEXT REFERENCES visual_jobs(id),
        rollback_to INTEGER REFERENCES visual_shadow_reviews(seq),
        operation TEXT NOT NULL, evidence BLOB, recorded_ns INTEGER NOT NULL);
"""      # donkey_queue.VisualQueue, pinned fec654b (the three tables the live view reads)


def canon(v):
    return json.dumps(v, allow_nan=False, separators=(",", ":"), sort_keys=True).encode()


def sha(b):
    return hashlib.sha256(b).hexdigest()


def verify_copy(bundle):
    """donkey_shadow.verify_bundle, pinned fec654b, for the runs without the pinned host."""
    receipt = json.loads((bundle / "receipt.json").read_bytes())
    names = ("manifest.json", "report.json", "donkey.keras")
    if receipt.get("published") is not False or set(receipt.get("artifacts", ())) != set(names):
        raise ValueError("expected an exported offline candidate receipt")
    for name in names:
        if sha((bundle / name).read_bytes()) != receipt["artifacts"][name]:
            raise ValueError(f"candidate checksum mismatch: {name}")
    manifest = json.loads((bundle / "manifest.json").read_bytes())
    report = json.loads((bundle / "report.json").read_bytes())
    if (receipt.get("decision") != "improved" or manifest["actions"] != ACTIONS
            or receipt["job"] != receipt["artifacts"]["manifest.json"]
            or report["manifest_sha256"] != receipt["job"] or report["status"] != "improved"
            or not report["by_route"].get("old") or not report["by_route"].get("new")):
        raise ValueError("candidate has no passing old/new route comparison")
    return dict(job=receipt["job"], data_sha256=sha(canon(manifest["records"])),
                manifest_sha256=receipt["artifacts"]["manifest.json"],
                model_sha256=receipt["artifacts"]["donkey.keras"],
                offline_report_sha256=receipt["artifacts"]["report.json"])


def verifier():
    if HOST:
        import tinyrover_shadow_diag as D
        return D.load_host(HOST)[0].verify_bundle
    return verify_copy


class Store:
    """A TinyRover store with the queue's database and staged bundles, like donkey_queue makes them."""

    def __init__(self, root):
        self.root = Path(root)
        (self.root / "state" / "shadow-ready").mkdir(parents=True)
        self.db = sqlite3.connect(self.root / "state" / "training.sqlite", isolation_level=None)
        self.db.executescript(SCHEMA)
        self.files = {}

    def close(self):
        self.db.close()

    def candidate(self, tag, weights=None, labels=6, stage=True):
        records = [{"episode": f"7-{'ab' * 8}-{i}", "seq": i, "y": ACTIONS[i % 9], "sha": sha(b"%s%d" % (tag.encode(), i)),
                    "group": "train-a", "split": "train", "camera_rotation": 0} for i in range(labels)]
        manifest = canon({"actions": ACTIONS, "records": records, "tag": tag})
        job = sha(manifest)
        report = canon({"status": "improved", "manifest_sha256": job, "by_route": {"old": {"n": 1}, "new": {"n": 1}}})
        weights = weights if weights is not None else b"WEIGHTS:" + tag.encode()
        receipt = {"job": job, "decision": "improved", "published": False,
                   "artifacts": {"manifest.json": sha(manifest), "report.json": sha(report),
                                 "donkey.keras": sha(weights)}}
        self.db.execute("INSERT INTO visual_jobs(id, manifest, receipt) VALUES(?,?,?)", (job, manifest, canon(receipt)))
        for name, body in (("manifest.json", manifest), ("report.json", report), ("donkey.keras", weights)):
            self.db.execute("INSERT INTO visual_artifacts VALUES(?,?,?,?)", (job, name, sha(body), body))
        self.files[job] = {"manifest.json": manifest, "report.json": report, "donkey.keras": weights,
                           "receipt.json": canon(receipt)}
        if stage:
            self.stage(job)
        return job

    def bundle(self, job):
        return self.root / "state" / "shadow-ready" / job

    def stage(self, job):
        folder = self.bundle(job)
        folder.mkdir()
        for name, body in self.files[job].items():
            (folder / name).write_bytes(body)

    def review(self):
        row = self.db.execute("SELECT seq, job, rollback_to FROM visual_shadow_reviews ORDER BY seq DESC LIMIT 1"
                              ).fetchone()
        return row or (None, None, None)

    def approve(self, job, evidence=True):
        seq, current, _ = self.review()
        if current != job:
            self.db.execute("INSERT INTO visual_shadow_reviews(job,rollback_to,operation,evidence,recorded_ns) "
                            "VALUES(?,?,'approve',?,?)", (job, seq if current else None,
                                                         canon({"log_sha256": "0" * 64}) if evidence else None,
                                                         time.time_ns()))

    def rollback(self):
        seq, current, target = self.review()
        if current is None:
            return
        row = self.db.execute("SELECT job, rollback_to, evidence FROM visual_shadow_reviews WHERE seq=?",
                              (target,)).fetchone()
        job, prior, evidence = row if row else (None, None, None)
        self.db.execute("INSERT INTO visual_shadow_reviews(job,rollback_to,operation,evidence,recorded_ns) "
                        "VALUES(?,?,'rollback',?,?)", (job, prior, evidence, time.time_ns()))


def tag_action(tag):
    return ACTIONS[1 + sum(tag) % 8]


class Loader:
    """The stub for keras_loader: b"WEIGHTS:<tag>" is a model that is sure of one move per tag."""

    def __init__(self):
        self.loaded = []

    def __call__(self, path):
        data = Path(path).read_bytes()
        self.loaded.append(data)
        if data == b"BADSHAPE":
            raise L.Rejected("wrong_shape")
        if not data.startswith(b"WEIGHTS:"):
            raise ValueError("not a model file")
        i = ACTIONS.index(tag_action(data[8:]))
        return lambda jpeg: [0.92 if k == i else 0.01 for k in range(9)]


class Steady(TL.FakeConsole):
    DROP = (1e9, 1e9)


OK = {"ok": True}


class Run:
    """One worker on the sped-up clock; `script` [(t, fn)] runs from the console's state() as the page's taps would,
    and the page publishes the pointer every POINTER_EVERY s and reads the record on every poll."""

    def __init__(self, tmp, seconds, script=(), verdict=lambda root, job: OK, publish=True):
        self.clock, self.loader, self.seen, self.script = TL.Clock(), Loader(), [], list(script)
        self.root, self.folder = Path(tmp) / "store", Path(tmp) / "live"
        self.store = Store(self.root)
        self.verdict, self.published, self.publish = verdict, None, publish
        self.seconds = seconds

    def now(self):
        return self.clock.ns / 1e9

    def on_state(self):
        t = self.now()
        while self.script and self.script[0][0] <= t:
            self.script.pop(0)[1](self.store)
        if self.publish and (self.published is None or t - self.published >= L.POINTER_EVERY):
            self.published = t
            L.publish(self.root, self.folder, self.verdict)
        got = L.read(self.folder, wall=self.clock.wall)
        if "meta" in got:
            self.seen.append((t, got["meta"]))

    def go(self):
        models = L.Models(self.root, self.folder, (TL.predict, DIAG_SHA), verifier(), self.loader,
                          mono=lambda: self.clock.ns / 1e9)
        console = Steady(self.clock, self.on_state)
        self.worker = TL.worker(self.folder, self.clock, console, watch=False, models=models)
        self.summary = self.worker.run(self.seconds)
        self.store.close()
        return self.summary

    def phase(self, a, b):
        return [m for t, m in self.seen if a <= t < b]

    def events(self):
        return [json.loads(x) for x in (self.folder / L.EVENTS).read_text().splitlines()]

    def consistent(self, test):
        """Never a judgement shown next to weights it was not made with."""
        for t, m in self.seen:
            if m["status"] == "live":
                test.assertEqual(m["judged_sha256"], m["model_sha256"], t)


def kinds(metas):
    return {(m["model_kind"], m["model_why"], (m["model_job"] or "")[:8]) for m in metas}


class BeforeApproval(unittest.TestCase):
    def test_no_queue_yet_is_diagnostic_marked_no_approved(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = Run(tmp, 20)
            r.store.db.close()
            (r.root / "state" / "training.sqlite").unlink()      # the watcher has not made it yet
            r.go()
            self.assertEqual(kinds(r.phase(1, 20)), {("diagnostic", "no_approved", "")})
            self.assertEqual(r.summary["model_sha256"], DIAG_SHA)
            self.assertEqual(r.loader.loaded, [])

    def test_a_staged_unapproved_candidate_is_never_loaded(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = Run(tmp, 30, [(5, lambda s: s.candidate("one")), (12, lambda s: s.candidate("two"))])
            r.go()
            self.assertEqual(kinds(r.phase(0, 30)), {("diagnostic", "no_approved", "")})
            self.assertEqual(r.loader.loaded, [])
            self.assertTrue(any(m["status"] == "live" for _t, m in r.seen))
            r.consistent(self)


class ApproveAndRollBack(unittest.TestCase):
    def test_switches_on_approve_and_back_on_roll_back(self):
        jobs = {}
        script = [(2, lambda s: jobs.update(a=s.candidate("alpha"), b=s.candidate("bravo", labels=9))),
                  (10, lambda s: s.approve(jobs["a"])),
                  (30, lambda s: s.approve(jobs["b"])),
                  (50, lambda s: s.rollback()),          # back to alpha
                  (70, lambda s: s.rollback())]          # nothing approved before alpha: diagnostic
        with tempfile.TemporaryDirectory() as tmp:
            r = Run(tmp, 90, script)
            r.go()
            a, b = jobs["a"], jobs["b"]
            self.assertEqual(kinds(r.phase(3, 10)), {("diagnostic", "no_approved", "")})
            self.assertEqual(kinds(r.phase(13, 30)), {("approved", None, a[:8])})
            self.assertEqual(kinds(r.phase(33, 50)), {("approved", None, b[:8])})
            self.assertEqual(kinds(r.phase(53, 70)), {("approved", None, a[:8])})
            self.assertEqual(kinds(r.phase(73, 90)), {("diagnostic", "no_approved", "")})
            # within a few seconds of each change (pointer every second, worker every second)
            for at, want in ((10, a), (30, b), (50, a)):
                first = next(t for t, m in r.seen if t >= at and m["model_job"] == want)
                self.assertLess(first - at, 3.5, (at, first))
            first = next(t for t, m in r.seen if t >= 70 and m["model_kind"] == "diagnostic")
            self.assertLess(first - 70, 3.5)
            m = r.phase(15, 16)[-1]
            self.assertEqual((m["model_sha256"], m["model_labels"], m["model_review_seq"], m["model_operation"]),
                             (sha(b"WEIGHTS:alpha"), 6, 1, "approve"))
            self.assertEqual(m["model_data_sha256"], verify_copy(r.store.bundle(a))["data_sha256"])
            m = r.phase(55, 56)[-1]
            self.assertEqual((m["model_job"], m["model_review_seq"], m["model_operation"]), (a, 3, "rollback"))
            # the approved model's judgement is what is shown once it is loaded (confident: the filter passes it)
            self.assertEqual({m["raw_top1"] for m in r.phase(15, 30) if m["status"] == "live"},
                             {tag_action(b"alpha")})
            events = [e["status"] for e in r.events()]
            self.assertEqual(events.count("model_switched"), 4)
            self.assertEqual(r.summary["switches"], 4)
            self.assertEqual(r.loader.loaded, [b"WEIGHTS:alpha", b"WEIGHTS:bravo", b"WEIGHTS:alpha"])
            r.consistent(self)
            self.assertEqual([n for n in os.listdir(r.folder) if n.startswith(".model-")], [])  # no copy left

    def test_the_page_shows_job_weights_and_label_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            jobs = {}
            r = Run(tmp, 12, [(1, lambda s: jobs.update(a=s.candidate("alpha"))), (2, lambda s: s.approve(jobs["a"]))])
            r.go()
            meta = r.phase(8, 12)[-1]
        for lang in ("zh", "en", "fr", "es"):
            texts = render(meta, lang)
            joined = " ".join(texts)
            self.assertIn(jobs["a"][:12], joined)
            self.assertIn(sha(b"WEIGHTS:alpha")[:12], joined)
            self.assertIn(meta["model_data_sha256"][:12], joined)
            if lang == "zh":
                self.assertIn("【已批准模型】", joined)
                self.assertIn("标签版本", joined)
                self.assertNotIn("诊断权重", joined)


def render(meta, lang, age=0.2):
    p = P.LearnPanel("/home", learner=TP.Learner(TP.RESULT), live_read=lambda: {"meta": meta, "pixels": None,
                                                                                  "age": age},
                     live_start=lambda: None, diag_read=lambda: {"shadow": None, "still": None})
    p.show()
    p.act(("diag", None), 0)
    p.act(("live", None), 0)
    texts = []
    p.render(lambda x, y, text, *a: texts.append(text), lambda *a: None, lambda k: home_theme.text(k, lang),
             TP.width_of, TP.COLORS)
    return texts


class Rejects(unittest.TestCase):
    """Approved weights that are not whole or not right: diagnostic, with the reason on the page; never a crash."""

    def run_with(self, damage, verdict=lambda root, job: OK, seconds=20):
        jobs = {}

        def setup(s):
            jobs["a"] = s.candidate("alpha", **damage.get("candidate", {}))
            if "bundle" in damage:
                damage["bundle"](s, jobs["a"])
            s.approve(jobs["a"], **damage.get("approve", {}))
        with tempfile.TemporaryDirectory() as tmp:
            r = Run(tmp, seconds, [(1, setup)], verdict=verdict)
            r.go()
            r.consistent(self)
            self.assertEqual(r.summary["ended"], "seconds")
            self.assertTrue(any(m["status"] == "live" for m in r.phase(5, seconds)))   # it kept judging
            self.assertEqual([n for n in os.listdir(r.folder) if n.startswith(".model-")], [])
            return r, kinds(r.phase(5, seconds))

    def test_partial_weights_file(self):
        def cut(s, job):
            path = s.bundle(job) / "donkey.keras"
            path.write_bytes(path.read_bytes()[:5])
        r, seen = self.run_with({"bundle": cut})
        self.assertEqual({k[:2] for k in seen}, {("diagnostic", "sha_mismatch")})
        self.assertEqual(r.loader.loaded, [])        # never handed to the loader
        texts = " ".join(render(r.phase(5, 20)[-1], "zh"))
        self.assertIn("已批准模型未加载：权重校验不符", texts)
        self.assertIn("诊断权重", texts)

    def test_weights_swapped_for_another_file(self):
        def swap(s, job):
            (s.bundle(job) / "donkey.keras").write_bytes(b"WEIGHTS:mallory")
        r, seen = self.run_with({"bundle": swap})
        self.assertEqual({k[:2] for k in seen}, {("diagnostic", "sha_mismatch")})
        self.assertEqual(r.loader.loaded, [])

    def test_unreadable_weights(self):
        r, seen = self.run_with({"candidate": {"weights": b"\x00not a keras zip"}})
        self.assertEqual({k[:2] for k in seen}, {("diagnostic", "unreadable")})
        self.assertIn("权重无法读取", " ".join(render(r.phase(5, 20)[-1], "zh")))

    def test_wrong_shape(self):
        r, seen = self.run_with({"candidate": {"weights": b"BADSHAPE"}})
        self.assertEqual({k[:2] for k in seen}, {("diagnostic", "wrong_shape")})

    def test_cut_receipt(self):
        def cut(s, job):
            (s.bundle(job) / "receipt.json").write_bytes(b'{"job": ')
        _r, seen = self.run_with({"bundle": cut})
        self.assertEqual({k[:2] for k in seen}, {("diagnostic", "unreadable")})

    def test_bundle_removed(self):
        def gone(s, job):
            for f in s.bundle(job).iterdir():
                f.unlink()
            s.bundle(job).rmdir()
        _r, seen = self.run_with({"bundle": gone})
        self.assertEqual({k[:2] for k in seen}, {("diagnostic", "bundle_missing")})

    def test_the_decks_own_check_fails(self):
        _r, seen = self.run_with({}, verdict=lambda root, job: {"ok": False, "why": "not_human"})
        self.assertEqual({k[:2] for k in seen}, {("diagnostic", "deck_check_failed")})

    def test_a_review_without_shadow_evidence(self):
        _r, seen = self.run_with({"approve": {"evidence": False}})
        self.assertEqual({k[:2] for k in seen}, {("diagnostic", "no_shadow_evidence")})

    def test_no_page_to_confirm_it(self):
        jobs = {}
        with tempfile.TemporaryDirectory() as tmp:
            r = Run(tmp, 15, [(1, lambda s: jobs.update(a=s.candidate("alpha"))), (2, lambda s: s.approve(jobs["a"]))],
                    publish=False)
            r.go()
            self.assertEqual({k[:2] for k in kinds(r.phase(5, 15))}, {("diagnostic", "waiting_check")})
            self.assertEqual(r.loader.loaded, [])

    def test_a_fixed_bundle_is_taken_on_the_next_try(self):
        def cut(s, job):
            path = s.bundle(job) / "donkey.keras"
            path.write_bytes(b"WEI")

        def fix(s):
            job = next(iter(s.files))
            (s.bundle(job) / "donkey.keras").write_bytes(s.files[job]["donkey.keras"])
        jobs = {}

        def setup(s):
            jobs["a"] = s.candidate("alpha")
            cut(s, jobs["a"])
            s.approve(jobs["a"])
        with tempfile.TemporaryDirectory() as tmp:
            r = Run(tmp, 60, [(1, setup), (10, fix)])
            r.go()
            self.assertEqual({k[:2] for k in kinds(r.phase(3, 10))}, {("diagnostic", "sha_mismatch")})
            self.assertEqual(kinds(r.phase(2 + L.RETRY_REJECTED + 2, 60)), {("approved", None, jobs["a"][:8])})


class SwitchWhileJudging(unittest.TestCase):
    def test_a_pointer_change_during_a_frame_never_mixes_weights_and_judgement(self):
        jobs, hits = {}, []

        def during(run):          # in the middle of judging a frame: approve bravo and publish at once
            t = run.now()
            if 20 <= t and not hits:
                hits.append(t)
                run.store.approve(jobs["b"])
                L.publish(run.root, run.folder, run.verdict)

        def first(s):
            jobs.update(a=s.candidate("alpha"), b=s.candidate("bravo"))
            s.approve(jobs["a"])
        with tempfile.TemporaryDirectory() as tmp:
            r = Run(tmp, 40, [(1, first)])
            orig = L.Worker.judged

            def judged(worker, jpeg):
                during(r)
                return orig(worker, jpeg)
            L.Worker.judged = judged
            try:
                r.go()
            finally:
                L.Worker.judged = orig
            r.consistent(self)
            self.assertTrue(hits)
            # every judged frame names the weights it was judged with; bravo's begin after the switch only
            switch = next(i for i, e in enumerate(r.events()) if e["status"] == "model_switched"
                          and e["model_job"] == jobs["b"])
            self.assertGreater(switch, 0)
            self.assertEqual(kinds(r.phase(hits[0] + 3, 40)), {("approved", None, jobs["b"][:8])})
            for t, m in r.seen:
                if m["status"] == "live" and m["model_job"] == jobs["b"]:
                    self.assertEqual(m["raw_top1"], tag_action(b"bravo"))
                if m["status"] == "live" and m["model_job"] == jobs["a"]:
                    self.assertEqual(m["raw_top1"], tag_action(b"alpha"))


class Pointer(unittest.TestCase):
    def test_publish_says_why(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = Store(Path(tmp) / "store")
            folder = Path(tmp) / "live"
            self.assertEqual(L.publish(s.root, folder, lambda r, j: OK)["why"], "no_approved")
            job = s.candidate("alpha")
            self.assertEqual(L.publish(s.root, folder, lambda r, j: OK)["why"], "no_approved")
            s.approve(job)
            found = L.publish(s.root, folder, lambda r, j: OK)
            self.assertEqual((found["seq"], found["job"], found["model_sha256"], found["why"]),
                             (1, job, sha(b"WEIGHTS:alpha"), None))
            self.assertEqual(json.loads((folder / L.POINTER).read_bytes()), found)
            before = (folder / L.POINTER).stat().st_mtime_ns
            L.publish(s.root, folder, lambda r, j: OK)          # unchanged: not rewritten
            self.assertEqual((folder / L.POINTER).stat().st_mtime_ns, before)
            self.assertEqual(L.publish(s.root, folder, lambda r, j: {"ok": False})["why"], "deck_check_failed")
            s.rollback()
            self.assertEqual(L.publish(s.root, folder, lambda r, j: OK)["why"], "no_approved")
            s.close()


if __name__ == "__main__":
    unittest.main()
