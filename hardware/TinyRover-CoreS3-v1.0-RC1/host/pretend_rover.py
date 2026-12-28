"""Stands in for the rover's ears and mouth, to try the gateway and the Deck without a car. See docs/Voice.md.

It speaks the car's side of the voice link (firmware Voice.h) in real time: the same loudness gate, frames,
start buffer and one-at-a-time microphone. It is told when the name has been said and counts any sound that would
leave before that. The voice is macOS `say` or espeak-ng. The answer is counted, not kept and not played. It
proves nothing about the car's own microphone, loudspeaker, memory or Wi-Fi, nor how well the car knows its name,
and has no message that drives.

    python host/pretend_rover.py --host ADDRESS --voice-key FILE --ask "what is the capital of France?"
"""
import argparse
import asyncio
from collections import deque
import contextlib
import ipaddress
import json
from pathlib import Path
import secrets
import shutil
import struct
import subprocess
import tempfile
import time
import wave

import aiohttp
import numpy as np

import voice_gateway as v
from voice_key import fingerprint, voice_key

TICK = v.FRAME / v.RATE
PATIENCE = 300                                          # the gateway itself gives up on a silent Deck after 25 s
LOUD = 200                                              # rms of a frame that belongs to the question
BEFORE, BURST, LEAVE = 30, 3, 180                       # as in VoiceCore.h, like the next line
PREBUFFER, ECHO, STARVE = .3, .25, 2.0
LAG = 6                                                 # frames from the end of the name until the car knows it


class Gate:
    """VoiceCore.h SoundGate."""
    FACTOR, MINIMUM, HOLD, BLOCK = 3, 80, 38, 250

    def __init__(self):
        self.noise, self.softest, self.left, self.frames = -1, 0, 0, 0

    def push(self, rms, forced):
        if self.noise < 0:
            self.noise = rms
        limit, was = max(self.noise * self.FACTOR, self.MINIMUM), self.left > 0
        if not was:
            self.frames = 0
        self.softest = min(self.softest, rms) if self.frames else rms
        self.frames += 1
        if self.frames >= self.BLOCK:
            self.noise, self.frames = max(self.noise, self.softest), 0
        if forced or rms > limit:
            self.left = self.HOLD
            return "on" if was else "opens"
        if was:
            self.left -= 1
            return "on" if self.left else "closes"
        self.noise += (rms - self.noise) * .02
        return "quiet"


class Rover:
    """The car's side as in Voice.h, but it is told when it hears its name."""

    def __init__(self, ws, key):
        self.ws, self.key, self.seq, self.tag, self.heard = ws, key, 0, 0, 0
        self.room = np.random.default_rng(1)            # a microphone is never quite silent
        self.source, self.name_in = deque(), None       # frames to come, and in how many the name has been heard
        self.gate, self.tape, self.out = Gate(), deque(maxlen=BEFORE), deque()
        self.sending, self.hush, self.open_until, self.leave = False, False, 0, None
        self.waiting, self.finished, self.speaking, self.played, self.sound_at = 0, True, False, 0, 0
        self.sent, self.unasked = 0, 0                  # frames in all; frames without a call or a leave: must stay 0
        self.active_at, self.starved, self.gaps, self.answers = time.monotonic(), False, 0, []
        self.fresh()

    def fresh(self):
        self.woke = None                                # the gateway's word on the name
        self.taken = self.over = self.failed = self.tone = False    # the question; the turn; by an error; low tone
        self.voiced = 0                                 # loud frames of the question sent
        self.said_at = self.first_at = None             # end of the question, first sound of the answer

    async def send(self, kind, body=b""):
        self.seq += 1
        self.sent += kind == "A"
        self.unasked += kind == "A" and self.leave is None
        await self.ws.send_bytes(v.pack(self.key, kind, self.seq, self.tag, body))

    async def greet(self):
        nonce = secrets.token_bytes(16)
        await self.send("H", nonce)
        msg = await self.ws.receive(timeout=5)
        if msg.type != aiohttp.WSMsgType.BINARY:
            raise ConnectionError("refused: another key, or a rover is there already")
        kind, self.heard, tag, body = v.unpack(self.key, msg.data)
        if kind != "W" or body != nonce or not tag:
            raise ConnectionError("the gateway did not prove the key")
        self.tag = tag

    async def receive(self):
        async for msg in self.ws:
            if msg.type != aiohttp.WSMsgType.BINARY:
                break
            kind, seq, tag, body = v.unpack(self.key, msg.data)
            if tag != self.tag or seq <= self.heard:
                raise ConnectionError("old message")
            self.heard, now = seq, time.monotonic()
            self.active_at = now
            if kind == "P":
                self.waiting += len(body) // 2
                self.finished, self.tone = False, self.failed
            elif kind == "E":
                self.finished = True
            elif kind == "X":
                self.waiting, self.finished, self.starved = 0, True, False
                self.over = self.failed = True
            elif kind == "M":
                ms = struct.unpack("<H", body)[0]
                if not ms:
                    self.open_until, self.hush = now, True
                    self.woke, self.taken = bool(self.woke), bool(self.woke)
                elif self.leave is not None and now - self.leave < LEAVE:
                    self.leave, self.hush, self.open_until = now, False, now + min(15, ms / 1000)
                    self.over, self.woke, self.starved = self.taken, True, False
        raise ConnectionError("the gateway hung up")

    def frame(self):
        if not self.source:
            return (self.room.standard_normal(v.FRAME) * 15).astype("<i2").tobytes()
        pcm = self.source.popleft()
        if v.level(pcm) > LOUD:
            self.said_at = time.monotonic()
            self.voiced += not self.speaking
        return pcm

    async def tick(self, now):
        pcm = self.frame()                              # what is said while it speaks is lost, as on the car
        called = self.name_in == 0
        self.name_in = None if called or self.name_in is None else self.name_in - 1
        if not self.speaking and self.waiting and (self.finished or self.waiting >= PREBUFFER * v.RATE):
            if self.sending:
                await self.send("Q")
            self.speaking, self.sending, self.played, self.sound_at = True, False, 0, now
            self.tape.clear()
            if self.first_at is None:
                self.first_at = now
        if self.speaking:
            if self.waiting:
                self.gaps += self.starved
                self.starved = False
                self.waiting -= min(self.waiting, v.FRAME)
                self.played += v.FRAME
                self.sound_at = now
            else:
                self.starved = not self.finished
                if now - self.sound_at >= (ECHO if self.finished else STARVE):
                    self.speaking = False
                    self.answers.append(self.played)    # starved stays set: what still comes follows a gap
                    await self.send("D", struct.pack("<I", self.played))
            return
        self.tape.append(pcm)
        if self.hush:
            self.hush, self.gate.left = False, 0
            if self.sending:
                await self.send("Q")
            self.sending = False
            self.tape.clear()
            return
        loud = v.level(pcm)
        if self.sending:
            self.out.append(pcm)
        else:
            self.gate.push(loud, False)
            if not called and now >= self.open_until:
                return
            if called:
                self.leave, self.open_until = now, now + 6
                self.out = deque(self.tape)
                await self.send("K", struct.pack("<HH", len(self.out), int(self.gate.noise)))
            else:
                self.out = deque([pcm])
            self.sending = True
        last = self.gate.push(loud, now < self.open_until) == "closes"
        for _ in range(len(self.out) if last else min(BURST, len(self.out))):
            await self.send("A", self.out.popleft())
        if last:
            await self.send("Q")
            self.sending = False
            self.tape.clear()

    async def live(self):
        start, count, told = time.monotonic(), 0, -9
        while True:
            now = time.monotonic()
            if now - told >= 2:
                told = now
                await self.send("T", json.dumps({"battery": 80, "front": -1, "rear": -1}).encode())
            await self.tick(now)
            count += 1
            await asyncio.sleep(max(0, start + count * TICK - time.monotonic()))

    def idle(self):
        """Nobody speaks, and it sends nothing until its name is called."""
        return not (self.source or self.speaking or self.waiting or self.sending
                    or time.monotonic() < self.open_until)

    async def until(self, true, seconds):
        end = time.monotonic() + seconds
        while not true():
            if time.monotonic() > end:
                return False
            await asyncio.sleep(TICK / 2)
        return True

    async def turn_over(self):
        """The gateway's word that the turn has ended, not a pause in the answer."""
        while not self.over:
            if time.monotonic() - self.active_at > PATIENCE and not self.waiting:
                raise ConnectionError("the gateway never ended the turn")
            await asyncio.sleep(TICK / 2)
        await self.until(lambda: not self.speaking and not self.waiting, 60)

    async def ask(self, pcm, name):
        """One question from quiet to quiet, as numbers. The car hears its name `name` frames into the sound."""
        if not await self.until(self.idle, PATIENCE):
            raise ConnectionError("the gateway never went back to listening")
        await asyncio.sleep(.6)                         # some room before it
        self.fresh()
        answers, gaps, before = len(self.answers), self.gaps, self.sent
        self.said_at = time.monotonic()
        self.source.extend(frames(pcm))
        self.name_in = name
        await self.until(lambda: self.name_in is None, name * TICK + 5)
        if self.sent != before + bool(self.sending) * min(BURST, len(self.tape)):
            raise ConnectionError("sound left before the name")
        await self.until(lambda: self.woke is not None, 5)
        out = {"woke": bool(self.woke), "result": "refused"}
        if not self.woke:
            self.source.clear()
            await self.until(lambda: self.tone, .5)
            await self.until(lambda: not self.speaking and not self.waiting, 5)
            return {**out, "result": "refused, low tone" if self.waiting or len(self.answers) > answers else "refused"}
        await self.until(lambda: self.taken or self.over or self.first_at is not None, len(pcm) / 2 / v.RATE + 8)
        first = 0
        if self.first_at is not None and not self.taken:                            # the name, then a pause
            self.voiced, self.first_at = 0, None
            await self.until(lambda: len(self.answers) > answers, 5)
            await self.until(lambda: self.taken or not self.source, len(pcm) / 2 / v.RATE + 5)
            enough = v.Listener.LEAST                   # but the gateway has its own idea of loud
            if self.voiced < enough or not await self.until(lambda: self.taken, 8):
                return {**out, "result": "only a chirp"}
            out["chirp"], first = True, 1
        await self.turn_over()
        if self.failed:
            await asyncio.sleep(.5)
            await self.until(lambda: not self.speaking and not self.waiting, 5)
            return {**out, "result": "error, low tone" if self.tone else "error, silent"}
        if self.first_at is None:
            return {**out, "result": "no answer"}
        if self.first_at < self.said_at or any(v.level(x) > LOUD for x in self.source):     # it took a pause for the end
            self.source.clear()
            return {**out, "result": "answered before the question was over"}
        if sum(self.answers[answers + first:]) == len(v.chirp()) // 2:
            return {**out, "result": "not understood, a chirp"}
        return {**out, "result": "answered", "first_sound": round(self.first_at - self.said_at, 2),
                "spoken": round(sum(self.answers[answers + first:]) / v.RATE, 1), "gaps": self.gaps - gaps}


def frames(pcm):
    size = v.FRAME * 2
    pcm += b"\0" * (-len(pcm) % size)
    return [pcm[i:i + size] for i in range(0, len(pcm), size)]


def loud(pcm, level):
    s = np.frombuffer(pcm, "<i2").astype(np.float32)
    voiced = s[np.abs(s) > .02 * np.abs(s).max()] if len(s) else s
    if not len(voiced):
        raise ValueError("no sound")
    return np.clip(s * level / float(np.sqrt(np.mean(voiced ** 2))), -32768, 32767).astype("<i2").tobytes()


def say(text, voice, folder):
    path = Path(folder) / "say.wav"
    voice = ["-v", voice] if voice else []
    subprocess.run(["say", *voice, "-o", str(path), "--data-format=LEI16@16000", text] if shutil.which("say") else
                   ["espeak-ng", *voice, "-w", str(path), text], check=True, timeout=60, stdin=subprocess.DEVNULL)
    try:
        return v.from_wav(path.read_bytes())
    finally:
        path.unlink()


def summary(results):
    first = sorted(r["first_sound"] for r in results if r["result"] == "answered")
    at = lambda part: first[min(len(first) - 1, int(part * len(first)))]
    text = f"{len(results)} asked, {sum(r['woke'] for r in results)} woke, {len(first)} answered"
    return text + (f", first sound p50 {at(.5)}s p90 {at(.9)}s" if first else "")


@contextlib.asynccontextmanager
async def rover(host, port, key):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, connect=5)) as session:
        async with session.ws_connect(f"ws://{host}:{port}/voice", max_msg_size=4096) as ws:
            car = Rover(ws, key)
            await car.greet()
            yield car


async def beside(car, work):
    """The work, for as long as the link lives."""
    tasks = [asyncio.create_task(x) for x in (work, car.receive(), car.live())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in tasks[1:]:
            if t.done():
                t.result()
        return tasks[0].result()
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def run(args, key, questions):
    results = []
    async with rover(args.host, args.port, key) as car:
        print("connected, key", fingerprint(key), flush=True)

        async def ask_all():
            for i in range(args.repeat):
                for n, (pcm, name) in enumerate(questions, 1):
                    results.append(await car.ask(pcm, name))
                    print(f"question {n}, round {i + 1}:", json.dumps(results[-1]), flush=True)
        try:
            await beside(car, ask_all())
        finally:
            if results:
                print(summary(results), flush=True)
        if car.unasked:
            print(f"{car.unasked} frames of sound left without the name", flush=True)
    return 0 if all(r["result"] == "answered" for r in results) and not car.unasked else 1


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--host", required=True, help="address of the computer with the gateway")
    p.add_argument("--port", type=int, default=v.PORT)
    p.add_argument("--voice-key", required=True, type=Path)
    p.add_argument("--ask", action="append", default=[], help="a question, the name is said before it")
    p.add_argument("--questions", type=Path, help="one question a line")
    p.add_argument("--name", default="Hey Jarvis")
    p.add_argument("--voice", help="a voice of macOS say, or of espeak-ng")
    p.add_argument("--level", type=float, default=2500, help="loudness: 2500 is near, 500 a few metres off (guesses)")
    p.add_argument("--repeat", type=int, default=1)
    args = p.parse_args()
    if not ipaddress.IPv4Address(args.host).is_private:
        p.error("--host needs an address at home")
    texts = args.ask + ([x for x in args.questions.read_text().splitlines() if x.strip()] if args.questions else [])
    if not texts:
        p.error("no question")
    key = voice_key(args.voice_key)
    try:
        with tempfile.TemporaryDirectory() as folder:
            name = loud(say(args.name, args.voice, folder), args.level)
            questions = [(name + loud(say(x, args.voice, folder), args.level), len(frames(name)) + LAG) for x in texts]
        raise SystemExit(asyncio.run(run(args, key, questions)))
    except KeyboardInterrupt:
        pass
    except (OSError, aiohttp.ClientError, asyncio.TimeoutError, ValueError, wave.Error) as exc:
        raise SystemExit(f"stopped: {type(exc).__name__}: {exc}")


if __name__ == "__main__":
    main()
