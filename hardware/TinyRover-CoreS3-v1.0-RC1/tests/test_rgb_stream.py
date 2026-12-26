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
