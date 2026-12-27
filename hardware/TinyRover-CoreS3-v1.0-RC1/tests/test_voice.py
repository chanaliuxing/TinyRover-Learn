"""Voice gateway with a signed simulated rover and a FAKE brain, loopback only. No hardware, no models."""
import asyncio
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest

import numpy as np
from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
import voice_gateway as v

KEY = b"0123456789abcdef0123456789abcdef"
LOUD = (np.sin(np.arange(v.FRAME) / 5) * 8000).astype("<i2").tobytes()
SOFT = (np.sin(np.arange(v.FRAME) / 5) * 20).astype("<i2").tobytes()


class FakeBrain:
    """Wakes on the third loud frame. NOT the Deck."""
    name = "fake"

    def __init__(self):
        self.frames, self.turns, self.fail = [], [], False

    async def wake(self, pcm):
        self.frames.append(pcm)
        return pcm == LOUD and self.frames.count(LOUD) == 3

    async def turn(self, wav, state):
        self.turns.append((v.from_wav(wav), state))
        if self.fail:
            raise OSError("down")
        yield "speech", v.to_wav(LOUD * 5)
        yield "done", "local"


class Rover:
    def __init__(self, ws):
        self.ws, self.seq, self.tag, self.last = ws, 0, 0, 0

    async def send(self, kind, body=b"", **change):
        self.seq += 1
        await self.ws.send_bytes(v.pack(change.get("key", KEY), kind, change.get("seq", self.seq),
                                        change.get("tag", self.tag), body))

    async def next(self):
        kind, seq, tag, body = v.unpack(KEY, (await self.ws.receive(timeout=3)).data)
        assert seq > self.last
        self.last = seq
        return kind, tag, body

    async def greet(self):
        await self.send("H", b"n" * 16)
        kind, self.tag, body = await self.next()
        assert (kind, body) == ("W", b"n" * 16) and self.tag

    async def speech(self):
        """Everything up to E, as the rover's ring would get it."""
        pcm = b""
        while True:
            kind, _, body = await self.next()
            if kind == "E":
                return pcm
            assert kind in "PM", kind
            pcm += body if kind == "P" else b""


class Gateway(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.brain = FakeBrain()
        self.client = TestClient(TestServer(v.Gateway(KEY, self.brain).app()))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.rover = Rover(await self.client.ws_connect("/voice"))

    async def wake(self):
        await self.rover.greet()
        await self.rover.send("T", json.dumps({"battery": 80, "front": 640, "rear": -1, "why": "x"}).encode())
        for _ in range(3):
            await self.rover.send("A", LOUD)
        self.assertEqual((await self.rover.next())[0], "M")

    async def test_question_in_one_breath_then_follow_up(self):
        await self.wake()
        for pcm in [LOUD] * 10 + [SOFT] * v.Listener.TAIL:
            await self.rover.send("A", pcm)
        self.assertEqual(await self.rover.speech(), LOUD * 5)
        asked, state = self.brain.turns[0]
        self.assertTrue(asked.startswith(LOUD * 10))
        self.assertEqual(state, {"battery": 80, "front": 640, "rear": -1})
        woken = len(self.brain.frames)
        await self.rover.send("D", struct.pack("<I", 3200))
        self.assertEqual((await self.rover.next())[0], "M")
        for pcm in [LOUD] * 10:                         # no wake word needed now
            await self.rover.send("A", pcm)
        await self.rover.send("Q")                      # the rover's own gate closed
        await self.rover.speech()
        self.assertEqual((len(self.brain.turns), len(self.brain.frames)), (2, woken))

    async def test_only_the_name_gets_a_chirp_and_silence_ends_it(self):
        await self.wake()
        for _ in range(v.Listener.ANSWER):
            await self.rover.send("A", SOFT)
        self.assertEqual(await self.rover.speech(), v.chirp())
        await self.rover.send("D", b"\0" * 4)
        self.assertEqual((await self.rover.next())[0], "M")
        for _ in range(v.Listener.GIVE_UP + 1):
            await self.rover.send("A", SOFT)
        await self.rover.send("A", SOFT)
        await asyncio.sleep(.1)
        self.assertEqual(self.brain.turns, [])
        self.assertEqual(len(self.brain.frames), 3 + 2)  # listening for the name again

    async def test_a_failed_brain_silences_the_rover_and_the_next_call_works(self):
        self.brain.fail = True
        await self.wake()
        for pcm in [LOUD] * 10 + [SOFT] * v.Listener.TAIL:
            await self.rover.send("A", pcm)
        self.assertEqual((await self.rover.next())[0], "X")
        await self.rover.send("A", LOUD)
        await asyncio.sleep(.05)
        self.assertEqual(len(self.brain.frames), 4)

    async def test_wrong_key_old_message_and_second_rover_are_refused(self):
        self.assertEqual((await self.client.get("/voice")).status, 403)
        await self.rover.greet()
        await self.rover.send("A", LOUD, seq=1)
        self.assertTrue((await self.rover.ws.receive(timeout=3)).type.name.startswith("CLOS"))
        other = Rover(await self.client.ws_connect("/voice"))
        await other.send("H", b"n" * 16, key=b"x" * 32)
        self.assertTrue((await other.ws.receive(timeout=3)).type.name.startswith("CLOS"))
        third = Rover(await self.client.ws_connect("/voice"))
        await third.greet()
        await third.send("A", LOUD, tag=third.tag + 1)
        self.assertTrue((await third.ws.receive(timeout=3)).type.name.startswith("CLOS"))
        self.assertEqual(self.brain.frames, [])


class Sound(unittest.TestCase):
    def test_other_rates_become_the_rovers(self):
        import io
        import wave
        out = io.BytesIO()
        with wave.open(out, "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(24000)
            tone = (np.sin(2 * np.pi * 440 * np.arange(24000) / 24000) * 9000).astype("<i2")
            w.writeframes(np.repeat(tone, 2).tobytes())
        s = np.frombuffer(v.from_wav(out.getvalue()), "<i2")
        self.assertEqual(len(s), 16000)
        self.assertEqual(int(np.argmax(np.abs(np.fft.rfft(s)))), 440)
        with self.assertRaises(ValueError):
            v.from_wav(b"\0" * (v.MAX_WAV + 1))


class DeckSocket(unittest.IsolatedAsyncioTestCase):
    """The agreed socket, against a fake Deck."""

    async def test_wake_turn_error_and_restart(self):
        seen = []

        async def deck(reader, writer):
            def reply(message, body=b""):
                data = json.dumps(message).encode() + b"\n" + body
                writer.write(struct.pack("!I", len(data)) + data)
            with self.subTest("deck"):
                while True:
                    try:
                        size = struct.unpack("!I", await reader.readexactly(4))[0]
                    except asyncio.IncompleteReadError:
                        return
                    head, _, body = (await reader.readexactly(size)).partition(b"\n")
                    m = json.loads(head)
                    seen.append(m["type"])
                    if m["type"] == "audio" and body == LOUD:
                        reply({"type": "wake"})
                    elif m["type"] == "turn" and m["state"].get("battery") == 1:
                        writer.close()
                        return
                    elif m["type"] == "turn" and m["state"]:
                        reply({"type": "speech", "id": m["id"] - 1}, b"late")
                        reply({"type": "heard", "id": m["id"], "text": "hi"})
                        reply({"type": "speech", "id": m["id"]}, v.to_wav(LOUD))
                        reply({"type": "done", "id": m["id"], "route": "muse"})
                    elif m["type"] == "turn":
                        reply({"type": "error", "id": m["id"], "reason": "busy"})

        with tempfile.TemporaryDirectory(dir="/tmp") as folder:
            server = await asyncio.start_unix_server(deck, folder + "/s")
            brain = v.Brain(folder + "/s")
            self.assertFalse(await brain.wake(SOFT))
            await brain.wake(LOUD)
            await asyncio.sleep(.05)
            self.assertTrue(await brain.wake(SOFT))
            self.assertFalse(await brain.wake(SOFT))
            self.assertEqual([x async for x in brain.turn(b"RIFF", {"battery": 80})],
                             [("speech", v.to_wav(LOUD)), ("done", "muse")])
            with self.assertRaises(OSError):
                [x async for x in brain.turn(b"RIFF", {})]
            with self.assertRaises(OSError):
                [x async for x in brain.turn(b"RIFF", {"battery": 1})]
            self.assertFalse(await brain.wake(SOFT))        # connected again by itself
            await brain.close()
            server.close()


if __name__ == "__main__":
    unittest.main()
