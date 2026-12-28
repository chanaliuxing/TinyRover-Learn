"""Voice gateway with a signed simulated rover and a FAKE brain, loopback only. No hardware, no models."""
import asyncio
import json
from pathlib import Path
import struct
import sys
import tempfile
import time
import unittest
import unittest.mock

import numpy as np
from aiohttp import WSServerHandshakeError
from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
import pretend_rover
import voice_gateway as v
import voice_key

KEY = b"0123456789abcdef0123456789abcdef"
LOUD = (np.sin(np.arange(v.FRAME) / 5) * 8000).astype("<i2").tobytes()
MIDDLE = (np.sin(np.arange(v.FRAME) / 5) * 2000).astype("<i2").tobytes()
SOFT = (np.sin(np.arange(v.FRAME) / 5) * 20).astype("<i2").tobytes()


class FakeBrain:
    """Wakes on the third loud frame. NOT the Deck."""
    name = "fake"

    def __init__(self):
        self.frames, self.turns, self.fail, self.long, self.closed = [], [], False, 0, False
        self.halted, self.reason = asyncio.Event(), None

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
            if not self.reason or self.long:
                yield "speech", v.to_wav(LOUD * (self.long or 5))
            if self.reason:
                raise v.BrainError(self.reason)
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
        self.assertEqual((await self.client.get("/voice")).status, 400)
        self.assertEqual((await self.client.get("/voice", headers={"Origin": "http://x"})).status, 403)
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
        fourth = Rover(await self.client.ws_connect("/voice"))
        await fourth.greet()
        await fourth.send("T", b"{}")
        await asyncio.sleep(.05)
        self.assertEqual((await self.client.get("/voice")).status, 403)

    async def test_strangers_and_recorded_greetings_keep_no_rover_out(self):
        with unittest.mock.patch.object(v.Talk, "PROVE", .5):
            await self.rover.greet()                    # a real greeting, sent again by somebody without the key
            silent = await self.client.ws_connect("/voice")
            with self.assertRaises(WSServerHandshakeError):
                await self.client.ws_connect("/voice")  # two from one address are enough
            pings = asyncio.create_task(self.keep_pinging(self.rover.ws))
            for ws in (self.rover.ws, silent):
                self.assertTrue((await ws.receive(timeout=3)).type.name.startswith("CLOS"))
            pings.cancel()
            await asyncio.sleep(.05)
            self.rover = Rover(await self.client.ws_connect("/voice"))
            await self.wake()

    async def keep_pinging(self, ws):
        while True:
            await ws.ping()
            await asyncio.sleep(.05)

    async def test_strangers_are_limited_in_all(self):
        with unittest.mock.patch.object(v.Gateway, "SAME", 99):
            for _ in range(v.Gateway.STRANGERS - 1):    # and the one from asyncSetUp
                await self.client.ws_connect("/voice")
            with self.assertRaises(WSServerHandshakeError):
                await self.client.ws_connect("/voice")

    async def test_connections_that_ask_for_nothing_are_closed_and_the_rover_stays(self):
        gateway = v.Gateway(KEY, FakeBrain())
        server = TestServer(gateway.app())
        await server.start_server()
        self.addAsyncCleanup(server.close)
        client = TestClient(server)
        self.addAsyncCleanup(client.close)
        rover = Rover(await client.ws_connect("/voice"))
        await rover.greet()
        await rover.send("T", b"{}")
        await asyncio.sleep(.05)
        with unittest.mock.patch.object(v.Talk, "PROVE", 0):
            idle = [await asyncio.open_connection("127.0.0.1", server.port) for _ in range(40)]
            await asyncio.sleep(.05)
            sweeper = asyncio.create_task(gateway.sweep(server.runner.server))
            await asyncio.sleep(.5)
            self.assertLessEqual(len(server.runner.server.connections), 1 + v.Gateway.SAME + 2)
            await asyncio.sleep(2)
            self.assertEqual(server.runner.server.connections, [gateway.rover])
            await rover.send("T", b"{}")
            self.assertTrue(gateway.busy)
            sweeper.cancel()
            for _, writer in idle:
                writer.close()

    async def test_what_the_gateway_signed_does_not_prove_a_rover(self):
        nonce = b"n" * 16
        await self.rover.ws.send_bytes(v.pack(KEY, "H", 0, 0, nonce))
        welcome = (await self.rover.ws.receive(timeout=3)).data
        await self.rover.ws.send_bytes(welcome)
        self.assertTrue((await self.rover.ws.receive(timeout=3)).type.name.startswith("CLOS"))

    async def failing(self, reason):
        self.brain.reason = reason
        await self.wake()
        for pcm in [LOUD] * 10 + [SOFT] * v.Listener.TAIL:
            await self.rover.send("A", pcm)

    async def test_the_owner_hears_that_it_failed(self):
        await self.failing("no_words")
        self.assertEqual((await self.rover.next())[0], "X")
        self.assertEqual(await self.rover.speech(), v.low_tone())

    async def test_busy_and_quiet_hours_stay_silent(self):
        for reason in ("busy", "unavailable"):
            self.brain.frames.clear()
            await self.failing(reason)
            self.assertEqual((await self.rover.next())[0], "X")
            with self.assertRaises(asyncio.TimeoutError):
                await self.rover.ws.receive(timeout=.3)
            await self.rover.ws.close()
            await asyncio.sleep(.05)
            self.rover = Rover(await self.client.ws_connect("/voice"))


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

    def tell(self, message):
        """The Deck speaks up in the middle of the current turn."""
        data = json.dumps({"v": 1, **self.brain.asking, **message}).encode() + b"\n"
        self.link.write(struct.pack("!I", len(data)) + data)

    async def deck(self, reader, writer):
        self.link = writer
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

    async def test_an_error_or_a_lost_deck_overtakes_the_speech(self):
        for hangs_up in (False, True):
            await self.wake()
            self.script = [({"type": "speech", "seq": i + 1}, b"x") for i in range(9)]
            turn = self.brain.turn(b"RIFF", {})
            await turn.__anext__()
            await asyncio.sleep(.05)
            self.assertFalse(self.brain.halted.is_set())
            self.link.close() if hangs_up else self.tell({"type": "error", "reason": "busy"})
            await asyncio.sleep(.05)
            self.assertTrue(self.brain.halted.is_set())
            with self.assertRaises(OSError):
                await turn.__anext__()
        await self.wake()                               # and a finished answer is spoken to its end
        self.script = [({"type": "speech", "seq": i + 1}, b"x") for i in range(9)] + [
            ({"type": "done", "route": "local"}, b""), ({"type": "hangup"}, b"")]
        turn = self.brain.turn(b"RIFF", {})
        await turn.__anext__()
        await asyncio.sleep(.05)
        self.assertFalse(self.brain.halted.is_set())
        self.assertEqual(len([x async for x in turn]), 9)

    async def test_a_long_answer_hides_no_error_and_loses_nothing(self):
        await self.wake()
        long = [({"type": "speech", "seq": i + 1}, b"x") for i in range(300)]
        self.script = long + [({"type": "done", "route": "local"}, b""), ({"type": "hangup"}, b"")]
        turn = self.brain.turn(b"RIFF", {})
        await turn.__anext__()
        await asyncio.sleep(.2)
        self.assertEqual(len([x async for x in turn]), 300)
        await self.wake()
        self.script = long
        turn = self.brain.turn(b"RIFF", {})
        await turn.__anext__()
        await asyncio.sleep(.2)
        self.tell({"type": "error", "reason": "busy"})
        await asyncio.sleep(.1)
        self.assertTrue(self.brain.halted.is_set())
        with self.assertRaisesRegex(v.BrainError, "busy"):
            await turn.__anext__()

    async def test_an_error_of_an_old_turn_stops_nothing(self):
        await self.wake()
        self.script = [({"type": "speech", "seq": 1}, b"one"), ({"type": "error", "reason": "busy", "id": 99}, b""),
                       ({"type": "done", "route": "local"}, b"")]
        self.assertEqual(await self.turn(), [("speech", b"one"), ("done", "local")])
        self.assertFalse(self.brain.halted.is_set())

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


class WholeLink(unittest.IsolatedAsyncioTestCase):
    """The pretend rover, the real gateway and a FAKE Deck, in real time on a free local port. Made-up sound."""
    asyncSetUpDeck, asyncTearDown = DeckSocket.asyncSetUp, DeckSocket.asyncTearDown
    deck, tell = DeckSocket.deck, DeckSocket.tell

    async def asyncSetUp(self):
        await self.asyncSetUpDeck()
        self.server_web = TestServer(v.Gateway(KEY, self.brain).app())
        await self.server_web.start_server()
        self.addAsyncCleanup(self.server_web.close)
        original = self.brain.wake

        async def wake(pcm):                            # the FAKE Deck wakes on this very sound
            return await original(LOUD if v.level(pcm) > 3000 else SOFT)
        self.brain.wake = wake

    async def ask(self, script, during=None, sound=LOUD * 25):
        self.script = script
        async with pretend_rover.rover("127.0.0.1", self.server_web.port, KEY) as car:
            async def work():
                if during:
                    asyncio.create_task(during(car))
                return await car.ask(sound), car
            return await pretend_rover.beside(car, work())

    async def test_a_question_is_answered(self):
        got, car = await self.ask([({"type": "speech", "seq": 1}, v.to_wav(LOUD * 25)), ({"type": "done"}, b"")])
        self.assertEqual((got["result"], got["spoken"], got["gaps"], car.wakes), ("answered", 1.0, 0, 1))
        self.assertTrue(.8 < got["first_sound"] < 2, got)

    async def test_a_tap_on_the_deck_silences_a_long_answer(self):
        pieces = [({"type": "speech", "seq": i + 1}, v.to_wav(LOUD * 25)) for i in range(20)]
        took = []

        async def tap(car):
            await car.until(lambda: car.speaking and car.played > v.RATE, 10)
            tapped = time.monotonic()
            self.tell({"type": "error", "reason": "busy"})
            await car.until(lambda: car.failed, 5)
            took.append(time.monotonic() - tapped)
        got, car = await self.ask(pieces, tap)
        self.assertEqual(got["result"], "error, silent")
        self.assertLess(took[0], .3)

    async def slow(self, car, *steps):
        """The Deck's messages at their own time, once it has the question."""
        await car.until(lambda: self.brain.asking, 10)
        for wait, message, sound in steps:
            await asyncio.sleep(wait)
            data = json.dumps({"v": 1, **self.brain.asking, **message}).encode() + b"\n" + sound
            self.link.write(struct.pack("!I", len(data)) + data)

    async def test_a_broken_answer_is_not_called_clean(self):
        speech = v.to_wav(LOUD * 25)
        got, _ = await self.ask([], lambda car: self.slow(
            car, (0, {"type": "speech", "seq": 1}, speech), (4.5, {"type": "speech", "seq": 2}, speech),
            (0, {"type": "done"}, b"")))
        self.assertEqual((got["result"], got["spoken"], got["gaps"]), ("answered", 2.0, 1))
        got, _ = await self.ask([], lambda car: self.slow(
            car, (0, {"type": "speech", "seq": 1}, speech), (4.5, {"type": "error", "reason": "internal"}, b"")))
        self.assertEqual(got["result"], "error, low tone")

    async def test_no_speech_a_pause_and_a_name_alone(self):
        got, car = await self.ask([({"type": "done"}, b"")])
        self.assertEqual((got["result"], car.wakes), ("no answer", 1))
        answer = [({"type": "speech", "seq": 1}, v.to_wav(LOUD * 25)), ({"type": "done"}, b"")]
        got, _ = await self.ask(answer, sound=LOUD * 25 + SOFT * 50 + LOUD * 25)
        self.assertEqual(got["result"], "answered before the question was over")
        got, _ = await self.ask(answer, sound=LOUD * 5)
        self.assertEqual(got["result"], "only a chirp")
        got, _ = await self.ask(answer, sound=LOUD * 5 + SOFT * 60 + LOUD * 9)
        self.assertEqual(got["result"], "answered")
        got, _ = await self.ask(answer, sound=LOUD * 5 + SOFT * 60 + LOUD * 25)
        self.assertEqual((got["result"], got.get("chirp"), got["spoken"]), ("answered", True, 1.0))
        got, _ = await self.ask(answer, sound=LOUD * 5 + SOFT * 60 + LOUD * 25 + SOFT * 50 + LOUD * 25)
        self.assertEqual((got["result"], got.get("chirp")), ("answered before the question was over", True))

    async def test_a_late_wake_and_a_slow_answer_are_not_the_next_wake(self):
        async with pretend_rover.rover("127.0.0.1", self.server_web.port, KEY) as car:
            async def work():
                original, late = self.brain.wake, []

                async def slow(pcm):                    # 4 s behind: the question counts as not heard
                    if v.level(pcm) > 3000 and not late:
                        late.append(time.monotonic() + 4)
                    return bool(late) and time.monotonic() > late[0] and len(late) < 2 and not late.append(0)
                self.brain.wake = slow
                self.brain.session = "s1"
                await self.brain.connect()
                asyncio.create_task(self.slow(car, (3, {"type": "speech", "seq": 1}, v.to_wav(LOUD * 25)),
                                              (0, {"type": "done"}, b"")))
                results = [await car.ask(LOUD * 25 + SOFT * 15)]
                car.source.extend(pretend_rover.frames(LOUD * 80))      # what the late wake then hears
                await car.until(lambda: self.brain.asking, 10)
                self.brain.wake = original
                results.append(await car.ask(MIDDLE * 25))              # nothing wakes on this
                return results
            results = await pretend_rover.beside(car, work())
        self.assertEqual([r["woke"] for r in results], [False, False])
        self.assertEqual(car.wakes, 0)

    async def test_false_wakes_are_counted_and_an_empty_test_is_refused(self):
        self.script = [({"type": "speech", "seq": 1}, v.to_wav(LOUD * 25)), ({"type": "done"}, b"")]
        for sound, seconds, wakes in ((LOUD * 8 + SOFT * 60, 3, 2), (MIDDLE * 15 + SOFT * 60, 4, 0)):
            async with pretend_rover.rover("127.0.0.1", self.server_web.port, KEY) as car:
                got = await pretend_rover.beside(car, car.false_wakes(sound, seconds))
                self.assertEqual(got, wakes)
                self.assertGreater(car.sent, 0)
                self.assertLessEqual(car.sent, seconds * v.FRAMES_S)
        async with pretend_rover.rover("127.0.0.1", self.server_web.port, KEY) as car:      # quiet after a wake is no fault
            with unittest.mock.patch.object(pretend_rover, "SHUT", 1):
                self.assertEqual(await pretend_rover.beside(car, car.false_wakes(LOUD * 8 + SOFT * 200, 5)), 1)
        async with pretend_rover.rover("127.0.0.1", self.server_web.port, KEY) as car:
            with self.assertRaisesRegex(ConnectionError, "nothing"):
                await pretend_rover.beside(car, car.false_wakes(SOFT * 25, 2))

    async def test_a_failed_question_gives_the_low_tone(self):
        self.script = [({"type": "error", "reason": "no_words"}, b"")]
        async with pretend_rover.rover("127.0.0.1", self.server_web.port, KEY) as car:
            async def work():
                results = [(await car.ask(LOUD * 25))["result"] for _ in range(2)]
                return results, await car.false_wakes(LOUD * 8 + SOFT * 60, 3)
            results, wakes = await pretend_rover.beside(car, work())
        self.assertEqual((results, wakes), (["error, low tone"] * 2, 4))

    async def test_a_wake_from_the_last_sound_before_the_gate_closed(self):
        async with pretend_rover.rover("127.0.0.1", self.server_web.port, KEY) as car:
            async def work():
                original = self.brain.wake

                async def last(pcm):                    # woken by the end of the sound, as the gate closes
                    hit = car.gate.left == 0 and car.sent > 0
                    if hit:
                        self.brain.wake = original
                        self.brain.session = "s1"
                    return hit
                self.brain.wake = last
                return [(await car.ask(MIDDLE * 25))["woke"], (await car.ask(MIDDLE * 25))["woke"]]
            self.assertEqual(await pretend_rover.beside(car, work()), [True, False])

    async def test_another_key_is_refused(self):
        with self.assertRaises(ConnectionError):
            async with pretend_rover.rover("127.0.0.1", self.server_web.port, b"x" * 32):
                pass


class Key(unittest.TestCase):
    def test_only_the_voice_key_is_taken(self):
        with tempfile.TemporaryDirectory() as folder:
            pairing, out = Path(folder, "pair"), Path(folder, "voice")
            pairing.write_bytes(KEY)
            pairing.chmod(0o600)
            argv = ["voice_key.py", "--pair-key", str(pairing), "--output", str(out)]
            with unittest.mock.patch("sys.argv", argv), unittest.mock.patch("builtins.print") as said:
                voice_key.main()
                with self.assertRaises(FileExistsError):
                    voice_key.main()
            # The same example as in the Deck's design.
            self.assertEqual(out.read_text(), "4a21f9d715b610168b547efab128db959efd64d8a124eb07cbe5e17edffb884a")
            self.assertEqual(voice_key.voice_key(out), voice_key.derive(KEY))
            said.assert_called_once_with("voice key written, fingerprint", "5f0841776384")
            with self.assertRaises(ValueError):
                voice_key.voice_key(pairing)
            out.chmod(0o644)
            with self.assertRaises(ValueError):
                voice_key.voice_key(out)


if __name__ == "__main__":
    unittest.main()
