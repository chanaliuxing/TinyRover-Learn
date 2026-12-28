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
        self.frames, self.turns, self.fail, self.long, self.closed = [], [], False, 0, False

    def forget(self):
        pass

    async def wake(self, pcm):
        self.frames.append(pcm)
        return pcm == LOUD and self.frames.count(LOUD) == 3

    async def turn(self, wav, state):
        self.turns.append((v.from_wav(wav), state))
        if self.fail:
            raise OSError("down")
        try:
            yield "speech", v.to_wav(LOUD * (self.long or 5))
        finally:
            self.closed = True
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

    async def test_driving_off_ends_the_answer(self):
        self.brain.long = 250                           # 10 s
        await self.wake()
        for pcm in [LOUD] * 10 + [SOFT] * v.Listener.TAIL:
            await self.rover.send("A", pcm)
        self.assertEqual((await self.rover.next())[0], "P")
        await self.rover.send("X")
        kinds = []
        with self.assertRaises(asyncio.TimeoutError):
            while True:
                kinds.append(v.unpack(KEY, (await self.rover.ws.receive(timeout=.3)).data)[0])
        self.assertEqual(kinds, ["P"] * (len(kinds) - 1) + ["X"])       # X comes last and clears the rest
        self.assertLess(len(kinds), 45)
        self.assertTrue(self.brain.closed)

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


class WithoutAnybody(unittest.IsolatedAsyncioTestCase):
    async def play(self, rounds, answers, drives_off=False):
        brain = v.SelfTest(rounds)
        client = TestClient(TestServer(v.Gateway(KEY, brain).app()))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        rover = Rover(await client.ws_connect("/voice"))
        await rover.greet()
        for answer in answers:
            await rover.send("A", LOUD)                 # noise in the room changes nothing
            self.assertEqual(await rover.speech(), v.chirp())
            await rover.send("D", struct.pack("<I", answer))
        if drives_off:
            await rover.send("X")
        return await asyncio.wait_for(brain.verdict(), 8), brain.passed

    async def test_every_changeover_must_be_answered(self):
        good, silent, driving = await asyncio.gather(
            self.play(2, [2560, 2560]), self.play(2, [2560, 1920]), self.play(3, [2560], drives_off=True))
        self.assertEqual((good, silent, driving), ((0, 2), (1, 1), (1, 1)))


class DeckSocket(unittest.IsolatedAsyncioTestCase):
    """Format v1 as agreed with DeckLead, against a FAKE Deck."""

    async def asyncSetUp(self):
        self.seen, self.script = [], []
        folder = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(folder.cleanup)
        self.server = await asyncio.start_unix_server(self.deck, folder.name + "/s")
        self.brain = v.Brain(folder.name + "/s")

    async def asyncTearDown(self):
        await self.brain.close()
        self.server.close()

    async def deck(self, reader, writer):
        while True:
            try:
                size = struct.unpack("!I", await reader.readexactly(4))[0]
            except asyncio.IncompleteReadError:
                return writer.close()
            head, _, body = (await reader.readexactly(size)).partition(b"\n")
            m = json.loads(head)
            self.seen.append((m, body))
            replies = []
            if m["type"] == "audio" and body == LOUD:
                replies = [({"type": "wake", "session": "s1"}, b"")]
            elif m["type"] == "turn":
                replies = [({"session": m["session"], "id": m["id"], **r}, b) for r, b in self.script]
            for reply, sound in replies:
                if reply["type"] == "hangup":
                    return writer.close()
                data = json.dumps({"v": 1, **reply}).encode() + b"\n" + sound
                writer.write(struct.pack("!I", len(data)) + data)

    async def wake(self):
        await self.brain.wake(LOUD)
        await asyncio.sleep(.05)
        self.assertTrue(await self.brain.wake(SOFT))
        self.assertFalse(await self.brain.wake(SOFT))

    async def turn(self):
        return [x async for x in self.brain.turn(b"RIFF", {"battery": 80})]

    async def test_a_turn_ignores_what_is_not_its_own(self):
        self.script = [({"type": "accepted"}, b""), ({"type": "speech", "seq": 1, "id": 99}, b"late"),
                       ({"type": "speech", "seq": 1, "session": "old"}, b"old"), ({"type": "heard", "text": "hi"}, b""),
                       ({"type": "working"}, b""), ({"type": "speech", "seq": 1}, b"one"),
                       ({"type": "speech", "seq": 2}, b"two"), ({"type": "done", "route": "muse"}, b"")]
        await self.wake()
        want = [("speech", b"one"), ("speech", b"two"), ("done", "muse")]
        self.assertEqual([await self.turn(), await self.turn()], [want, want])
        self.assertNotIn("cancel", [m["type"] for m, _ in self.seen])

    async def test_a_late_wake_is_forgotten(self):
        await self.brain.wake(LOUD)
        await asyncio.sleep(.05)
        self.brain.woke -= 2                            # as if the car had been silent for 2 s
        self.assertFalse(await self.brain.wake(SOFT))
        await self.brain.wake(LOUD)
        await asyncio.sleep(.05)
        self.brain.forget()
        self.assertFalse(await self.brain.wake(SOFT))

    async def test_an_abandoned_long_answer_does_not_block_the_link(self):
        await self.wake()
        self.script = [({"type": "speech", "seq": i + 1}, b"x") for i in range(200)] + [({"type": "hangup"}, b"")]
        turn = self.brain.turn(b"RIFF", {})
        self.assertEqual(await turn.__anext__(), ("speech", b"x"))
        await asyncio.sleep(.05)
        await turn.aclose()
        await asyncio.sleep(.1)
        self.assertTrue(self.brain.pump.done())
        await self.wake()

    async def test_lost_audio_is_marked_once(self):
        await self.brain.wake(SOFT)
        self.brain.BACKLOG = 0                          # as if the Deck took nothing
        await self.brain.wake(SOFT)
        self.brain.BACKLOG = 32000
        await self.brain.wake(SOFT)
        await self.brain.wake(SOFT)
        await asyncio.sleep(.05)
        self.assertEqual([m.get("gap") for m, _ in self.seen], [None, True, None])

    async def test_no_session_no_question(self):
        self.assertFalse(await self.brain.wake(SOFT))
        with self.assertRaises(OSError):
            await self.turn()
        self.assertEqual([m["type"] for m, _ in self.seen if m["type"] == "turn"], [])

    async def test_busy_hangup_and_a_new_connection(self):
        await self.wake()
        self.script = [({"type": "error", "reason": "busy"}, b"")]
        with self.assertRaisesRegex(v.BrainError, "busy"):
            await self.turn()
        self.script = [({"type": "error", "reason": "words of a person"}, b"")]
        with self.assertRaisesRegex(v.BrainError, "internal"):
            await self.turn()
        self.script = [({"type": "hangup"}, b"")]
        with self.assertRaises(OSError):
            await self.turn()
        with self.assertRaises(OSError):            # the old session does not outlive its connection
            await self.turn()
        await self.wake()

    async def test_silence_and_wrong_order_are_cancelled(self):
        await self.wake()
        self.brain.PATIENCE = .1
        with self.assertRaises(asyncio.TimeoutError):
            await self.turn()
        self.script = [({"type": "speech", "seq": 2}, b"two")]
        with self.assertRaises(ValueError):
            await self.turn()
        await asyncio.sleep(.05)
        self.assertEqual([m["id"] for m, _ in self.seen if m["type"] == "cancel"], [1, 2])


if __name__ == "__main__":
    unittest.main()
