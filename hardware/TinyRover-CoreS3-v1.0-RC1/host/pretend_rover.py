"""Stands in for the rover's ears and mouth, to try the gateway and the Deck without a car. See docs/Voice.md.

It speaks the car's side of the voice link (firmware Voice.h) in real time: the same loudness gate, frames,
start buffer and one-at-a-time microphone. The sound is made by macOS `say`, or a file without anybody's
voice from home. The answer is counted, not kept and not played. It proves nothing about the car's own
microphone, loudspeaker, memory or Wi-Fi, and knows no message that drives.

    python host/pretend_rover.py --host ADDRESS --voice-key FILE --ask "what is the capital of France?"
    python host/pretend_rover.py --host ADDRESS --voice-key FILE --sound tv.wav --minutes 60    # false wakes
"""
import argparse
import asyncio
from collections import deque
import contextlib
import ipaddress
import json
from pathlib import Path
import secrets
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
SHUT = 30                                               # seconds of sound without a single frame sent
LOUD = 200                                              # rms of a frame that belongs to the question
PREROLL, PREBUFFER, ECHO, STARVE = 12, .3, .25, 2.0     # as in Voice.h and VoiceCore.h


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
    def __init__(self, ws, key):
        self.ws, self.key, self.seq, self.tag, self.heard = ws, key, 0, 0, 0
        self.room = np.random.default_rng(1)            # a microphone is never quite silent
        self.source = deque()                           # frames to come
        self.gate, self.before, self.sending = Gate(), deque(maxlen=PREROLL), False
        self.open_until = 0
        self.waiting, self.finished, self.speaking, self.played, self.sound_at = 0, True, False, 0, 0
        self.armed, self.wakes = False, 0               # a wake counts
        self.talking = False                            # the gateway is in a turn, as far as its messages tell
        self.voiced, self.playing = 0, False            # loud frames sent; this frame is of the given sound
        self.over, self.failed, self.tone = False, False, False     # the turn: ended, by an error, with the low tone
        self.active_at, self.sent = time.monotonic(), 0
        self.said_at = self.first_at = None             # end of the question, first sound of the answer
        self.answers, self.gaps, self.starved = [], 0, False
        self.ended_at = 0                               # of the last thing it said

    async def send(self, kind, body=b""):
        self.seq += 1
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
            self.heard, self.active_at = seq, time.monotonic()
            if kind == "P":
                self.waiting += len(body) // 2
                self.finished = False
                self.tone = self.failed
                self.talking = not self.failed          # nothing follows the low tone
            elif kind == "E":
                self.finished = True
            elif kind == "X":
                self.waiting, self.finished, self.starved = 0, True, False
                self.over = self.failed = True
                self.talking = False
            elif kind == "M":
                if self.talking:                        # after a chirp or an answer: "go on"
                    self.over, self.talking = True, False
                else:
                    self.wakes += self.armed
                    # Woken by the last sound before the gate closed: our Q is on its way and ends the turn.
                    self.talking, self.over = self.sending, not self.sending
                self.armed = self.starved = False
                self.open_until = time.monotonic() + min(15, struct.unpack("<H", body)[0] / 1000)
        raise ConnectionError("the gateway hung up")

    def frame(self):
        self.playing = bool(self.source)
        if self.source:
            pcm = self.source.popleft()
            if v.level(pcm) > LOUD:
                self.said_at = time.monotonic()
                self.voiced += not self.speaking
            return pcm
        return (self.room.standard_normal(v.FRAME) * 15).astype("<i2").tobytes()

    async def tick(self, now):
        pcm = self.frame()                              # what is said while it speaks is lost, as on the car
        if not self.speaking and self.waiting and (self.finished or self.waiting >= PREBUFFER * v.RATE):
            if self.sending:
                await self.send("Q")
            self.speaking, self.sending, self.played, self.sound_at = True, False, 0, now
            self.before.clear()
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
                    self.ended_at = now
                    await self.send("D", struct.pack("<I", self.played))
            return
        state = self.gate.push(v.level(pcm), now < self.open_until)
        if state == "quiet":
            self.before.append(pcm)
            return
        if state == "opens":
            for old in self.before:
                await self.send("A", old)
        self.before.clear()
        self.sending = state != "closes"
        self.sent += self.playing
        await self.send("A", pcm)
        if not self.sending:
            await self.send("Q")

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
        """Nobody speaks and the gateway waits for the name again."""
        return not (self.talking or self.source or self.speaking or self.waiting or self.sending
                    or time.monotonic() < self.open_until)

    async def until(self, true, seconds):
        end = time.monotonic() + seconds
        while not true():
            if time.monotonic() > end:
                return False
            await asyncio.sleep(TICK / 2)
        return True

    async def turn_over(self):
        """The gateway's word that the turn has ended, not a pause in the answer. To go on without it would
        take the end of this turn for the next wake."""
        while not self.over:
            if time.monotonic() - self.active_at > PATIENCE and not self.waiting:
                raise ConnectionError("the gateway never ended the turn")
            await asyncio.sleep(TICK / 2)
        await self.until(lambda: not self.speaking and not self.waiting, 60)

    async def ready(self):
        if not await self.until(self.idle, PATIENCE):
            raise ConnectionError("the gateway never went back to listening")
        await asyncio.sleep(.6)                         # fills the half second from before
        self.armed, self.over, self.failed, self.tone, self.first_at = True, False, False, False, None

    async def ask(self, pcm):
        """One question from quiet to quiet, as numbers."""
        await self.ready()
        wakes, answers, gaps = self.wakes, len(self.answers), self.gaps
        self.said_at = time.monotonic()
        self.source.extend(frames(pcm))
        woke = lambda: self.wakes > wakes
        await self.until(lambda: woke() or not self.source, len(pcm) / 2 / v.RATE + 5)
        await self.until(woke, 3)
        out = {"woke": woke(), "result": "no wake"}
        if not woke():
            self.armed = False
            return out
        await self.turn_over()
        first = 0
        if not self.failed and self.answers[answers:] == [len(v.chirp()) // 2]:     # the name, then a pause
            self.voiced, self.over, self.first_at = 0, False, None
            await self.until(lambda: self.over or not self.source, len(pcm) / 2 / v.RATE + 5)
            enough = v.Listener.LEAST                   # but the gateway has its own idea of loud
            if self.voiced < 2 * enough and not await self.until(lambda: self.over, 30 if self.voiced >= enough else 0):
                return {**out, "result": "only a chirp"}
            out["chirp"], first = True, 1
            self.talking = self.talking or not self.over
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
        return {**out, "result": "answered", "first_sound": round(self.first_at - self.said_at, 2),
                "spoken": round(sum(self.answers[answers + first:]) / v.RATE, 1), "gaps": self.gaps - gaps}

    async def false_wakes(self, pcm, seconds, report=lambda played, wakes: None):
        """Plays the sound that long in all. It pauses for the conversation after each wake, or the gateway,
        busy with that, would not listen for the name meanwhile."""
        self.sound, played, at = frames(pcm), 0, 0
        while played * TICK < seconds:
            await self.ready()
            wakes = self.wakes
            while played * TICK < seconds and self.wakes == wakes:
                part = min(12, len(self.sound))
                await self.until(lambda: len(self.source) < part, 5)
                self.source.extend(self.sound[(at + i) % len(self.sound)] for i in range(part))
                at, played = at + part, played + part
                if played // 1500 > (played - part) // 1500:
                    report(played, self.wakes)
                if not self.sent and played * TICK > min(SHUT, seconds):
                    raise ConnectionError("the sound is too even or too soft: the gate stays shut, nothing is tested")
            if self.wakes > wakes:
                played -= len(self.source)              # the rest of that phrase is skipped
                self.source.clear()
                await self.turn_over()
        await self.until(lambda: not self.source, 5)
        await asyncio.sleep(2)                          # a wake may still be on its way
        if not self.sent:
            raise ConnectionError("the gate never opened, nothing was tested")
        return self.wakes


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
    subprocess.run(["say", *(["-v", voice] if voice else []), "-o", str(path), "--data-format=LEI16@16000", text],
                   check=True, timeout=60, stdin=subprocess.DEVNULL)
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


async def run(args, key, questions, sound):
    results = []

    async def ask_all():
        for i in range(args.repeat):
            for n, pcm in enumerate(questions, 1):
                results.append(await car.ask(pcm))
                print(f"question {n}, round {i + 1}:", json.dumps(results[-1]), flush=True)

    async def listen():
        def report(played, wakes):
            print(f"{played * TICK / 60:.0f} min of sound, {car.sent * TICK / 60:.1f} min sent: {wakes} wakes", flush=True)
        wakes = await car.false_wakes(sound, args.minutes * 60, report)
        print(f"false wakes: {wakes} in {args.minutes} min of sound, "
              f"{car.sent * TICK / 60:.1f} min of it loud enough to be sent", flush=True)

    async with rover(args.host, args.port, key) as car:
        print("connected, key", fingerprint(key), flush=True)
        try:
            await beside(car, listen() if sound else ask_all())
        finally:
            if results:
                print(summary(results), flush=True)
    return 0 if all(r["result"] == "answered" for r in results) else 1


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--host", required=True, help="address of the computer with the gateway")
    p.add_argument("--port", type=int, default=v.PORT)
    p.add_argument("--voice-key", required=True, type=Path)
    p.add_argument("--ask", action="append", default=[], help="a question, the name is put before it")
    p.add_argument("--questions", type=Path, help="one question a line")
    p.add_argument("--name", default="Hey Rover, ")
    p.add_argument("--voice", help="a voice of macOS say")
    p.add_argument("--level", type=float, default=2500, help="loudness: 2500 is near, 500 a few metres off (guesses)")
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--sound", type=Path, help="WAV played over and over instead, to count false wakes")
    p.add_argument("--minutes", type=int, default=10)
    args = p.parse_args()
    if not ipaddress.IPv4Address(args.host).is_private:
        p.error("--host needs an address at home")
    texts = args.ask + ([x for x in args.questions.read_text().splitlines() if x.strip()] if args.questions else [])
    if bool(texts) == bool(args.sound):
        p.error("either questions or --sound")
    key = voice_key(args.voice_key)
    try:
        with tempfile.TemporaryDirectory() as folder:
            questions = [loud(say(args.name + x, args.voice, folder), args.level) for x in texts]
        sound = loud(v.from_wav(args.sound.read_bytes()), args.level) if args.sound else None
        raise SystemExit(asyncio.run(run(args, key, questions, sound)))
    except KeyboardInterrupt:
        pass
    except (OSError, aiohttp.ClientError, asyncio.TimeoutError, ValueError, wave.Error) as exc:
        raise SystemExit(f"stopped: {type(exc).__name__}: {exc}")


if __name__ == "__main__":
    main()
