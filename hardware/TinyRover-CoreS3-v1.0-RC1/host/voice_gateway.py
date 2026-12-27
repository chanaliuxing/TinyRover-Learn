"""Ears and mouth of the rover: carries sound between firmware Voice.h and a brain. See docs/Voice.md.

Own process and own port (8766), apart from the driving console: it never sends the car a command, and
stopping it changes nothing for driving. No sound is written to disk or logged, and it opens no
connection of its own except the local brain socket. What the brain passes on (Muse) is the brain's part.

    python host/voice_gateway.py --bind LAN_IP --pair-key FILE --brain /run/user/1000/deckai/rover.sock
    python host/voice_gateway.py --bind LAN_IP --pair-key FILE --fake-echo   # no recognition at all
"""
import argparse
import asyncio
from collections import deque
import contextlib
import hashlib
import hmac
import io
import ipaddress
import json
import os
from pathlib import Path
import secrets
import struct
import time
import wave

from aiohttp import WSMsgType, web
import numpy as np

from pairing import pairing

PORT = 8766
RATE = 16000
FRAME = 640                     # samples, 40 ms, as in VoiceCore.h
HEADER = struct.Struct("<B3xIQ")
LEAD = 1.5                      # seconds of speech sent ahead of its playing; the rover holds 8
MAX_WAV = 6_000_000
FRAMES_S = RATE / FRAME


def pack(key, kind, seq, tag, body=b""):
    data = HEADER.pack(ord(kind), seq, tag) + body
    return hmac.digest(key, data, hashlib.sha256) + data


def unpack(key, data):
    if len(data) < 48 or not hmac.compare_digest(hmac.digest(key, data[32:], hashlib.sha256), data[:32]):
        raise ValueError("bad signature")
    kind, seq, tag = HEADER.unpack_from(data, 32)
    return chr(kind), seq, tag, data[48:]


def level(pcm):
    s = np.frombuffer(pcm, "<i2").astype(np.float32)
    return float(s.std()) if len(s) else 0.0


def to_wav(pcm):
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)
    return out.getvalue()


def from_wav(data):
    """Any 16-bit WAV as the rover's 16 kHz mono."""
    if len(data) > MAX_WAV:
        raise ValueError("speech too long")
    with wave.open(io.BytesIO(data)) as w:
        if w.getsampwidth() != 2 or not 8000 <= w.getframerate() <= 48000:
            raise ValueError("16-bit speech at 8 to 48 kHz required")
        rate, channels = w.getframerate(), w.getnchannels()
        s = np.frombuffer(w.readframes(w.getnframes()), "<i2")
    s = s[:len(s) // channels * channels].reshape(-1, channels).mean(axis=1)
    if rate != RATE and len(s):
        if rate > RATE:         # a short average first, against aliasing
            n = max(2, round(rate / RATE))
            s = np.convolve(s, np.ones(n) / n, "same")
        s = np.interp(np.arange(int(len(s) * RATE / rate)) * rate / RATE, np.arange(len(s)), s)
    return np.clip(np.rint(s), -32768, 32767).astype("<i2").tobytes()


def chirp():
    t = np.arange(int(RATE * .16)) / RATE
    s = np.where(t < .08, np.sin(2 * np.pi * 660 * t), np.sin(2 * np.pi * 990 * t))
    return (s * np.minimum(1, np.minimum(t, .16 - t) / .01) * 6000).astype("<i2").tobytes()


class Listener:
    """From the wake word to the end of the question. Counts frames, not the clock: a Wi-Fi stall is no silence."""
    ANSWER = int(.7 * FRAMES_S)     # nothing said this long after the wake word: chirp "yes?"
    GIVE_UP = int(6 * FRAMES_S)
    TAIL = int(.8 * FRAMES_S)
    LONGEST = int(15 * FRAMES_S)
    LEAST = int(.24 * FRAMES_S)

    def __init__(self):
        self.levels = deque(maxlen=int(10 * FRAMES_S))
        self.idle()

    def idle(self):
        self.on = False
        self.clip, self.voiced, self.silent, self.seen, self.chirped = [], 0, 0, 0, False

    def loud(self, pcm):
        """Above the room. The rover sends half a second from before each sound, so the room is among the
        softest tenth of the last 10 s; the cap keeps talk without a pause from counting as the room."""
        rms = level(pcm)
        self.levels.append(rms)
        room = sorted(self.levels)[len(self.levels) // 10]
        return rms > max(120, 2.5 * min(room, 400))

    def begin(self, chirped=False):
        self.idle()
        self.on, self.chirped = True, chirped

    def push(self, pcm):
        """None, "chirp", "give_up", or the question as bytes."""
        loud = self.loud(pcm)
        self.clip.append(pcm)
        self.seen += 1
        if loud:
            self.voiced += 1
            self.silent = 0
        else:
            self.silent += 1
        if self.voiced >= self.LEAST and (self.silent >= self.TAIL or self.seen >= self.LONGEST):
            return self.question()
        if self.voiced < self.LEAST:
            if self.silent >= self.ANSWER and not self.chirped:
                self.chirped = True
                return "chirp"
            if self.seen >= self.GIVE_UP:
                self.idle()
                return "give_up"
        return None

    def quiet(self):
        """The rover stopped sending: the room is silent, or the car drives off."""
        if self.on and self.voiced >= self.LEAST:
            return self.question()
        self.idle()
        return "give_up"

    def question(self):
        out = b"".join(self.clip)
        self.idle()
        return out


class FakeEcho:
    """NO recognition: any loud sound counts as the wake word, and the answer is the question itself played
    back. Proves microphone, network and loudspeaker, nothing about words, models or Muse."""
    name = "fake-echo"

    def __init__(self):
        self.loud = 0

    async def wake(self, pcm):
        self.loud = self.loud + 1 if level(pcm) > 600 else 0
        if self.loud < 6:
            return False
        self.loud = 0
        return True

    async def turn(self, wav, state):
        yield "speech", wav
        yield "done", "fake"

    async def close(self):
        pass


class Brain:
    """The Deck's side of a local socket: 4-byte length, one JSON line, optional bytes."""
    name = "deck"
    LIMIT = MAX_WAV + 4096
    PATIENCE = 60                   # Muse may take 45 s; the brain says so in between

    def __init__(self, path):
        self.path, self.reader, self.writer, self.number = path, None, None, 0
        self.inbox, self.pump, self.woke = None, None, False

    async def connect(self):
        if self.pump and not self.pump.done():
            return
        await self.close()
        self.reader, self.writer = await asyncio.wait_for(asyncio.open_unix_connection(self.path), 2)
        self.inbox, self.woke = asyncio.Queue(64), False
        self.pump = asyncio.create_task(self.receive(self.reader, self.inbox))

    async def receive(self, reader, inbox):
        try:
            while True:
                size = struct.unpack("!I", await reader.readexactly(4))[0]
                if not 0 < size <= self.LIMIT:
                    raise ValueError("message exceeds limit")
                head, _, body = (await reader.readexactly(size)).partition(b"\n")
                message = json.loads(head)
                if message.get("type") == "wake":
                    self.woke = True
                else:
                    await inbox.put((message, body))
        except (OSError, EOFError, ValueError, AttributeError):
            pass
        finally:
            await inbox.put(({"type": "gone"}, b""))

    async def send(self, message, body=b""):
        data = json.dumps(message, ensure_ascii=False).encode() + b"\n" + body
        self.writer.write(struct.pack("!I", len(data)) + data)
        await asyncio.wait_for(self.writer.drain(), 2)

    async def wake(self, pcm):
        await self.connect()
        await self.send({"type": "audio", "rate": RATE}, pcm)
        woke, self.woke = self.woke, False
        return woke

    async def turn(self, wav, state):
        await self.connect()
        self.number += 1
        await self.send({"type": "turn", "id": self.number, "state": state}, wav)
        ended = False
        try:
            while True:
                message, body = await asyncio.wait_for(self.inbox.get(), self.PATIENCE)
                kind = message.get("type")
                if kind == "gone":
                    ended = True
                    raise OSError("brain went away")
                if message.get("id") != self.number:
                    continue            # the rest of a turn that was given up
                if kind == "speech":
                    yield "speech", body
                elif kind == "done":
                    ended = True
                    yield "done", str(message.get("route"))[:20]
                    return
                elif kind == "error":
                    ended = True
                    raise OSError("brain: " + str(message.get("reason"))[:60])
        finally:
            if not ended:
                with contextlib.suppress(OSError, asyncio.TimeoutError):
                    await self.send({"type": "cancel", "id": self.number})
            self.woke = False

    async def close(self):
        if self.pump:
            self.pump.cancel()
        if self.writer:
            self.writer.close()
        self.pump = self.writer = None


class Talk:
    """One connected rover."""

    def __init__(self, key, ws, brain):
        self.key, self.ws, self.brain = key, ws, brain
        self.tag, self.seq, self.last = secrets.randbits(63) | 1, 0, 0
        self.listener = Listener()
        self.state = {}
        self.answer = None              # task that thinks and speaks
        self.played = asyncio.Event()
        self.retry_at = 0

    async def send(self, kind, body=b""):
        self.seq += 1
        await self.ws.send_bytes(pack(self.key, kind, self.seq, self.tag, body))

    async def say(self, pcm, start, sent):
        """Pieces at the pace of playing, at most LEAD ahead. Returns seconds sent so far."""
        for at in range(0, len(pcm), FRAME * 2):
            piece = pcm[at:at + FRAME * 2]
            ahead = sent - (time.monotonic() - start)
            if ahead > LEAD:
                await asyncio.sleep(ahead - LEAD)
            await self.send("P", piece)
            sent += len(piece) / 2 / RATE
        return sent

    async def finish(self, start, sent):
        self.played.clear()
        await self.send("E")
        # The rover says D when it listens again. It says nothing when it drove off meanwhile.
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self.played.wait(), max(0, sent - (time.monotonic() - start)) + 3)

    async def listen(self, chirped):
        self.listener.begin(chirped)
        await self.send("M", struct.pack("<H", 6000))

    async def respond(self, question):
        began, first, sent, route = time.monotonic(), None, 0.0, None
        try:
            async for kind, data in self.brain.turn(to_wav(question), dict(self.state)):
                if kind == "speech":
                    pcm = await asyncio.to_thread(from_wav, data)
                    now = time.monotonic()
                    if first is None:
                        first = now
                    elif now - first > sent:    # the voice ran dry: count from now on
                        first = now - sent
                    sent = await self.say(pcm, first, sent)
                else:
                    route = data
            if sent:
                await self.finish(first, sent)
            # Numbers only, never words.
            print(f"turn: asked {len(question) / 2 / RATE:.1f}s, first sound "
                  f"{(first or time.monotonic()) - began:.2f}s, spoke {sent:.1f}s, route {route}", flush=True)
            await self.listen(chirped=True)     # a follow-up needs no wake word for 6 s
        except (OSError, ValueError, EOFError, wave.Error, asyncio.TimeoutError) as exc:
            print("turn failed:", type(exc).__name__, flush=True)
            with contextlib.suppress(OSError):
                await self.send("X")

    async def chirp(self):
        with contextlib.suppress(OSError):
            start = time.monotonic()
            await self.finish(start, await self.say(chirp(), start, 0.0))
            await self.listen(chirped=True)

    async def heard(self, pcm):
        if self.answer and not self.answer.done():
            return                              # half duplex: thinking or speaking
        if self.listener.on:
            await self.act(self.listener.push(pcm))
            return
        self.listener.loud(pcm)
        if time.monotonic() >= self.retry_at:
            try:
                if await self.brain.wake(pcm):
                    self.listener.begin()
                    await self.send("M", struct.pack("<H", 6000))
            except (OSError, ValueError, asyncio.TimeoutError) as exc:
                self.retry_at = time.monotonic() + 5
                print("brain not reachable:", type(exc).__name__, flush=True)

    async def act(self, what):
        if isinstance(what, bytes):
            self.answer = asyncio.create_task(self.respond(what))
        elif what == "chirp":
            self.listener.idle()
            self.answer = asyncio.create_task(self.chirp())

    async def run(self):
        first = await self.ws.receive(timeout=5)
        if first.type != WSMsgType.BINARY:
            raise ValueError("no greeting")
        kind, self.last, _, nonce = unpack(self.key, first.data)
        if kind != "H" or len(nonce) != 16:
            raise ValueError("no greeting")
        await self.send("W", nonce)
        print("rover connected, brain:", self.brain.name, flush=True)
        try:
            async for msg in self.ws:
                if msg.type != WSMsgType.BINARY:
                    break
                kind, seq, tag, body = unpack(self.key, msg.data)
                if tag != self.tag or seq <= self.last:
                    raise ValueError("old message")
                self.last = seq
                if kind == "A" and len(body) == FRAME * 2:
                    await self.heard(body)
                elif kind == "Q" and self.listener.on:
                    await self.act(self.listener.quiet())
                elif kind == "D":
                    self.played.set()
                elif kind == "T":
                    state = json.loads(body)
                    self.state = {k: state[k] for k in ("battery", "mv", "charging", "front", "rear")
                                  if type(state.get(k)) is int}
        finally:
            if self.answer:
                self.answer.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await self.answer


class Gateway:
    def __init__(self, key, brain):
        self.key, self.brain, self.busy = key, brain, False

    async def accept(self, req):
        peer = ipaddress.ip_address(req.remote or "0.0.0.0")
        if req.headers.get("Origin") or not peer.is_private or self.busy:
            raise web.HTTPForbidden()
        ws = web.WebSocketResponse(max_msg_size=4096, compress=False, heartbeat=8)
        self.busy = True                        # one rover; a dead link clears within the heartbeat
        try:
            await ws.prepare(req)
            await Talk(self.key, ws, self.brain).run()
        except (ValueError, OSError, asyncio.TimeoutError, TypeError) as exc:
            print("rover:", type(exc).__name__, flush=True)
        finally:
            self.busy = False
            await ws.close()
        return ws

    def app(self):
        app = web.Application()
        app.router.add_get("/voice", self.accept)
        return app


async def serve(key, bind, brain):
    runner = web.AppRunner(Gateway(key, brain).app(), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, bind, PORT).start()
    print(f"voice gateway on port {PORT}, brain: {brain.name}", flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bind", required=True, help="this computer's own LAN IPv4")
    parser.add_argument("--pair-key", required=True, type=Path)
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--brain", help="local socket of the Deck's conversation")
    which.add_argument("--fake-echo", action="store_true", help="sound test only: repeats what it hears")
    args = parser.parse_args()
    lan = ipaddress.IPv4Address(args.bind)
    if not lan.is_private or lan.is_unspecified:
        parser.error("--bind needs this computer's own LAN IPv4")
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(serve(pairing(args.pair_key), args.bind, FakeEcho() if args.fake_echo else Brain(args.brain)))
