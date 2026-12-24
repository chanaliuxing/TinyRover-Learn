"""The VM run: the real live worker on tensorflow, real .keras files, the pinned queue's approve and roll back.

Needs TINYROVER_HOST (the pinned host/ directory, fec654b + deck-native.patch) and TINYROVER_LIVE_MODEL_SECONDS; the
python running it must have tensorflow, numpy and pillow (the VM's test venv). Synthetic only: the station is a fake
HTTP console with generated JPEG bars, the models are untrained seeded Donkey networks, nothing goes on the network.

What it walks through, 12 s apart, while the page publishes the pointer every second and reads the record:
staged but unapproved -> approve A -> roll back to none -> approve A -> approve B -> roll back to A -> approve an
unreadable file -> approve a model of the wrong shape -> approve E and cut its weights file -> approve B.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent))
import home_theme  # noqa: E402
import learn_panel as P  # noqa: E402
import tinyrover_live as L  # noqa: E402
import test_learn_panel as TP  # noqa: E402
import test_tinyrover_live as TL  # noqa: E402
import test_tinyrover_live_model as TM  # noqa: E402

HOST = os.environ.get("TINYROVER_HOST")
SECONDS = int(os.environ.get("TINYROVER_LIVE_MODEL_SECONDS") or 0)
STEP = 12


def keras_file(path, seed=None, outputs=None):
    import tinyrover_shadow_diag as D
    _shadow, replay, _policy = D.load_host(HOST)
    from tensorflow import keras
    keras.utils.set_random_seed(seed or 1)
    if outputs is None:
        model = replay.build_model()
    else:
        w, h = replay.IMAGE_SIZE
        x = keras.Input((h, w, 3), name="img_in")
        model = keras.Model(x, keras.layers.Dense(outputs, activation="softmax")(keras.layers.Flatten()(x)))
    model.save(path)
    return Path(path).read_bytes()


def shadow_log(path, provenance):
    run = uuid4().hex
    rows = [dict(status="started", run=run, runtime={"system": "Linux"}, **provenance),
            dict(status="prediction", run=run, job=provenance["job"]),
            dict(status="summary", run=run, job=provenance["job"], predictions=1, stalls=0, recoveries=0,
                 stream_stalled_at_end=False)]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


@unittest.skipUnless(HOST and SECONDS, "TINYROVER_HOST and TINYROVER_LIVE_MODEL_SECONDS (the VM run) not set")
class RealModels(unittest.TestCase):
    def test_real_worker_follows_approve_and_roll_back_and_refuses_bad_weights(self):
        import tinyrover_shadow_diag as D
        shadow, _replay, _policy = D.load_host(HOST)
        sys.path.insert(0, str(Path(HOST).resolve().parents[2]))       # candidate_store, beside the host tree
        import donkey_queue
        station = TL.HttpStation()
        tmp = tempfile.TemporaryDirectory()
        folder = Path(f"/run/user/{os.getuid()}/tinyrover-live-model-test-{os.getpid()}")
        try:
            root = Path(tmp.name) / "store"
            (root / "state").mkdir(parents=True)
            queue = donkey_queue.VisualQueue(root / "state" / "training.sqlite")
            store = TM.Store.__new__(TM.Store)          # candidates written like the queue's export
            store.root, store.db, store.files = root, queue.db, {}
            (root / "state" / "shadow-ready").mkdir()
            work = Path(tmp.name) / "keras"
            work.mkdir()
            jobs = {
                "A": store.candidate("A", keras_file(work / "a.keras", 11)),
                "B": store.candidate("B", keras_file(work / "b.keras", 22), labels=9),
                "C": store.candidate("C", b"PK\x03\x04 not really a keras archive"),
                "D": store.candidate("D", keras_file(work / "d.keras", 44, outputs=5)),
                "E": store.candidate("E", keras_file(work / "e.keras", 55)),
            }
            logs = Path(tmp.name) / "logs"
            logs.mkdir()

            def approve(name, cut=False):
                bundle = store.bundle(jobs[name])
                queue.approve_shadow(bundle, shadow_log(logs / f"{name}-{uuid4().hex}.jsonl",
                                                        shadow.verify_bundle(bundle)))
                if cut:     # the approved file is damaged after the approval (a partial copy)
                    weights = bundle / "donkey.keras"
                    weights.write_bytes(weights.read_bytes()[:4096])
            steps = [("unapproved", None, ("diagnostic", "no_approved", None)),
                     ("approve A", lambda: approve("A"), ("approved", None, "A")),
                     ("roll back", queue.rollback_shadow, ("diagnostic", "no_approved", None)),
                     ("approve A", lambda: approve("A"), ("approved", None, "A")),
                     ("approve B", lambda: approve("B"), ("approved", None, "B")),
                     ("roll back", queue.rollback_shadow, ("approved", None, "A")),
                     ("approve C", lambda: approve("C"), ("diagnostic", "unreadable", None)),
                     ("approve D", lambda: approve("D"), ("diagnostic", "wrong_shape", None)),
                     ("approve E cut", lambda: approve("E", cut=True), ("diagnostic", "sha_mismatch", None)),
                     ("approve B", lambda: approve("B"), ("approved", None, "B"))]
            names = {v: k for k, v in jobs.items()}
            L.touch(folder)
            cmd = [sys.executable, "-B", "-s", "-E", str(Path(L.__file__)), "--host", HOST, "--console",
                   f"http://127.0.0.1:{station.port}", "--out-dir", str(folder), "--seconds", str(SECONDS),
                   "--store", str(root)]
            env = dict(os.environ, TF_CPP_MIN_LOG_LEVEL="2", TF_NUM_INTRAOP_THREADS="2", TF_NUM_INTEROP_THREADS="2",
                       OMP_NUM_THREADS="2")
            started = time.monotonic()
            proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            p = P.LearnPanel("/home", learner=TP.Learner(TP.RESULT), live_read=lambda: L.read(folder),
                             live_start=lambda: "gate", diag_read=lambda: {"shadow": None, "still": None})
            p.show()
            p.act(("diag", None), 0)
            p.act(("live", None), 0)
            marks, t0, done, published, at = [], None, 0, None, {}
            while proc.poll() is None:
                t = time.monotonic() - started
                if published is None or t - published >= L.POINTER_EVERY:     # what live_step does on the Deck
                    published = t
                    L.publish(root, folder, lambda r, j: {"ok": True})
                L.touch(folder)
                p.live_step(t)
                meta = (p.live or {}).get("meta") or {}
                if t0 is None and meta.get("status") == "live":
                    t0 = t
                if t0 is not None and done < len(steps) and t - t0 >= done * STEP:
                    if steps[done][1]:
                        steps[done][1]()
                    at[done] = t
                    done += 1
                texts = []
                p.render(lambda x, y, text, *a: texts.append(text), lambda *a: None,
                         lambda k: home_theme.text(k, "zh"), TP.width_of, TP.COLORS)
                joined = " ".join(texts)
                marks.append({"t": round(t, 2), "status": meta.get("status"), "kind": meta.get("model_kind"),
                              "why": meta.get("model_why"), "job": names.get(meta.get("model_job")),
                              "sha": meta.get("model_sha256"), "judged": meta.get("judged_sha256"),
                              "approved_mark": "【已批准模型】" in joined, "no_approved_mark": "无已批准模型" in joined,
                              "rejected_mark": "已批准模型未加载" in joined, "version_mark": "标签版本" in joined})
                time.sleep(P.LIVE_REFRESH)
            out, err = proc.communicate(timeout=30)
            self.assertEqual(proc.returncode, 0, err.decode()[-3000:])
            summary = json.loads((folder / L.SUMMARY).read_text())
            events = [json.loads(x) for x in (folder / L.EVENTS).read_text().splitlines()]
            report = {"seconds": summary["seconds"], "predictions": summary["predictions"],
                      "switches": summary["switches"], "requests": summary["requests"],
                      "action_commands_sent": summary["action_commands_sent"], "station_bad": station.bad,
                      "first_live_s": t0, "steps": []}
            for i, (name, _fn, want) in enumerate(steps):
                if i not in at:
                    self.fail(f"step {name} never ran (worker too slow?)")
                end = at.get(i + 1, at[i] + STEP)
                window = [m for m in marks if at[i] <= m["t"] < end]
                state = lambda m: (m["kind"], m["why"], m["job"])
                reached = next((m["t"] for m in window if state(m) == want), None)
                settled = [state(m) for m in window if reached is not None and m["t"] >= reached]
                report["steps"].append({"step": name, "want": list(want),
                                        "switch_s": None if reached is None else round(reached - at[i], 2),
                                        "held": bool(settled) and set(settled) == {want}})
            print("LIVE_MODEL_RECEIPT " + json.dumps(report, sort_keys=True), flush=True)
            Path(os.environ.get("TINYROVER_LIVE_RECEIPT", os.devnull)).write_text(json.dumps(report, sort_keys=True))
            for s in report["steps"]:
                self.assertIsNotNone(s["switch_s"], s)
                self.assertLess(s["switch_s"], 6, s)          # within a few seconds, on a shared VM
                self.assertTrue(s["held"], s)
            for m in marks:
                if m["status"] == "live":
                    self.assertEqual(m["judged"], m["sha"], m)          # never a mixed state
                if m["kind"] == "approved":
                    self.assertTrue(m["approved_mark"] and m["version_mark"] and not m["no_approved_mark"], m)
                if m["kind"] == "diagnostic" and m["why"] == "no_approved":
                    self.assertTrue(m["no_approved_mark"] and not m["approved_mark"], m)
                if m["kind"] == "diagnostic" and m["why"] in ("unreadable", "wrong_shape", "sha_mismatch"):
                    self.assertTrue(m["rejected_mark"] and not m["approved_mark"], m)
            self.assertEqual(summary["action_commands_sent"], 0)
            self.assertEqual(set(summary["requests"]) - {"GET /", "GET /state", "GET /image"}, set())
            self.assertEqual(station.bad, [])
            self.assertGreaterEqual(sum(e["status"] == "model_switched" for e in events), 8)
            self.assertEqual([n for n in os.listdir(folder) if n.startswith(".model-")], [])
        finally:
            station.close()
            for name in os.listdir(folder) if folder.exists() else ():
                try:
                    (folder / name).unlink()
                except OSError:
                    pass
            try:
                folder.rmdir()
            except OSError:
                pass
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
