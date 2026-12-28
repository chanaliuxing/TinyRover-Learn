"""Ears and mouth of the rover: carries sound between firmware Voice.h and a brain. See docs/Voice.md.

The rover hears its name by itself and sends no sound before that. Then it says so (K), the brain says yes or
no, and only a yes opens a question here.

Own process and own port (8768), apart from the driving console: it never sends the car a command, and
stopping it changes nothing for driving. No sound is written to disk or logged, and it opens no
connection of its own except the local brain socket. What the brain passes on (Muse) is the brain's part.
It takes only the voice key (voice_key.py), never the pairing key that also signs driving.

    python host/voice_gateway.py --bind LAN_IP --voice-key FILE --brain /run/user/1000/deckai/rover.sock
    python host/voice_gateway.py --bind LAN_IP --voice-key FILE --fake-echo   # no recognition at all
    python host/voice_gateway.py --bind LAN_IP --voice-key FILE --self-test 20   # chirps, nobody needed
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

from voice_key import voice_key

PORT = 8768                     # 8765, 8766 and 8787 are taken on the Deck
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


def low_tone():
    """Heard you, but it did not work."""
    t = np.arange(int(RATE * .3)) / RATE
    s = np.sin(2 * np.pi * np.where(t < .15, 330, 220) * t)
    return (s * np.minimum(1, np.minimum(t, .3 - t) / .01) * 6000).astype("<i2").tobytes()


class Listener:
    """From the wake word to the end of the question. Counts frames, not the clock: a Wi-Fi stall is no silence."""
    ANSWER = int(FRAMES_S)          # nothing loud for so long after the name: ask the Deck whether there was more than the name
    GIVE_UP = int(6 * FRAMES_S)
    TAIL = int(.8 * FRAMES_S)
    LONGEST = int(15 * FRAMES_S)
    LEAST = int(.24 * FRAMES_S)

    def __init__(self):
        self.levels = deque(maxlen=int(10 * FRAMES_S))
        self.idle()

    def idle(self):
        self.on = False
        self.name, self.before = [], 0
        self.clip, self.voiced, self.silent, self.seen = [], 0, 0, 0

    def loud(self, pcm):
        """Above the room. The rover sends half a second from before each sound, so the room is among the
        softest tenth of the last 10 s; the cap keeps talk without a pause from counting as the room."""
        rms = level(pcm)
        self.levels.append(rms)
        room = sorted(self.levels)[len(self.levels) // 10]
        return rms > max(120, 2.5 * min(room, 400))

    def begin(self, before=0, noise=None):
        """`before` frames come first that hold the name and what followed it in the same breath: the name is often
        known late, so they may hold a whole short question. `noise` is the room as the rover knows it."""
        self.idle()
        self.on, self.before = True, before
        if noise is not None:
            self.levels.clear()
            self.levels.extend([noise] * int(FRAMES_S))

    def push(self, pcm):
        """None, "give_up", or the question as bytes. After the name that may be the name alone."""
        loud = self.loud(pcm)
        if len(self.name) < self.before:
            self.name.append(pcm)
            return None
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
            if self.name and (self.silent >= self.ANSWER or self.seen >= self.GIVE_UP):
                return self.question()
            if self.seen >= self.GIVE_UP:
                self.idle()
                return "give_up"
        return None

    def quiet(self):
        """The rover stopped sending: the room is silent, or the car drives off."""
        if self.on and (self.name or self.voiced >= self.LEAST):
            return self.question()
        self.idle()
        return "give_up"

    def question(self):
        out, quick = b"".join(self.name + self.clip), self.voiced < self.LEAST
        self.idle()
        self.quick = quick                  # hardly anything after the name was heard: perhaps nothing
        return out


# Those with a low tone at the rover. The others stay silent: at "busy" the Deck listens to its owner, and
# "unavailable" is also what it says in its quiet hours.
TOLD = ("too_long", "bad_audio", "no_words", "internal")
REASONS = ("busy", "unavailable", *TOLD)


class BrainError(OSError):
    """The brain said why it does not answer: one of REASONS."""


def reason(message):
    return message.get("reason") if message.get("reason") in REASONS else "internal"


class FakeEcho:
    """NO understanding: the answer is the question itself played back. Proves the name on the car, microphone,
    network and loudspeaker, nothing about words, models or Muse."""
    name, halted = "fake-echo", None

    async def named(self):
        pass

    async def turn(self, wav, state):
        yield "speech", wav
        yield "done", "fake"

    async def close(self):
        pass


class SelfTest:
    """Nobody needed: the rover chirps so many times, each one a change to the loudspeaker and back.
    Hears nothing, and stops at the first one unanswered. Succeeds when the rover has said each time that it played and listens again."""
    name, halted = "self-test", None
    CONNECT = 150                   # the rover tries again at most a minute apart

    def __init__(self, rounds):
        self.rounds, self.ended, self.passed = rounds, asyncio.Event(), 0

    async def named(self):
        raise BrainError("unavailable")

    async def exercise(self, talk):
        try:
            for i in range(self.rounds):
                await asyncio.sleep(1)
                start = time.monotonic()
                talk.car_played = 0
                await talk.finish(start, await talk.say(chirp(), start, 0.0))
                good = talk.played.is_set() and talk.car_played >= len(chirp()) // 2      # all of it
                self.passed += good
                print(f"changeover {i + 1}/{self.rounds}: {'ok' if good else 'NO ANSWER'}, "
                      f"{time.monotonic() - start:.2f}s, car played {talk.car_played / RATE:.2f}s", flush=True)
                if not good:
                    return
        finally:
            self.ended.set()

    async def verdict(self):
        """Exit status: 0 only when every changeover was answered."""
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self.ended.wait(), self.CONNECT + 6 * self.rounds)
        print(f"self-test: {self.passed}/{self.rounds} changeovers", flush=True)
        return 0 if self.passed == self.rounds else 1


class Brain:
    """The Deck's side of a local socket: 4-byte length, one JSON line, optional bytes. Format v2, docs/Voice.md.
    The Deck names a session with each call of the name; everything of a turn carries it, so nothing old is spoken."""
    name = "deck"
    LIMIT = MAX_WAV + 4096
    PATIENCE = 25                   # the Deck says accepted, heard or working at least every 10 s
    PIECES = 1000                   # of one answer waiting to be spoken, over a quarter of an hour; never stop reading
    ANSWERS = 1.5                   # seconds for the Deck's yes or no to the name; the rover waits 6

    def __init__(self, path):
        self.path, self.writer, self.number = path, None, 0
        self.inbox, self.pump, self.session, self.naming = None, None, None, None
        self.halted = asyncio.Event()   # the current turn failed: say no more of it
        self.asking, self.over = None, False        # session and id of the current turn; its "done" is here

    async def connect(self):
        if self.pump and not self.pump.done():
            return
        await self.close()
        reader, self.writer = await asyncio.wait_for(asyncio.open_unix_connection(self.path), 2)
        self.inbox = asyncio.Queue(self.PIECES)
        self.pump = asyncio.create_task(self.receive(reader, self.inbox))

    async def receive(self, reader, inbox):
        try:
            while True:
                size = struct.unpack("!I", await reader.readexactly(4))[0]
                if not 0 < size <= self.LIMIT:
                    raise ValueError("message exceeds limit")
                head, _, body = (await reader.readexactly(size)).partition(b"\n")
                message = json.loads(head)
                if message.get("v") != 2:
                    raise ValueError("unknown version")
                if message.get("type") == "wake":
                    self.verdict(str(message["session"])[:40])
                elif message.get("type") == "error" and "id" not in message:
                    self.verdict(BrainError(reason(message)))
                elif self.asking and all(message.get(k) == x for k, x in self.asking.items()):
                    if message.get("type") == "error":
                        self.overtake(inbox)
                    self.over = self.over or message.get("type") == "done"
                    inbox.put_nowait((message, body))   # waiting here would leave an error unread
        except asyncio.QueueFull:
            self.over = False
        except (OSError, EOFError, ValueError, KeyError, AttributeError):
            pass
        finally:
            self.session = None
            self.verdict(OSError("brain went away"))
            if self.asking and not self.over:
                self.overtake(inbox)
            while inbox.full():
                inbox.get_nowait()
            inbox.put_nowait(({"type": "gone"}, b""))

    def overtake(self, inbox):
        """What is still waiting to be spoken is void: somebody taps Talk, or the Deck is gone."""
        while not inbox.empty():
            inbox.get_nowait()
        self.halted.set()

    def write(self, message, body=b""):
        data = json.dumps({"v": 2, **message}, ensure_ascii=False).encode() + b"\n" + body
        self.writer.write(struct.pack("!I", len(data)) + data)

    def verdict(self, what):
        """The answer to `named`; one that comes late is nobody's."""
        if self.naming and not self.naming.done():
            self.naming.set_exception(what) if isinstance(what, Exception) else self.naming.set_result(what)

    async def named(self):
        """The rover has heard its name. Returns once the Deck has given a session; BrainError is its no."""
        await self.connect()
        self.session, self.naming = None, asyncio.get_running_loop().create_future()
        try:
            self.write({"type": "named"})
            self.session = await asyncio.wait_for(self.naming, self.ANSWERS)
        finally:
            self.naming = None

    async def turn(self, wav, state):
        session = self.session
        if session is None or self.pump is None or self.pump.done():
            raise OSError("the session is gone")
        while not self.inbox.empty():
            self.inbox.get_nowait()         # the rest of an earlier turn
        self.number += 1
        mine, ended, seq = {"session": session, "id": self.number}, False, 0
        self.asking, self.over = mine, False
        self.halted.clear()
        self.write({"type": "turn", **mine, "state": state}, wav)
        try:
            await asyncio.wait_for(self.writer.drain(), 5)
            while True:
                message, body = await asyncio.wait_for(self.inbox.get(), self.PATIENCE)
                kind = message.get("type")
                if kind == "gone":
                    ended = True
                    raise OSError("brain went away")
                if kind == "speech":
                    if message.get("seq") != seq + 1:
                        raise ValueError("speech out of order")
                    seq += 1
                    yield "speech", body
                elif kind == "done":
                    ended = True
                    yield "done", str(message.get("route"))[:20]
                    return
                elif kind == "error":
                    ended = True
                    raise BrainError(reason(message))
        finally:
            if not ended and self.pump and not self.pump.done():
                self.write({"type": "cancel", **mine})
            self.asking = None              # what still comes is not kept, or it would block the reader
            while not self.inbox.empty() and self.pump and not self.pump.done():
                self.inbox.get_nowait()

    async def close(self):
        if self.pump:
            self.pump.cancel()
        if self.writer:
            self.writer.close()
        self.pump = self.writer = None


class Talk:
    """One connected rover. claim() is called when it has proven itself, and raises if there is one already."""
    PROVE = 5                       # seconds
    TURNS = 10                      # answers without a new call of the name: a TV set must not keep it going for ever

    def __init__(self, key, ws, brain, claim):
        self.key, self.ws, self.brain, self.claim = key, ws, brain, claim
        self.tag, self.seq, self.last = secrets.randbits(63) | 1, 0, 0
        self.listener = Listener()
        self.state = {}
        self.answer = None              # task that thinks and speaks
        self.played, self.car_played = asyncio.Event(), 0      # samples, as the rover counts them
        self.told_at = 0
        self.unsure, self.ready = False, None   # the Deck looks for words after the name; a question said meanwhile
        self.nudged, self.turns = False, 0      # has chirped for want of words; answers since the name

    async def send(self, kind, body=b""):
        self.seq += 1
        await self.ws.send_bytes(pack(self.key, kind, self.seq, self.tag, body))

    async def say(self, pcm, start, sent, halted=None):
        """Pieces at the pace of playing, at most LEAD ahead, until halted. Returns seconds sent so far."""
        halted = halted or asyncio.Event()
        for at in range(0, len(pcm), FRAME * 2):
            piece = pcm[at:at + FRAME * 2]
            ahead = sent - (time.monotonic() - start)
            if ahead > LEAD:
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(halted.wait(), ahead - LEAD)
            if halted.is_set():
                break
            self.played.clear()
            await self.send("P", piece)
            sent += len(piece) / 2 / RATE
        return sent

    async def finish(self, start, sent):
        await self.send("E")            # a D since the last piece means it has already gone back to listening
        # The rover says D when it listens again. It says nothing when it drove off meanwhile.
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self.played.wait(), max(0, sent - (time.monotonic() - start)) + 3)

    async def listen(self):
        self.listener.begin()
        await self.open(6000)

    async def open(self, ms):
        """For so long the rover sends whatever it hears. 0: nothing more until its name is called."""
        await self.send("M", struct.pack("<H", ms))

    async def respond(self, question):
        began, first, sent, route = time.monotonic(), None, 0.0, None
        try:
            if not self.unsure:
                await self.open(0)              # it need not hear us think
            async for kind, data in self.brain.turn(to_wav(question), dict(self.state)):
                if kind == "speech":
                    pcm = await asyncio.to_thread(from_wav, data)
                    now = time.monotonic()
                    if first is None:
                        await self.sure()
                        first = now
                    elif now - first > sent:    # the voice ran dry: count from now on
                        first = now - sent
                    sent = await self.say(pcm, first, sent, self.brain.halted)
                else:
                    route = data
            if sent:
                await self.finish(first, sent)
            # Numbers only, never words.
            print(f"turn: asked {len(question) / 2 / RATE:.1f}s, first sound "
                  f"{(first or time.monotonic()) - began:.2f}s, spoke {sent:.1f}s, route {route}", flush=True)
            await self.sure()
            self.nudged, self.turns = False, self.turns + 1
            if self.turns < self.TURNS:
                await self.listen()             # a follow-up needs no name for 6 s
        except (OSError, ValueError, EOFError, wave.Error, asyncio.TimeoutError) as exc:
            print("turn failed:", exc if isinstance(exc, BrainError) else type(exc).__name__, flush=True)
            if str(exc) == "no_words" and isinstance(exc, BrainError) and not self.nudged:
                await self.go_on()
                return
            with contextlib.suppress(OSError):
                await self.sure()
                await self.send("X")            # clears what the rover has not played yet
                if isinstance(exc, BrainError) and str(exc) in TOLD:
                    await self.sorry()

    async def sure(self):
        """There was a question after the name, or the turn is over: what is said meanwhile is none."""
        if self.unsure:
            self.unsure, self.ready = False, None
            self.listener.idle()
            await self.open(0)

    async def go_on(self):
        """Only the name, or nothing the Deck could read: "yes?", unless the question has begun meanwhile."""
        ready, self.ready, begun, self.unsure = self.ready, None, self.unsure and self.listener.voiced > 2, False
        if ready:
            await self.respond(ready)
        elif begun:
            with contextlib.suppress(OSError):
                await self.open(6000)
        else:
            self.nudged = True
            self.listener.idle()
            await self.chirp()

    async def sorry(self):
        with contextlib.suppress(OSError):
            start = time.monotonic()
            await self.finish(start, await self.say(low_tone(), start, 0.0))

    async def chirp(self):
        with contextlib.suppress(OSError):
            start = time.monotonic()
            await self.finish(start, await self.say(chirp(), start, 0.0))
            await self.listen()

    async def called(self, before, noise):
        """The name. What the rover sends meanwhile waits in the socket."""
        if self.answer and not self.answer.done():
            await self.open(0)                  # half duplex: thinking or speaking
            return
        self.listener.idle()
        self.nudged, self.turns = False, 0
        try:
            await self.brain.named()
        except BrainError as exc:               # quiet hours, or the Deck is talking with its owner: no sound
            print("not now:", exc, flush=True)
            await self.open(0)
        except (OSError, ValueError, asyncio.TimeoutError) as exc:
            print("brain not reachable:", type(exc).__name__, flush=True)
            await self.open(0)
            self.answer = asyncio.create_task(self.sorry())
        else:
            self.listener.begin(before=before, noise=noise)
            await self.open(6000)

    async def heard(self, pcm):
        if self.listener.on and (self.unsure or not (self.answer and not self.answer.done())):
            await self.act(self.listener.push(pcm))

    async def act(self, what):
        if self.unsure:
            if isinstance(what, bytes):
                self.ready = what
        elif isinstance(what, bytes):
            if self.listener.quick:             # keep listening while the Deck looks for words in it
                self.unsure = True
                self.listener.begin()
            self.answer = asyncio.create_task(self.respond(what))
        elif what == "give_up":
            await self.open(0)

    async def take(self, msg):
        kind, seq, tag, body = unpack(self.key, msg.data)
        if tag != self.tag or seq <= self.last:
            raise ValueError("old message")
        self.last = seq
        if kind == "A" and len(body) == FRAME * 2:
            await self.heard(body)
        elif kind == "K" and len(body) == 4:
            before, noise = struct.unpack("<HH", body)
            await self.called(min(before, int(2 * FRAMES_S)), noise)
        elif kind == "Q":
            if self.listener.on:
                await self.act(self.listener.quiet())
        elif kind == "X":                       # it drives off, or has no loudspeaker
            self.listener.idle()
            self.unsure, self.ready = False, None
            if self.answer:
                self.answer.cancel()
            await self.send("X")                # clears what was still on its way
        elif kind == "D":
            self.car_played = struct.unpack("<I", body)[0] if len(body) == 4 else 0
            self.played.set()
        elif kind == "T":
            state = json.loads(body)
            self.state = {k: state[k] for k in ("battery", "mv", "charging", "front", "rear")
                          if type(state.get(k)) is int}
            if time.monotonic() >= self.told_at:
                self.told_at = time.monotonic() + 10
                print("rover state:", " ".join(f"{k}={state[k]}" for k in
                      ("battery", "mv", "charging", "ram", "ram_min", "bus_ms")
                      if type(state.get(k)) is int), flush=True)

    async def receive(self, until):
        """The next signed message before that time. Pings do not extend it."""
        msg = await asyncio.wait_for(self.ws.receive(), max(0, until - time.monotonic()))
        if msg.type != WSMsgType.BINARY:
            raise ValueError("no greeting")
        return msg, unpack(self.key, msg.data)

    async def run(self):
        until = time.monotonic() + self.PROVE
        _, (kind, self.last, _, nonce) = await self.receive(until)
        if kind != "H" or len(nonce) != 16:
            raise ValueError("no greeting")
        await self.send("W", nonce)
        # Anybody can record a greeting and send it again. Only the rover can answer with the new tag. It
        # does so with its state as soon as its microphone runs; if that fails, or it drives off, it tries again.
        msg, (kind, seq, tag, _) = await self.receive(until)
        if tag != self.tag or seq <= self.last or kind not in "AKQDTX":
            raise ValueError("old message")
        self.claim()
        print("rover connected, brain:", self.brain.name, flush=True)
        if isinstance(self.brain, SelfTest):
            self.answer = asyncio.create_task(self.brain.exercise(self))
        try:
            await self.take(msg)
            async for msg in self.ws:
                if msg.type != WSMsgType.BINARY:
                    break
                await self.take(msg)
        finally:
            if self.answer:
                self.answer.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await self.answer


class Gateway:
    STRANGERS, SAME = 8, 2          # connections that have not proven themselves: in all, from one address

    def __init__(self, key, brain):
        self.key, self.brain, self.busy, self.unproven = key, brain, False, []
        self.rover = None               # its connection, as the server knows it

    async def accept(self, req):
        peer = ipaddress.ip_address(req.remote or "0.0.0.0")
        if (req.headers.get("Origin") or not peer.is_private or self.busy
                or len(self.unproven) >= self.STRANGERS or self.unproven.count(peer) >= self.SAME):
            raise web.HTTPForbidden()
        ws = web.WebSocketResponse(timeout=1, max_msg_size=4096, compress=False, heartbeat=8)
        proven = False

        def claim():
            nonlocal proven
            if self.busy:
                raise ValueError("there is a rover already")
            self.busy = proven = True           # one rover; a dead link clears within the heartbeat
            self.rover = req.protocol
            self.unproven.remove(peer)

        self.unproven.append(peer)
        try:
            await ws.prepare(req)
            await Talk(self.key, ws, self.brain, claim).run()
        except (ValueError, OSError, asyncio.TimeoutError, TypeError) as exc:
            print("rover:", type(exc).__name__, flush=True)
        finally:
            if proven:
                self.busy, self.rover = False, None
            try:
                if ws.prepared:                 # else it was no WebSocket at all
                    await ws.close()
            finally:
                if not proven:
                    self.unproven.remove(peer)
        return ws

    async def sweep(self, server):
        """Connections that ask for nothing never reach accept(), and a few hundred would use up every file."""
        since = {}
        while True:
            now, each = time.monotonic(), {}
            since = {c: since.get(c, now) for c in server.connections if c is not self.rover}
            for c, start in since.items():      # oldest first
                peer = c.transport and c.transport.get_extra_info("peername")
                each[peer and peer[0]] = count = each.get(peer and peer[0], 0) + 1
                if now - start > Talk.PROVE + 2 or count > self.SAME + 2:
                    c.force_close()
            await asyncio.sleep(.2)

    def app(self):
        app = web.Application()
        app.router.add_get("/voice", self.accept)
        return app


async def serve(key, bind, port, brain):
    gateway = Gateway(key, brain)
    runner = web.AppRunner(gateway.app(), access_log=None, shutdown_timeout=1)
    await runner.setup()
    await web.TCPSite(runner, bind, port).start()
    sweeper = asyncio.create_task(gateway.sweep(runner.server))
    print(f"voice gateway on port {port}, brain: {brain.name}", flush=True)
    try:
        return await (brain.verdict() if isinstance(brain, SelfTest) else asyncio.Event().wait())
    finally:
        sweeper.cancel()
        await runner.cleanup()


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bind", required=True, help="this computer's own LAN IPv4")
    parser.add_argument("--port", type=int, default=PORT, help="the rover itself always uses %(default)s")
    parser.add_argument("--voice-key", required=True, type=Path, help="from voice_key.py, not the pairing file")
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--brain", help="local socket of the Deck's conversation")
    which.add_argument("--fake-echo", action="store_true", help="sound test only: repeats what it hears")
    which.add_argument("--self-test", type=int, metavar="N", help="N chirps without anybody present, then exit")
    args = parser.parse_args()
    lan = ipaddress.IPv4Address(args.bind)
    if not lan.is_private or lan.is_unspecified:
        parser.error("--bind needs this computer's own LAN IPv4")
    if args.self_test is not None and not 1 <= args.self_test <= 100:
        parser.error("--self-test takes 1 to 100")
    brain = FakeEcho() if args.fake_echo else SelfTest(args.self_test) if args.self_test else Brain(args.brain)
    with contextlib.suppress(KeyboardInterrupt):
        raise SystemExit(asyncio.run(serve(voice_key(args.voice_key), args.bind, args.port, brain)))
