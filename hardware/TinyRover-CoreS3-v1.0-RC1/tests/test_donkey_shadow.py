import io
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
from donkey_shadow import Console, observe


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
