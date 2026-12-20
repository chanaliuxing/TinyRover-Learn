"""End-to-end software acceptance with only synthetic images and a loopback camera."""

import contextlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
import time

import numpy as np
from PIL import Image

from test_donkey_replay import ACTIONS, write_demonstration
from donkey_queue import VisualQueue
from policy import digest

FREQUENCIES = [(0, 1), (1, 0), (1, 1), (0, 2), (2, 0), (2, 1), (1, 2), (2, 2), (1, -1)]
SHADOW = Path(__file__).resolve().parents[1] / "host/donkey_shadow.py"
X, Y = np.meshgrid(np.arange(320), np.arange(240))


def make_route(data, name, split, count):
    world = int(name[-1])
    for i, (action, (kx, ky)) in enumerate(zip(ACTIONS, FREQUENCIES, strict=True)):
        for take in range(count):
            noise = np.random.default_rng(1000 * world + 50 * i + take).normal(0, 3, X.shape)
            phase = .12 * take + .085 * world
            waves = np.sign(np.cos((kx * X + ky * Y) * np.pi / 12 + phase))
            pixels = np.clip(125 + 95 * waves + noise, 0, 255).astype(np.uint8)
            output = io.BytesIO()
            Image.fromarray(pixels).save(output, "JPEG", quality=94)
            write_demonstration(data / f"{name}-{action}-{take}", split, name, action, output.getvalue())


def record_shadow(bundle, jpeg, log):
    image_hash = digest(jpeg)
    started = None

    class Camera(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            nonlocal started
            if self.path == "/":
                started = time.monotonic()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"'X-Station':'0123456789abcdef0123456789abcdef'")
                return
            elapsed = time.monotonic() - started
            session = 1 if elapsed < 2.1 else 2
            seq = 5 if .7 <= elapsed < 2.1 else int(elapsed * 8) + 1
            if self.path == "/state":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"frame": dict(
                    type="frame", epoch="synthetic", session=session, seq=seq,
                    fresh="fresh", age_upper_ns=1_000_000, sha256=image_hash,
                )}).encode())
            elif self.path == "/image":
                self.send_response(200)
                self.send_header("X-Frame", str(seq))
                self.end_headers()
                self.wfile.write(jpeg)
            else:
                self.send_error(404)

    with HTTPServer(("127.0.0.1", 0), Camera) as server, log.open("wb") as output:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            subprocess.run([sys.executable, str(SHADOW), str(bundle), "--seconds", "4",
                            "--console", f"http://127.0.0.1:{server.server_port}"],
                           stdout=output, check=True, timeout=45)
        finally:
            server.shutdown()
            thread.join()


def main():
    with tempfile.TemporaryDirectory(prefix="tinyrover-software-loop-") as tmp:
        root = Path(tmp)
        data = root / "captures"
        data.mkdir()
        for name, split, count in [
            ("train1", "train", 12), ("train2", "train", 12),
            ("old3", "eval", 3), ("new4", "eval", 3),
        ]:
            make_route(data, name, split, count)
        routes = {"old": ["old3"], "new": ["new4"]}
        with contextlib.closing(VisualQueue(root / "q.sqlite")) as queue:
            initial = queue.submit(data, routes, follow_latest=True)["job"]
            assert queue.work(data)["decision"] == "improved"
            assert queue.stage_shadow(initial, root / "ready")
            bundle = root / "ready" / initial
            first_report = json.loads((bundle / "report.json").read_bytes())

            make_route(data, "train5", "train", 4)
            later = queue.submit(data, routes, follow_latest=True)["job"]
            result = queue.work(data)
            assert result["decision"] == "tie_only"
            assert queue.shadow_jobs() == [initial]
            assert queue.submit(data, routes, follow_latest=True)["job"] == later
            queue.export(later, root / "second")
            later_report = json.loads((root / "second/report.json").read_bytes())
            assert later_report["training"] == "lora_folded"
            assert later_report["reference"]["job"] == initial

            log = root / "shadow.jsonl"
            record_shadow(bundle, (data / "new4-STOP-0/1.jpg").read_bytes(), log)
            assert queue.review_state()["job"] is None
            approval = queue.approve_shadow(bundle, log)
            stats = approval["evidence"]["summary"]
            assert approval["job"] == initial and stats["stalls"] == stats["recoveries"] == 1
            assert queue.rollback_shadow()["job"] is None
            print(json.dumps(dict(
                scope="synthetic_software_only",
                new_route_correct={name: result["correct"]
                                   for name, result in first_report["by_route"]["new"].items()},
                missed_stop=first_report["results"]["donkey_cnn"]["missed_stop"],
                incremental_result=later_report["status"],
                retained_train_examples=later_report["train"],
                shadow_predictions=stats["predictions"], shadow_recoveries=stats["recoveries"],
                explicit_approval_and_rollback=True,
            )))


if __name__ == "__main__":
    main()
