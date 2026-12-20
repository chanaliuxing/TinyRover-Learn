import io
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
from donkey_shadow import Console, ShadowMetrics, observe


class ShadowTest(unittest.TestCase):
    def test_prediction_deduplicates_frames_and_rejects_stale_input(self):
        jpeg = io.BytesIO()
        Image.new("L", (320, 240), 80).save(jpeg, "JPEG")
        telemetry = {"type": "frame", "epoch": "boot", "session": 2, "seq": 9,
                     "fresh": "fresh", "age_upper_ns": 1_000_000}
        console = Mock()
        console.state.return_value = {"frame": telemetry}
        console.image.return_value = (9, jpeg.getvalue())
        model = Mock(return_value=np.array([[0.02, 0.98, 0, 0, 0, 0, 0, 0, 0]]))
        key, event = observe(console, model, None)
        self.assertEqual((event["status"], event["action"]), ("prediction", "F"))
        self.assertEqual(observe(console, model, key), (key, None))
        model.assert_called_once()
        telemetry.update(seq=10, fresh="expired")
        self.assertEqual(observe(console, model, key)[1]["status"], "stale_frame")
        model.assert_called_once()

    def test_stream_silence_is_reported_once_and_ends_on_a_fresh_prediction(self):
        metrics = ShadowMetrics(0)
        frame = dict(status="prediction", epoch="old", session=2, seq=3,
                     inference_ms=8, frame_age_upper_ms=70)
        self.assertEqual(metrics.record(frame, 100_000_000), [])
        # A repeated frame produces no observation even though HTTP still answers.
        self.assertEqual(metrics.record(None, 900_000_000), [])
        self.assertEqual(metrics.record(None, 1_100_000_000),
                         [dict(status="stream_stalled", silence_ms=1000)])
        self.assertEqual(metrics.record(dict(status="console_unavailable"), 1_500_000_000), [])
        self.assertEqual(metrics.record(dict(status="stale_frame"), 1_700_000_000), [])
        resumed = dict(frame, epoch="new", session=3, seq=1, inference_ms=10, frame_age_upper_ms=90)
        self.assertEqual(metrics.record(resumed, 2_100_000_000),
                         [dict(status="stream_recovered", silence_ms=2000,
                               epoch="new", session=3, seq=1)])
        report = metrics.summary(2_200_000_000)
        self.assertEqual((report["predictions"], report["stalls"], report["recoveries"]), (2, 1, 1))
        self.assertFalse(report["stream_stalled_at_end"])
        self.assertEqual(report["longest_stall_ms"], 2000)
        self.assertEqual(report["inference_p95_ms"], 9.9)
        self.assertEqual(report["frame_age_upper_p95_ms"], 89)

    def test_console_client_only_reads_loopback(self):
        with self.assertRaises(ValueError):
            Console("http://rover.example.com:8787")
        console = Console("http://127.0.0.1:8787")
        console.opener = Mock()
        console.get("/state")
        request = console.opener.open.call_args.args[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.full_url, "http://127.0.0.1:8787/state")


if __name__ == "__main__":
    unittest.main()
