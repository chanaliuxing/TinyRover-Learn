"""Private pipe worker. One pinned CPU model, in-memory JPEG input, no tracking or control."""
import hashlib
import io
from pathlib import Path
import sys

import numpy as np
from PIL import Image
from spotter import worker

MODEL = "fc5d9cc5d7b3939e863b814dead41ec4260f1014396e4af26c114ccbc66074d0"


def decode(output):
    if output.shape != (1, 84, 2100) or not np.isfinite(output).all():
        raise ValueError("model output")
    rows = output[0].T
    people = []
    for row in sorted(rows[rows[:, 4] >= .25], key=lambda x: -x[4]):
        if row[4:].argmax() != 0:
            continue
        x, y, w, h, score = map(float, row[:5])
        left, right = max(0., x-w/2), min(320., x+w/2)
        top, bottom = max(0., y-h/2-40), min(240., y+h/2-40)
        if left >= right or top >= bottom:
            raise ValueError("empty person")
        for _, _, a, b, c, d in people:
            area = max(0, min(c, right)-max(a, left))*max(0, min(d, bottom)-max(b, top))
            if area > .70*((c-a)*(d-b)+(right-left)*(bottom-top)-area):
                break
        else:
            people.append(("person", score, left, top, right, bottom))
            if len(people) == 2:  # Ambiguous even if only one passes the stronger reporting threshold.
                break
    return people


def load(path):
    import onnxruntime as ort
    model = Path(path).read_bytes()
    if hashlib.sha256(model).hexdigest() != MODEL:
        raise ValueError("unexpected model")
    options = ort.SessionOptions()
    options.intra_op_num_threads = options.inter_op_num_threads = 1
    session = ort.InferenceSession(model, options, providers=["CPUExecutionProvider"])

    def detect(packet):
        # First byte is orientation from the host's trusted camera settings.
        with Image.open(io.BytesIO(packet[1:]), formats=["JPEG"]) as image:
            if image.size != (320, 240) or image.mode != "RGB" or packet[0] not in (0, 1):
                raise ValueError("unexpected frame")
            if packet[0]:
                image = image.transpose(Image.Transpose.ROTATE_180)
            x = np.full((1, 3, 320, 320), 114, np.float32)
            x[0, :, 40:280] = np.asarray(image).transpose(2, 0, 1)
        return decode(session.run(None, {"images": x/255})[0])
    return detect


if __name__ == "__main__":
    worker(load(sys.argv[1]))
