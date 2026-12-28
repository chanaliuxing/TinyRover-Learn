"""How far do LiveKit's ready-made ESP32-S3 wake models get in our own scenes? A measurement by
hand on the Mac, not a unit test. See docs/Wake-On-S3.md, first gate, step 1.

Each model is called by its own name in the scenes of wake_rover.py: voices from macOS `say`, room,
noise and motor computed, nobody's recording. It says what this size of model can do, nothing about
"Hey Rover" and nothing about the rover's microphone.

Fixed before the first run (2026-12-28):
- Verdict on Hey Jarvis, scene "far", name and question (60 calls), score 0.5, the maker's setting.
  Below 45: stop, no training. 45 to 53: the owner decides. 54 or more: go on.
- Hey LiveKit is for reference: `say` may not pronounce it as its makers do.

    python tests/wake_micro.py --files DIR --work EMPTY_DIR     (DIR: the .tflite files and lkww_*.c/.h)
"""
import argparse
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
import ctypes
from pathlib import Path
import pydoc_data.topics
import re
import struct
import subprocess
import sys
import time

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wake_rover as w

STEP = 1280                                     # 80 ms, one step of the model
LEVELS = (.3, .5, .7, .9)
MODELS = {"hey_jarvis_micro.tflite": "Hey Jarvis!", "hey_livekit_micro.tflite": "Hey LiveKit!"}
CLOSE = ["hey Travis", "hey Marvin", "hey Janice", "Jarvis", "hey service", "hey Charles", "hey Jervis Bay",
         "hey, live cricket", "hey, lift it", "live kit"]


class Model:
    """What LkwwDetector in lkww_tflm.h does, on TensorFlow Lite."""

    def __init__(self, files, name):
        import tensorflow as tf
        path = files / name
        self.net = tf.lite.Interpreter(model_path=str(path), num_threads=1)
        self.net.allocate_tensors()
        sig = self.net._get_full_signature_list()["serving_default"]
        about = {d["index"]: d for d in self.net.get_input_details() + self.net.get_output_details()}
        self.mel, self.score = about[sig["inputs"]["mel"]], about[sig["outputs"]["output_0"]]
        self.states = [(about[sig["inputs"][f"s{i}"]], about[sig["outputs"][f"output_{i + 1}"]])
                       for i in range(len(sig["inputs"]) - 1)]
        from tensorflow.lite.python import schema_py_generated as schema
        m = schema.Model.GetRootAs(path.read_bytes(), 0)
        meta = {m.Metadata(i).Name(): m.Buffers(m.Metadata(i).Buffer()) for i in range(m.MetadataLength())}
        self.params = struct.unpack("<3f", bytes(meta[b"livekit_wakeword.mel_params"].DataAsNumpy()))
        self.lib = ctypes.CDLL(str(files / "frontend.dylib"))
        self.lib.lkww_frontend_init.argtypes = [ctypes.c_void_p] + [ctypes.c_float] * 3
        self.lib.lkww_frontend_process.argtypes = [ctypes.c_void_p] * 3
        self.front = ctypes.create_string_buffer(65536)     # larger than lkww_frontend_t
        self.out = np.zeros((1, 8, 40), np.float32)

    @staticmethod
    def pack(x, d):
        scale, zero = d["quantization"]
        return np.clip(np.rint(x / np.float32(scale)) + zero, -128, 127).astype(np.int8)

    def reset(self):
        self.lib.lkww_frontend_init(self.front, *self.params)
        for s, _ in self.states:
            self.net.set_tensor(s["index"], np.full(s["shape"], s["quantization"][1], np.int8))
        for _ in range(25):
            self.step(np.zeros(STEP, np.int16))

    def step(self, pcm):
        pcm = np.ascontiguousarray(pcm, np.int16)
        self.lib.lkww_frontend_process(self.front, pcm.ctypes.data, self.out.ctypes.data)
        self.net.set_tensor(self.mel["index"], self.pack(self.out, self.mel))
        self.net.invoke()
        new = [self.net.get_tensor(o["index"]) for _, o in self.states]
        for (s, o), x in zip(self.states, new):
            if s["quantization"] != o["quantization"]:
                scale, zero = o["quantization"]
                x = self.pack((x.astype(np.float32) - zero) * np.float32(scale), s)
            self.net.set_tensor(s["index"], x)
        scale, zero = self.score["quantization"]
        return float((int(self.net.get_tensor(self.score["index"])[0]) - zero) * scale)

    def listen(self, pcm):
        """The score of every 80 ms, from a fresh start."""
        self.reset()
        x = np.frombuffer(pcm, "<i2")
        return np.array([self.step(x[i:i + STEP]) for i in range(0, len(x) - STEP + 1, STEP)])


def wakes(scores, level):
    """At most one per 2 s, as in the component."""
    n, last = 0, -99
    for i, s in enumerate(scores):
        if s >= level and i - last >= 25:
            n, last = n + 1, i
    return n


def reading(minutes_each, voices_en, voices_zh):
    """Something long to read aloud: Python's own manual, and this project's documents for Chinese."""
    manual = [re.sub(r"[^A-Za-z0-9 ,.'?!-]+", " ", t) for t in pydoc_data.topics.topics.values()]
    manual = " ".join(t for t in manual if len(t) > 1500)
    docs = Path(__file__).resolve().parent.parent / "docs"
    chinese = re.sub(r"[^一-鿿，。？！：]+", "，", "".join(p.read_text() for p in sorted(docs.glob("*.md"))))
    jobs = []
    for text, voices, size in ((manual, voices_en, 900), (chinese, voices_zh, 260)):    # characters a minute
        for i, v in enumerate(voices):
            for k in range(minutes_each):
                at = (i * minutes_each + k) * size % (len(text) - size)
                jobs.append(("read", v, text[at:at + size], 180))
    return jobs


def trial(job):
    files, name, scenes, kinds, alike, long = job
    model = Model(files, name)
    asked = MODELS[name]
    lines = [f"\n{name}, called {asked!r}. Cells: natural, robot, accent = all"]
    start, steps = time.process_time(), 0
    for kind in (True, False):
        lines.append("name and question (exam)" if kind else "bare name")
        for scene, clips in scenes.items():
            best = []
            for clip, (group, exam) in zip(clips, kinds):
                if exam == kind:
                    s = model.listen(clip)
                    steps += len(s) + 25
                    best.append((group, s.max()))
            cells = []
            for level in LEVELS:
                got = [[s >= level for g, s in best if g == group] for group in w.VOICES]
                cells.append(f"{level}: " + ",".join(f"{sum(x)}/{len(x)}" for x in got)
                             + f" = {sum(map(sum, got))}/{len(best)}")
            lines.append(f"  {scene:15}" + "   ".join(cells))
    near = [(text, voice, model.listen(x).max()) for (_, voice, text, _), x in alike]
    for level in LEVELS:
        wrong = sorted({t for t, _, s in near if s >= level})
        lines.append(f"  look-alikes at {level}: {sum(s >= level for *_, s in near)}/{len(near)} {wrong}")
    for what, pcm in long.items():
        s = model.listen(pcm)
        steps += len(s)
        hours = len(pcm) / 2 / w.RATE / 3600
        lines.append(f"  {what}: {hours:.2f} h, false wakes " + ", ".join(f"{x}: {wakes(s, x)}" for x in LEVELS))
    lines.append(f"  {1000 * (time.process_time() - start) / steps:.2f} ms of Mac CPU a step")
    return "\n".join(lines)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--files", required=True, type=Path)
    p.add_argument("--work", required=True, type=Path)
    p.add_argument("--minutes", type=int, default=6, help="of reading aloud for each voice")
    p.add_argument("--jobs", type=int, default=1, help="at once; the Mac also runs the rover and other work")
    args = p.parse_args()
    subprocess.run(["cc", "-O2", "-shared", "-o", str(args.files / "frontend.dylib"),
                    str(args.files / "lkww_frontend.c"), "-lm"], check=True)
    voices = sum(w.VOICES.values(), [])
    english = w.VOICES["natural"] + w.VOICES["robot"]
    alike = [("alike", v, t, 180) for t in w.ALIKE + CLOSE for v in
             (w.VOICES["accent"] if re.search("[一-鿿]", t) else ["Daniel", "Samantha", "Karen", "Rishi", "Flo (English (US))"])]
    talk = [("talk", v, w.TALK_EN, 180) for v in w.VOICES["natural"] + w.VOICES["robot"][::3]]
    talk += [("talk", v, w.TALK_ZH, 180) for v in w.VOICES["accent"]]
    read = reading(args.minutes, english, w.VOICES["accent"] * 2)
    jobs = []
    with ThreadPoolExecutor(args.jobs) as pool:
        make = lambda calls: list(pool.map(lambda c: w.say(c[1], c[2], c[3], args.work), calls))
        near, talking, aloud = make(alike), np.concatenate(make(talk)), make(read)
        level = lambda x, loud: np.clip(x / w.rms(x) * loud, -32768, 32767).astype("<i2").tobytes()
        rng = np.random.default_rng(1)
        long = {"talk": level(talking, 1200), "reading": b"".join(level(x, 1200) for x in aloud),
                "motor": level(w.motor(120 * w.RATE, rng), 900), "noise": level(w.pink(120 * w.RATE, rng), 900)}
        for name, words in MODELS.items():
            asked = words.rstrip("!") + ", how much battery is left?"
            wanted = [(g, v, t, r) for g in w.VOICES for v in w.VOICES[g] for t in (words, asked) for r in (150, 200)]
            sound = make(wanted)
            empty = [c[:3] for c, x in zip(wanted, sound) if not len(x) or w.rms(x) < 100]
            if empty:
                raise SystemExit(f"nothing was spoken: {empty}")
            rng = np.random.default_rng(1)
            scenes = {k: [w.scene(x, k, rng, talking) for x in sound] for k in w.CONDITIONS}
            close = [(c, w.scene(x, "near", rng, talking)) for c, x in zip(alike, near)]
            jobs.append((args.files, name, scenes, [(c[0], c[2] == asked) for c in wanted], close, long))
    print(len(voices), "voices", flush=True)
    with ProcessPoolExecutor(args.jobs) as pool:
        for text in pool.map(trial, jobs):
            print(text, flush=True)


if __name__ == "__main__":
    main()
