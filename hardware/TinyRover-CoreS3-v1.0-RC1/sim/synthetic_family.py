"""Synthetic identity fixtures. No files, cameras, profiles, model weights or microphones."""
import hashlib
import io
import math
import secrets
import threading
from types import SimpleNamespace

import numpy as np
from PIL import Image
from avatar import speaker_id as speaker
import rover_faces as faces
from summon_hint import Associated, Hints, Trial, roster
from depth_view import EYE, FOCAL, PITCH, GROUND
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
        self.revision = 1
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
    def __init__(self, *, simulate=False, marked=False, rotation=0, track="box-137"):
        self.now = 200_000_000
        self.track = track
        mount = "inverted" if rotation == 0 else "normal"
        self.rotation = camera_rotation(dict(camera_mount=mount, device="Rover-Synthetic"))
        self.camera, self.session = 17, "a"*32
        self.nonce = "b"*32
        self.generation = 1
        self.coat = None
        self.marked, self.badges = marked, {}
        self.quality, self.unclear = 84, False
        self.metres, self.locate_calls = 2.4, 0
        self.occluded = self.indistinct = False
        self.permit = None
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
        self.family.revision = 1
        self.hints = Hints(self.members, self.family, self.model, self.alone, self.current, lambda: self.stopped)

        if simulate:
            self.grant()

    def grant(self):
        # Per-attempt, never wrap. The renderer has its own supply of patterns
        # on one synthetic garment. It does not read what the decoder expects.
        series = {}
        while len(series) < 320:
            series[secrets.token_bytes(4)] = None
        self.badges = {0: tuple(series)} if self.marked else {}
        self.permit = Trial(self.session, self.nonce, self.camera, self.rotation, OWNER,
                            0, 10_000_000_000, roster(self.members, self.family), tuple(series))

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
        self.locate_calls += 1
        # Assume the standing face extends from 1.45 to 1.65 m. Projection
        # in image rows follows the camera pitch. Partial faces are unusable.
        if self.metres <= 0:
            raise faces.Unclear("no_face")
        if self.standing:
            rows = [120 + FOCAL*math.tan(math.atan((EYE-height)/self.metres)-PITCH)
                    for height in (1.45, 1.65)]
            if top_height(self.metres) < 1.65 or min(rows) < 0 or abs(rows[1]-rows[0]) < 64:
                raise faces.Unclear("no_face")
        if image.getpixel((6, 6))[0] < 180:
            raise faces.Unclear("wrong_orientation")
        return .76*faces.REFERENCE + [117, -31]

    def encode(self, patch):
        return np.eye(128)[self.face]

    def bodies(self, image):
        # In this fixture only, green edges represent the synthetic silhouette.
        # Infer the enclosing box from this exact oriented image. No member ID.
        r, g, b = np.asarray(image, dtype=int).transpose(2, 0, 1)
        y, x = np.nonzero((g-r > 90) & (g-b > 90))
        if len(x) < 100:
            return []
        box = int(x.min()), int(y.min()), int(x.max()+1), int(y.max()+1)
        return [(self.track, self.generation, *box)] * (2 if self.crowd else 1)

    def sample(self, seq, capture, x=160, bottom=None):
        if bottom is None:
            bottom = int(np.argmin(abs(GROUND-self.metres)))
        x = 64 if self.displaced else round(x)
        rnd = np.random.default_rng(10 if self.repeat else seq)
        pixels = np.repeat(rnd.integers(0, 256, (240, 320, 1), dtype=np.uint8), 3, 2)
        pixels[:16, :16], pixels[-16:, -16:] = 255, 0
        if not self.occluded:
            pixels[:bottom, x-55:x-47] = pixels[:bottom, x+47:x+55] = [0, 255, 0]
            # A separate rendered garment, independent of the tracker label.
            # Equal garments can be indistinguishable. A test covers that limit.
            mode = self.face if self.coat is None else self.coat
            colors = [[190, 40, 40], [35, 40, 210]]
            pixels[int(.60*bottom):bottom, x-44:x] = colors[mode % 2]
            pixels[int(.60*bottom):bottom, x:x+44] = colors[(mode+1) % 2]
            if self.indistinct:
                pixels[int(.60*bottom):bottom, x-44:x+44] = 128
            garment = self.badges.get(self.face, ())
            shown = 1 if self.repeat else seq  # replay the entire JPEG, including the patch
            if 1 <= shown <= len(garment):
                bits = np.unpackbits(np.frombuffer(garment[shown-1], dtype=np.uint8)).reshape(8, 4)
                patch = np.repeat(np.repeat(bits, 4, axis=0), 4, axis=1)
                pixels[4:36, x-45:x-29] = 128 if self.unclear else patch[:, :, None]*255
        out = io.BytesIO()
        Image.fromarray(pixels[::-1, ::-1] if self.rotation == 180 else pixels).save(out, "JPEG", quality=self.quality)
        data = out.getvalue()
        return data, dict(seq=seq, ingress_ns=capture+10_000_000, age_upper_ns=10_000_000, session=self.camera,
                          fresh="fresh", jpeg_mode="RGB", gap=0, sha256=hashlib.sha256(data).hexdigest())

    def frames(self):
        for i in range(3):
            self.now += 120_000_000
            if self.during:
                self.during(self, i)
            yield self.sample(i+1, self.now-10_000_000)
