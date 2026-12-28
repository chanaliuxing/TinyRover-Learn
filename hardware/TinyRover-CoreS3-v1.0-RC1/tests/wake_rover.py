"""How well is "Hey Rover" recognized? A measurement by hand, not a unit test. See docs/Voice.md.

Uses the Deck's own wake_word.py and model, and only voices synthesized by macOS `say`: no recording
of any person. Room, noise and motor are computed, so the figures compare settings; they do not
predict the rover's microphone.

    python tests/wake_rover.py --deck .../deckai-linux --model .../sherpa-onnx-kws-... --work EMPTY_DIR
"""
import argparse
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import wave

import numpy as np

RATE = 16000
VOICES = {                                      # clear speech, 1990s robot speech, and a Chinese accent
    "natural": "Daniel Karen Moira Rishi Aman Samantha Tessa".split(),
    "robot": ["Fred", "Junior", "Kathy", "Ralph"] + [f"{n} (English ({c}))" for c in ("UK", "US") for n in
             "Eddy Flo Grandma Grandpa Reed Rocko Sandy Shelley".split()],
    "accent": ["Tingting", "Meijia", "Sinji"],
}
ALIKE = ["hey over there", "game over", "come over here", "hey Grover", "hey Oliver", "hey robot", "hey brother",
         "Land Rover", "Range Rover", "red rover, red rover", "the Mars rover landed", "hey lover", "hey Robert",
         "move over", "hey, roll over", "hey Deck", "hey Siri", "hey Trevor", "they drove her home",
         "hey, however you like", "嘿，若是", "黑肉饼", "嘿，老伯", "喂，喝水了", "嗨，罗伯特"]
TALK_EN = """Good evening and welcome back. Tonight we look at how the weather will change over the next few days.
There is rain moving over the hills, and it will be over by the morning. Later the wind turns to the north.
In other news, the city council went over the plans for the new bridge once more. However, nobody could say
when the work will start. Hey, did you see the game last night? It was over before it began. They played well,
but the other team had a better keeper. Could you hand me the remote please? I want to hear the rest of this.
My brother drove over to our place on Sunday. He brought bread, cheese and a very old radio that still works."""
TALK_ZH = """今天晚上我们吃什么？冰箱里还有一点鸡蛋和西红柿，要不就做面条吧。明天早上你几点出门？
我想先去一趟超市，再去接孩子。电视声音小一点，他还在写作业。对了，昨天那个快递到了没有？
嘿，你看外面下雨了，记得把窗户关上。周末如果天气好，我们可以去公园走一走，顺便把那辆小车也带上。
它上次跑到沙发底下去了，找了半天。新闻里说下个星期要降温，厚衣服该拿出来了。"""


def say(voice, text, speed, work):
    path = work / (hashlib.sha1(f"{voice}|{text}|{speed}".encode()).hexdigest() + ".wav")
    if not path.exists():
        part = path.with_suffix(f".{os.getpid()}.wav")
        subprocess.run(["say", "-v", voice, "-r", str(speed), "-o", str(part), "--data-format=LEI16@16000", text],
                       check=True, timeout=60, stdin=subprocess.DEVNULL)
        part.rename(path)
    with wave.open(str(path)) as w:
        assert w.getframerate() == RATE and w.getnchannels() == 1
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32)


def rms(x):
    return float(np.sqrt(np.mean(x * x))) + 1e-9


def pink(n, rng):
    f = np.fft.rfft(rng.standard_normal(n))
    f /= np.sqrt(np.maximum(np.arange(len(f)), 20))
    x = np.fft.irfft(f, n)
    return x / rms(x)


def motor(n, rng):
    t = np.arange(n) / RATE
    x = sum(np.sin(2 * np.pi * 210 * k * t + 4 * np.sin(2 * np.pi * 7 * t)) / k for k in range(1, 12))
    return (lambda y: y / rms(y))(x / rms(x) + .5 * pink(n, rng))


def far(x, rng):
    """A few metres of room: later copies that fade over 0.4 s, and less treble."""
    n = int(.4 * RATE)
    tail = rng.standard_normal(n) * np.exp(-np.arange(n) / (n / 5)) * .03
    tail[0] = 1
    y = np.convolve(x, tail)
    return np.convolve(y, [.25, .5, .25], "same")


CONDITIONS = {                                  # loudness of the voice (rms), then voice over noise in dB
    "near": (2500, None, None), "far": (500, None, None), "far+tv 15dB": (500, 15, "talk"),
    "far+noise 10dB": (500, 10, pink), "far+noise 5dB": (500, 5, pink), "motor 10dB": (900, 10, motor),
    "motor 5dB": (900, 5, motor),
}


def scene(x, name, rng, talk):
    loud, snr, noise = CONDITIONS[name]
    x = np.concatenate([x, np.zeros(int(.5 * RATE), np.float32)])
    if name != "near" and "motor" not in name:
        x = far(x, rng)
    x = x / rms(x[np.abs(x) > .02 * np.abs(x).max()]) * loud
    # 0.48 s from before and 1.5 s after, as the rover sends it
    x = np.concatenate([np.zeros(int(.48 * RATE)), x, np.zeros(int(1.5 * RATE))])
    if snr is not None:
        if noise == "talk":
            at = rng.integers(0, len(talk) - len(x))
            n = talk[at:at + len(x)] / rms(talk)
        else:
            n = noise(len(x), rng)
        x = x + n * loud / 10 ** (snr / 20)
    x = x + rng.standard_normal(len(x)) * 8     # a microphone is never quite silent
    return np.clip(x, -32768, 32767).astype("<i2").tobytes()


def hits(spotter, pcm, frame=1280):
    """As the gateway sends it, 40 ms at a time, one stream per stretch of sound. At most one hit per 2 s.
    The same calls as Spotter.feed, without its slow list."""
    spotter.stream = spotter.spotter.create_stream()
    last, found, model = -9.0, [], spotter.spotter
    for i in range(0, len(pcm), frame):
        spotter.stream.accept_waveform(RATE, np.frombuffer(pcm[i:i + frame], "<i2").astype(np.float32) / 32768)
        hit = False
        while model.is_ready(spotter.stream):
            model.decode_stream(spotter.stream)
            if model.get_result(spotter.stream):
                hit = True
                model.reset_stream(spotter.stream)
        if hit and i / 2 / RATE - last > 2:
            last = i / 2 / RATE
            found.append(last)
    return found


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--deck", required=True)
    p.add_argument("--model", required=True, type=Path)
    p.add_argument("--work", required=True, type=Path)
    p.add_argument("--words", default="Hey Rover!", help='"Hey Deck!" for comparison')
    p.add_argument("--spell", action="append", default=[], help="one more way it is heard, in capitals")
    p.add_argument("--settings", default=".1,3 .05,3 .03,4", help="threshold,boost pairs")
    args = p.parse_args()
    sys.path.insert(0, args.deck)
    import sentencepiece
    import wake_word
    bpe = sentencepiece.SentencePieceProcessor(model_file=str(args.model / "bpe.model"))
    spell = lambda words: " ".join(bpe.encode(words, out_type=str))
    name = re.sub("[^A-Z ]", "", args.words.upper())
    keywords = [spell(x) for x in (name, name.replace("HEY", "HI"), *args.spell)]
    print(args.words, "spellings:", keywords)
    asked = args.words.rstrip("!") + ", how much battery is left?"
    wanted = [(g, v, t, r) for g in VOICES for v in VOICES[g] for t in (args.words, asked) for r in (150, 200)]
    calls = len(wanted)
    alike = [("alike", v, t, 180) for t in ALIKE for v in
             (VOICES["accent"] if re.search("[一-鿿]", t) else ["Daniel", "Samantha", "Karen", "Rishi", "Flo (English (US))"])]
    talk = [("talk", v, TALK_EN, 180) for v in VOICES["natural"] + VOICES["robot"][::3]]
    talk += [("talk", v, TALK_ZH, 180) for v in VOICES["accent"]]
    with ThreadPoolExecutor(6) as pool:
        sound = list(pool.map(lambda c: say(c[1], c[2], c[3], args.work), wanted + alike + talk))
    empty = [c[:3] for c, x in zip(wanted + alike + talk, sound) if not len(x) or rms(x) < 100]
    if empty:
        raise SystemExit(f"nothing was spoken: {empty}")
    talking = np.concatenate(sound[calls + len(alike):])
    rng = np.random.default_rng(1)
    scenes = {name: [scene(x, name, rng, talking) for x in sound[:calls]] for name in CONDITIONS}
    confusable = [scene(x, "near", rng, talking) for x in sound[calls:calls + len(alike)]]
    level = lambda x, loud: np.clip(x / rms(x) * loud, -32768, 32767).astype("<i2").tobytes()
    long = {"talk": level(talking, 1200), "motor": level(motor(120 * RATE, rng), 900),
            "noise": level(pink(120 * RATE, rng), 900)}
    print({k: f"{len(v) / 2 / RATE / 60:.1f} min" for k, v in long.items()}, len(confusable), "look-alikes")

    # Spellings were chosen after hearing what the model made of the bare name in all voices. The name
    # with a question behind it was not looked at before: that is the exam.
    settings = [tuple(float(x) for x in t.split(",")) for t in args.settings.split()]
    with ProcessPoolExecutor(3) as pool:
        for text in pool.map(trial, [(args.deck, args.model, keywords, x, scenes, [(c[0], c[2] == asked) for c in wanted],
                                      long, alike, confusable) for x in settings]):
            print(text, flush=True)


def trial(job):
    deck, folder, keywords, setting, scenes, kinds, long, alike, confusable = job
    sys.path.insert(0, deck)
    import wake_word
    wake_word.KEYWORDS = tuple(f"{k} @TRIAL" for k in keywords)
    wake_word.SENSITIVITY["trial"] = setting
    spotter = wake_word.Spotter(folder, "trial")
    out = [f"\nthreshold {setting[0]}, boost {setting[1]}   hits: bare name | name and question (exam)"]
    for name, clips in scenes.items():
        got = [bool(hits(spotter, c)) for c in clips]
        cells = []
        for group in VOICES:
            both = [[g for g, k in zip(got, kinds) if k == (group, exam)] for exam in (False, True)]
            cells.append(f"{group} " + " | ".join(f"{sum(x)}/{len(x)}" for x in both))
        out.append(f"  {name:15}" + "    ".join(cells))
    wrong = [f"{c[2]} ({c[1].split(' (')[0]})" for c, x in zip(alike, confusable) if hits(spotter, x)]
    out.append(f"  false: { {k: len(hits(spotter, v)) for k, v in long.items()} } look-alikes {len(wrong)}/{len(alike)} {wrong}")
    return "\n".join(out)


if __name__ == "__main__":
    main()
