"""Color must survive station validation, reviewed labels and Donkey ingestion."""
import io
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'host'))
from station import validate_image
from donkey_replay import dataset, preprocess
from test_donkey_replay import write_demonstration


def sample(mode='RGB', size=(320, 240), fmt='JPEG'):
    buf = io.BytesIO()
    im = Image.new('RGB', size, (222, 115, 19))
    im.convert(mode).save(buf, fmt, quality=65)
    return buf.getvalue()


class ColorPipeline(unittest.TestCase):
    def test_wire_modes_and_invalid_frames(self):
        self.assertEqual(validate_image(sample()), 'RGB')
        self.assertEqual(validate_image(sample('L')), 'L')
        for image in (sample('CMYK'), sample(size=(160, 120)), sample()[:-2], sample(fmt='PNG')):
            with self.assertRaises(ValueError):
                validate_image(image)

    def test_training_keeps_rgb_and_excludes_bench(self):
        jpeg = sample()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_demonstration(root/'drive', 'train', 'demo', 'STOP', jpeg)
            write_demonstration(root/'static', 'bench', 'bench', 'STOP', jpeg)
            training, evaluation = dataset(root)
            self.assertEqual((len(training), len(evaluation)), (1, 0))
            self.assertEqual(training[0]['jpeg'], jpeg)
            tensor = preprocess(training[0]['jpeg'])
            self.assertEqual(tensor.shape, (120, 160, 3))
            np.testing.assert_allclose(tensor[0, 0]*255, [222, 115, 19], atol=5)


class LatencyTests(unittest.TestCase):
    def test_stages_and_expired_frames(self):
        from stream_latency import summarize
        row = dict(type="frame", seq=1, send_us=140000, capture_us=20000, ingress_ns=1000000000,
                   logged_ns=1003000000, fresh="fresh", age_upper_ns=210000000, jpeg_us=68000)
        second = dict(row, seq=2, ingress_ns=1100000000, logged_ns=1103000000,
                      fresh="expired", age_upper_ns=300000000)
        result = summarize([row, dict(type="state"), second])
        self.assertEqual((result["fps"], result["fresh_pct"]), (10, 50))
        self.assertEqual(result["remainder_upper_ms"]["p50"], 90)
        self.assertEqual(result["jpeg_ms"]["p50"], 68)
        self.assertEqual(result["ingress_to_log_ms"]["p50"], 3)
        with self.assertRaises(ValueError):
            summarize([second, row])


class PreviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_after_waits_for_written_frame_and_rejects_drive(self):
        import asyncio
        import hashlib
        from types import SimpleNamespace
        from unittest.mock import Mock
        import mac_preview
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            args = SimpleNamespace(models=path / 'models', shadow=None, allow_drive=False)
            watch = mac_preview.Watch(args, b'x' * 32)
            watch.preview = 18788
            watch.run = Mock(d=path)
            watch.frames.append(dict(seq=11))
            req = SimpleNamespace(host='127.0.0.1:18788', method='GET', path='/frame',
                                  query={'after': '11'})
            waiter = asyncio.create_task(watch.dashboard(req))
            await asyncio.sleep(0)
            self.assertFalse(waiter.done())
            jpeg = sample()
            (path / '12.jpg').write_bytes(jpeg)
            watch.pic = jpeg
            frame = dict(type='frame', seq=12, active='STOP', jpeg_mode='RGB',
                         ingress_ns=mac_preview.station.clock(), sha256=hashlib.sha256(jpeg).hexdigest())
            frame.update(battery=[42, 3900], charging=1, vbus=1, backlight=0)
            watch.frames.append(frame)
            watch.write(frame)
            result = await waiter
            self.assertEqual(result.headers['X-Seq'], '12')
            self.assertEqual(result.body, jpeg)
            self.assertEqual(result.headers['X-Battery-Pct'], '42')
            self.assertEqual(result.headers['X-Charging'], '1')
            frame['ingress_ns'] -= 600000000
            with self.assertRaises(mac_preview.web.HTTPServiceUnavailable):
                await watch.dashboard(req)
            with self.assertRaises(PermissionError):
                await watch.send('HOLD', action='F')


class PowerTelemetry(unittest.TestCase):
    def test_supply_and_charge_are_independent(self):
        from mac_preview import power_headers
        for pct, charging, vbus in [(0, 1, 1), (100, 0, 1), (19, 0, 0)]:
            self.assertEqual(power_headers(dict(battery=[pct, 3890], charging=charging, vbus=vbus)),
                             {'X-Battery-Pct': str(pct), 'X-Charging': str(charging),
                              'X-Vbus': str(vbus)})

    def test_missing_or_invalid_measurements_are_unknown(self):
        from mac_preview import power_headers
        for battery in (None, [], [101, 3900], [55, -1], [False, 3900], ['25', 3900]):
            self.assertEqual(power_headers(dict(battery=battery, charging=3)),
                             {'X-Battery-Pct': '-1', 'X-Charging': '-1', 'X-Vbus': '-1'})


class SensorTelemetry(unittest.TestCase):
    def test_missing_invalid_stale_and_wrap(self):
        from mac_preview import sensor_headers
        m = dict(ms=400, front=[-1, 0], rear=[-1, 350], sonar=[510, 50], imu_ok=1, hub=0)
        self.assertEqual(sensor_headers(m), {
            "X-Front": "absent", "X-Rear": "invalid", "X-Sonar": "stale",
            "X-Imu": "ok", "X-Hub": "0"})
        m.update(ms=15, front=[209, 0xfffffff0], rear=[128, 12], hub=112, tilt=1)
        h = sensor_headers(m)
        self.assertEqual([h['X-Front'], h['X-Rear'], h['X-Imu']], ['209', '128', 'tilt'])
        m.update(ms=232, imu_ok=0, tilt=0)
        self.assertEqual(sensor_headers(m)['X-Rear'], 'stale')
        self.assertEqual(sensor_headers(m)['X-Imu'], 'stale')
