"""Synthetic identity fixtures. No files, cameras, profiles, model weights or microphones."""
import hashlib
import io
import math
import threading
from types import SimpleNamespace

import numpy as np
from PIL import Image
from avatar import speaker_id as speaker
import rover_faces as faces
from summon_hint import Associated, Hints, Trial
from depth_view import EYE, FOCAL, PITCH
from policy import camera_rotation

OWNER, OTHER = "p-00000001", "p-00000002"


def top_height(metres):
    return EYE + metres * math.tan(math.atan(120 / FOCAL) - PITCH)


def vector(index, take=0):
    result = np.zeros(speaker.DIM)
    result[index] = 1.
    result[10+take] = .03
    return speaker.unit(result.tolist())


class Enrolled:
    def __init__(self):
        self.pending = {}
        self.rows = [dict(id=key, name=str(i), prints=[vector(i, k) for k in range(5)])
                     for i, key in enumerate((OWNER, OTHER))]

    def read(self):
        return speaker.checked(dict(schema=1, model=speaker.MODEL_SHA256, people=self.rows))


class Family(faces.Family):
    """Override storage only. Use original matching, quality and age checks."""
    def _read(self):
        return self.rows

    def _write(self, rows):
        raise AssertionError("no enrolment during a summons")


class Scene:
    """Arbitrary stable tracker handle, obtained by the detector, not from the speaker."""
    def __init__(self, *, simulate=False, rotation=0, track="box-137"):
        self.now = 200_000_000
        self.track = track
        mount = "inverted" if rotation == 0 else "normal"
        self.rotation = camera_rotation(dict(camera_mount=mount, device="Rover-Synthetic"))
        self.camera, self.session = 17, "a"*32
        self.nonce = "b"*32
        self.permit = Trial(self.session, self.nonce, self.camera, rotation, OWNER, 0, 10_000_000_000) if simulate else None
        self.members = Enrolled()
        self.frames_of_audio = 50
        self.speaker, self.face, self.solo = 0, 0, True
        self.stopped = True
        self.standing = self.crowd = self.displaced = self.mixed = self.repeat = False
        self.during = None
        self.model = speaker.Extractor.__new__(speaker.Extractor)
        self.model.lock = threading.Lock()
        self.model.engine = SimpleNamespace(
            create_stream=lambda: SimpleNamespace(accept_waveform=lambda *_: None, input_finished=lambda: None),
            compute=lambda stream: vector(self.speaker, 6))
        self.family = Family("unused", Associated(self, self.bodies), clock=lambda: self.now)
        self.family.rows = {OWNER: np.eye(128)[0], OTHER: np.eye(128)[1]}
        self.hints = Hints(self.members, self.family, self.model, self.alone, self.current, lambda: self.stopped)

    def current(self):
        p = self.permit
        if p and (self.camera, self.rotation, self.session, self.nonce) == (p.camera, p.rotation, p.session, p.nonce):
            return p

    def samples(self):
        t = np.arange(self.frames_of_audio * speaker.FRAME)
        tone = np.sin(t/7) + (.16*np.sin(t/3) if self.mixed else 0)
        return (tone*3000).astype("<i2").tobytes()

    def alone(self, pcm):
        # Synthetic ground truth, NOT an acoustic mixture detector.
        return self.solo and not self.mixed and pcm == self.samples()

    def wall(self):
        return 100 + self.now / 1e9

    def locate(self, image):
        # Positive fixtures assume a face artificially in view. A standing
        # adult's face is actually above the upper edge at this distance.
        if self.standing and top_height(2.4) < 1.45:
            raise faces.Unclear("no_face")
        if image.getpixel((6, 6))[0] < 180:
            raise faces.Unclear("wrong_orientation")
        return faces.REFERENCE + [104, -26]

    def encode(self, patch):
        return np.eye(128)[self.face]

    def bodies(self, image):
        left = 10 if self.displaced else 105
        return [(self.track, left, 0, left+110, 174)] * (2 if self.crowd else 1)

    def frames(self):
        for i in range(3):
            self.now += 120_000_000
            if self.during:
                self.during(self, i)
            rng = np.random.default_rng(10 if self.repeat else i)
            pixels = rng.integers(0, 256, (240, 320, 3), dtype=np.uint8)
            pixels[:16, :16], pixels[-16:, -16:] = 255, 0
            out = io.BytesIO()
            Image.fromarray(pixels[::-1, ::-1] if self.rotation == 180 else pixels).save(out, "JPEG")
            data = out.getvalue()
            yield data, dict(seq=i+1, ingress_ns=self.now, age_upper_ns=10_000_000, session=self.camera,
                             fresh="fresh", jpeg_mode="RGB", sha256=hashlib.sha256(data).hexdigest())
