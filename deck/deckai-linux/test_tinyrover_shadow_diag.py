"""The diagnostic shadow wrapper, the still reader and Codex's viewer against a fake station (offline).

Needs TINYROVER_HOST: the TinyRover-Learn host/ directory (aa660b8 or the pinned fec654b plus donkey_shadow_view.py),
and numpy + pillow. The real diagnostic-model test also needs tensorflow/keras (else it is skipped).
"""
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tinyrover_shadow_diag as D  # noqa: E402
import tinyrover_still as STILL  # noqa: E402

HOST = os.environ.get("TINYROVER_HOST")
TOKEN = "0123456789abcdef0123456789abcdef"
BAD_SEQ = 5      # this frame's advertised sha256 is wrong


def jpeg(seq):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (320, 240), ((seq * 37) % 256, 90, 140)).save(buf, "JPEG", quality=80)
    return buf.getvalue()


class FakeStation:
    """GET /, /state, /image like station.py's loopback console; everything else is recorded and refused."""

    def __init__(self, period=0.15):
        self.bad, self.gets, self.seq, self.ms = [], [], 0, 100_000
        self.lock = threading.Lock()
        self.advance()
        station = self

        class H(BaseHTTPRequestHandler):
            def reply(self, code, body=b"", headers=()):
                self.send_response(code)
                for k, v in headers:
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                station.gets.append(self.path)
                if self.path == "/":
                    return self.reply(200, b"<script>const h={'X-Station':'" + TOKEN.encode() + b"'}</script>")
                if self.headers.get("X-Station") != TOKEN:
                    return self.reply(403)
                with station.lock:
                    frame, pic = dict(station.frame), station.pic
                if self.path == "/state":
                    return self.reply(200, json.dumps({"frame": frame, "seq": frame["seq"], "camera": "live",
                                                       "drive": False}).encode())
                if self.path == "/image":
                    return self.reply(200, pic, [("X-Frame", str(frame["seq"]))])
                station.bad.append("GET " + self.path)
                return self.reply(409)

            def other(self):
                station.bad.append(self.command + " " + self.path)
                self.reply(409)
            do_POST = do_PUT = do_DELETE = other

            def log_message(self, *_):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        self.stop = threading.Event()
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

        def tick():
            while not self.stop.wait(period):
                self.advance()
        threading.Thread(target=tick, daemon=True).start()

    def advance(self):
        with self.lock:
            self.seq += 1
            self.ms += 150
            pic = jpeg(self.seq)
            sha = hashlib.sha256(pic).hexdigest() if self.seq != BAD_SEQ else "0" * 64
            self.pic = pic
            self.frame = {"type": "frame", "epoch": "a1b2c3d4e5f60718", "session": 12345, "seq": self.seq,
                          "fresh": "fresh", "age_upper_ns": 20_000_000, "sha256": sha, "active": "STOP",
                          "mode": "LOCK", "arm": 0, "ms": self.ms, "capture_us": self.ms * 1000,
                          "imu_ok": True, "imu": [[self.ms - 5, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]], "imu_drop": 0,
                          "tilt": False, "hit": False, "front": [412, self.ms - 30], "rear": [-1, self.ms - 40],
                          "sonar": [800, self.ms - 100]}

    def close(self):
        self.stop.set()
        self.http.shutdown()
        self.http.server_close()


def fake_predict(pic):
    """Confident F on even pictures, flat (falls back to STOP) on odd ones."""
    from PIL import Image
    red = Image.open(io.BytesIO(pic)).getpixel((10, 10))[0]
    if ((red // 37) % 2) == 0:
        return [0.02, 0.9, 0.01, 0.01, 0.02, 0.01, 0.01, 0.01, 0.01]
    return [1 / 9] * 9


class FrameFreshness(unittest.TestCase):
    def observe_at(self, ticks, predict):
        class Console:
            def state(self):
                return {"drive": False, "frame": {"type": "frame", "epoch": "boot", "session": 1, "seq": 7,
                        "active": "STOP", "fresh": "fresh", "age_upper_ns": 10, "sha256": "matches"}}

            def image(self):
                return 7, b"jpeg"

        return D.observe(Console(), predict, None, ("STOP", "F"), 0.8, 100,
                         lambda _: "matches", clock=iter(ticks).__next__)[1]

    def test_frame_can_expire_during_download(self):
        def predict(_):
            self.fail("an expired frame reached the model")
        event = self.observe_at((100, 190), predict)
        self.assertEqual(event["status"], "stale_frame")
        self.assertNotIn("action", event)

    def test_frame_can_expire_during_inference(self):
        event = self.observe_at((100, 140, 190), lambda _: [0.05, 0.95])
        self.assertEqual(event["status"], "stale_frame")
        self.assertNotIn("action", event)

    def test_fresh_result_is_preserved_and_invalid_probabilities_are_refused(self):
        event = self.observe_at((100, 140, 189), lambda _: [0.05, 0.95])
        self.assertEqual((event["status"], event["action"]), ("prediction", "F"))
        with self.assertRaisesRegex(ValueError, "invalid CNN"):
            self.observe_at((100, 140, 189), lambda _: [float("nan"), 0.95])


@unittest.skipUnless(HOST, "TINYROVER_HOST not set")
class ShadowDiag(unittest.TestCase):
    def setUp(self):
        self.station = FakeStation()
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name)

    def tearDown(self):
        self.station.close()
        self.tmp.cleanup()

    def lines(self, path):
        return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]

    def check_common(self, rows, summary):
        preds = [r for r in rows if r["status"] == "prediction"]
        self.assertGreaterEqual(len(preds), 5)
        self.assertTrue(all(r["model_label"] == D.MODEL_LABEL for r in rows))
        for r in preds:
            for k in ("epoch", "session", "seq", "hash_ok", "action_zh", "conf", "raw_top1", "fallback", "t_utc"):
                self.assertIn(k, r)
            self.assertTrue(r["hash_ok"])
            self.assertEqual(r["fallback"], r["conf"] < 0.80)
            self.assertEqual(r["action"], "STOP" if r["fallback"] else r["raw_top1"])
            self.assertEqual(r["action_zh"], D.ZH[r["action"]])
        seqs = [r["seq"] for r in preds]
        self.assertEqual(seqs, sorted(set(seqs)))
        self.assertEqual(summary["action_commands_sent"], 0)
        self.assertEqual(set(summary["requests"]), {"GET /", "GET /state", "GET /image"})
        self.assertEqual(self.station.bad, [])
        self.assertTrue(set(self.station.gets) <= set(D.READS))
        self.assertEqual(summary["drive_seen"], ["False"])
        self.assertEqual(summary["active_seen"], ["STOP"])
        self.assertFalse(list(self.out.rglob("*.jpg")))

    def test_wrapper_fake_model_hash_and_fallback(self):
        log = self.out / "run.jsonl"
        summary = D.run(HOST, self.station.url, log, 2.5, predict=fake_predict, model_sha="test", allowed=())
        rows = self.lines(log)
        self.check_common(rows, summary)
        self.assertEqual(summary["hash_mismatch"], 1)
        mismatch = [r for r in rows if r["status"] == "frame_hash_mismatch"]
        self.assertEqual([(r["seq"], r["hash_ok"]) for r in mismatch], [(BAD_SEQ, False)])
        self.assertGreater(summary["fallbacks"], 0)
        self.assertGreater(summary["by_action"]["F"], 0)
        self.assertEqual(summary["fallbacks"] + summary["by_action"]["F"], summary["predictions"])

    def test_refuses_any_other_request(self):
        import donkey_shadow
        counts = {}
        console = D.guarded_console(donkey_shadow, self.station.url, counts)
        with self.assertRaises(PermissionError):
            console.get("/input?a=F")
        from urllib.request import Request
        with self.assertRaises(PermissionError):
            console.opener.open(Request(self.station.url + "/input?a=F", method="POST"))
        self.assertEqual(counts, {"refused": 2})
        self.assertEqual(self.station.bad, [])
        self.assertEqual(self.station.gets, [p for p in self.station.gets if p == "/"])

    def test_out_path_must_be_ssd_or_run_user(self):
        with self.assertRaises(ValueError):
            D.check_out("/home/deck/x.jsonl")
        with self.assertRaises(ValueError):
            D.check_out("/run/media/mmcblk0p1/x.jsonl")

    def test_still_reader(self):
        log = self.out / "still.jsonl"
        summary = STILL.run(HOST, self.station.url, log, 1.5, allowed=())
        rows = self.lines(log)[:-1]
        self.assertGreaterEqual(len(rows), 5)
        self.assertTrue(summary["active_all_stop"])
        self.assertEqual(summary["imu_ready"], len(rows))
        self.assertEqual((summary["tilt"], summary["crash"]), (0, 0))
        self.assertEqual(summary["front"]["valid"], len(rows))
        self.assertEqual((summary["front"]["mm_min"], summary["front"]["age_ms_max"]), (412, 30))
        self.assertEqual(summary["rear"]["valid"], 0)
        self.assertEqual(rows[0]["front"]["age_ms"], 30)
        self.assertEqual(summary["action_commands_sent"], 0)
        self.assertEqual(set(summary["requests"]), {"GET /", "GET /state"})
        self.assertEqual(self.station.bad, [])

    @unittest.skipUnless(HOST and (Path(HOST or ".") / "donkey_shadow_view.py").is_file(), "no viewer")
    def test_viewer_reads_wrapper_log(self):
        log = self.out / "run.jsonl"
        D.run(HOST, self.station.url, log, 1.5, predict=fake_predict, model_sha="test", allowed=())
        view = subprocess.Popen([sys.executable, "-I", str(Path(HOST) / "donkey_shadow_view.py"), "serve", str(log),
                                 "--port", "0", "--model-label", "label-from-cli"],
                                stdout=subprocess.PIPE, text=True)
        try:
            url = view.stdout.readline().strip()
            page = urllib.request.urlopen(url, timeout=5).read().decode()
            self.assertIn("TinyRover", page)
            got = json.loads(urllib.request.urlopen(url + "events", timeout=5).read())
            self.assertEqual(got["model"], D.MODEL_LABEL)      # the log's own label wins
            preds = [e for e in got["events"] if e["status"] == "prediction"]
            self.assertTrue(preds and all(e["confidence"] == e["conf"] and e["action_zh"] for e in preds))
            self.assertTrue(any(e["status"] == "frame_hash_mismatch" for e in got["events"]))
        finally:
            view.terminate()
            view.wait(5)
            view.stdout.close()

    def test_real_diagnostic_weights(self):
        try:
            import tensorflow  # noqa: F401
        except ImportError:
            self.skipTest("no tensorflow")
        log = self.out / "real.jsonl"
        summary = D.run(HOST, self.station.url, log, 6, allowed=())
        rows = self.lines(log)
        self.assertRegex(rows[0]["model_sha256"], "^[0-9a-f]{64}$")
        self.check_common(rows, summary)
        print("\nREAL_DIAG", json.dumps({k: summary[k] for k in (
            "predictions", "by_action", "by_raw_top1", "fallbacks", "conf", "hash_mismatch", "requests",
            "action_commands_sent", "inference_p95_ms")}), rows[0]["model_sha256"][:16], flush=True)


if __name__ == "__main__":
    unittest.main()
