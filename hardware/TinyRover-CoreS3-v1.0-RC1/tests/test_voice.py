"""Voice gateway with a signed simulated rover and a FAKE brain, loopback only. No hardware, no models."""
import asyncio
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
import unittest.mock

import numpy as np
from aiohttp import WSMsgType, WSServerHandshakeError
from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
import pretend_rover
import voice_gateway as v
import voice_key

KEY = b"0123456789abcdef0123456789abcdef"
LOUD = (np.sin(np.arange(v.FRAME) / 5) * 8000).astype("<i2").tobytes()
NAME = (np.sin(np.arange(v.FRAME) / 5) * 2000).astype("<i2").tobytes()
SOFT = (np.sin(np.arange(v.FRAME) / 5) * 20).astype("<i2").tobytes()


class FakeBrain:
    """Says yes to every call of the name. NOT the Deck."""
    name = "fake"

    def __init__(self):
        self.named_times, self.no, self.turns, self.fail, self.long, self.closed = 0, None, [], False, 0, False
        self.halted, self.reason, self.wordless, self.think = asyncio.Event(), None, 0, 0

    async def named(self):
        self.named_times += 1
        if self.no:
            raise self.no

    async def turn(self, wav, state):
        self.turns.append((v.from_wav(wav), state))
        if self.fail:
            raise OSError("down")
        await asyncio.sleep(self.think)
        if len(self.turns) <= self.wordless:
            raise v.BrainError("no_words")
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

    async def called(self, before=2, noise=14):
        """It has heard its name: says so, and sends what it had heard until then."""
        await self.send("K", struct.pack("<HH", before, noise))
        for _ in range(before):
            await self.send("A", NAME)

    async def opened(self):
        """For how long the gateway wants to hear everything."""
        kind, _, body = await self.next()
        assert kind == "M", kind
        return struct.unpack("<H", body)[0]

    async def silent(self):
        try:
            await self.ws.receive(timeout=.3)
        except asyncio.TimeoutError:
            return True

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
        await self.rover.called()
        self.assertEqual(await self.rover.opened(), 6000)

    async def ask(self):
        await self.wake()
        for pcm in [LOUD] * 10 + [SOFT] * v.Listener.TAIL:
            await self.rover.send("A", pcm)
        self.assertEqual(await self.rover.opened(), 0)  # it need not send while we think

    async def test_question_in_one_breath_then_follow_up(self):
        await self.ask()
        self.assertEqual(await self.rover.speech(), LOUD * 5)
        asked, state = self.brain.turns[0]
        self.assertTrue(asked.startswith(NAME * 2 + LOUD * 10))        # the first word is never cut
        self.assertEqual(state, {"battery": 80, "front": 640, "rear": -1})
        await self.rover.send("D", struct.pack("<I", 3200))
        self.assertEqual(await self.rover.opened(), 6000)
        for pcm in [LOUD] * 10:                         # no name needed now
            await self.rover.send("A", pcm)
        await self.rover.send("Q")                      # the rover's own gate closed
        await self.rover.speech()
        self.assertEqual((len(self.brain.turns), self.brain.named_times), (2, 1))
        self.assertTrue(self.brain.turns[1][0].startswith(LOUD * 10))

    async def quiet_after(self, name=2, frames=0):
        """A call and then a second of silence."""
        await self.rover.greet()
        await self.rover.called(before=name)
        self.assertEqual(await self.rover.opened(), 6000)
        for _ in range(frames or v.Listener.ANSWER):
            await self.rover.send("A", SOFT)

    async def test_only_the_name_gets_a_chirp_and_silence_ends_it(self):
        self.brain.wordless = 1                         # the Deck finds only the name in it
        await self.quiet_after()
        self.assertEqual(await self.rover.speech(), v.chirp())
        await self.rover.send("D", b"\0" * 4)
        self.assertEqual(await self.rover.opened(), 6000)
        for _ in range(v.Listener.GIVE_UP + 1):
            await self.rover.send("A", SOFT)
        self.assertEqual(await self.rover.opened(), 0)  # nobody asks: no more sound until the name
        self.assertEqual(len(self.brain.turns), 1)
        await self.rover.called()
        self.assertEqual(await self.rover.opened(), 6000)

    async def test_a_short_question_that_was_over_when_the_name_was_known_is_answered(self):
        await self.quiet_after(name=30)
        self.assertEqual(await self.rover.opened(), 0)
        self.assertEqual(await self.rover.speech(), LOUD * 5)
        self.assertTrue(self.brain.turns[0][0].startswith(NAME * 30))
        await self.rover.send("D", struct.pack("<I", 3200))
        self.assertEqual(await self.rover.opened(), 6000)

    async def test_a_question_that_begins_while_the_deck_looks_for_one_is_not_lost(self):
        self.brain.wordless, self.brain.think = 1, .2
        for said_all in (True, False):
            self.brain.turns.clear()
            await self.quiet_after()
            question = [LOUD] * 10 + [SOFT] * v.Listener.TAIL
            first = question if said_all else question[:5]
            for pcm in first:
                await self.rover.send("A", pcm)
            await asyncio.sleep(.3)
            if not said_all:
                self.assertEqual(await self.rover.opened(), 6000)
                for pcm in question[5:]:
                    await self.rover.send("A", pcm)
            self.assertEqual(await self.rover.opened(), 0)
            self.assertEqual(await self.rover.speech(), LOUD * 5)
            self.assertEqual(len(self.brain.turns), 2)
            self.assertTrue(self.brain.turns[1][0].startswith(LOUD * 10))
            await self.rover.ws.close()
            await asyncio.sleep(.05)
            self.rover = Rover(await self.client.ws_connect("/voice"))

    async def test_twice_the_name_and_nothing_else_gets_a_chirp_first(self):
        self.brain.wordless, self.brain.think = 99, .2
        await self.quiet_after()
        for pcm in [LOUD] * 10 + [SOFT] * v.Listener.TAIL:             # the name again, while the Deck looks
            await self.rover.send("A", pcm)
        self.assertEqual(await self.rover.opened(), 0)
        self.assertEqual(await self.rover.speech(), v.chirp())
        self.assertEqual(len(self.brain.turns), 2)

    async def test_the_name_instead_of_a_follow_up_gets_a_chirp_and_then_the_low_tone(self):
        await self.ask()
        await self.rover.speech()
        self.brain.wordless = 99
        for tone in (v.chirp(), v.low_tone()):
            await self.rover.send("D", b"\0" * 4)
            self.assertEqual(await self.rover.opened(), 6000)
            for pcm in [LOUD] * 10 + [SOFT] * v.Listener.TAIL:
                await self.rover.send("A", pcm)
            self.assertEqual(await self.rover.opened(), 0)
            if tone == v.low_tone():
                self.assertEqual((await self.rover.next())[0], "X")
            self.assertEqual(await self.rover.speech(), tone)

    async def test_after_ten_answers_it_wants_to_be_called_again(self):
        await self.ask()
        for n in range(v.Talk.TURNS):
            await self.rover.speech()
            await self.rover.send("D", b"\0" * 4)
            if n < v.Talk.TURNS - 1:
                self.assertEqual(await self.rover.opened(), 6000)
                for pcm in [LOUD] * 10:
                    await self.rover.send("A", pcm)
                await self.rover.send("Q")
        self.assertTrue(await self.rover.silent())
        await self.rover.called()
        self.assertEqual(await self.rover.opened(), 6000)

    async def test_sound_nobody_asked_for_goes_nowhere(self):
        await self.rover.greet()
        for _ in range(60):
            await self.rover.send("A", LOUD)
        await self.rover.send("Q")
        self.assertTrue(await self.rover.silent())
        self.assertEqual((self.brain.turns, self.brain.named_times), ([], 0))

    async def test_do_not_disturb_and_busy_are_a_silent_no_and_a_lost_deck_is_heard(self):
        await self.rover.greet()
        for no in (v.BrainError("unavailable"), v.BrainError("busy")):
            self.brain.no = no
            await self.rover.called()
            self.assertEqual(await self.rover.opened(), 0)
            for pcm in [LOUD] * 20 + [SOFT] * v.Listener.TAIL:         # what was on its way
                await self.rover.send("A", pcm)
            await self.rover.send("Q")
            self.assertTrue(await self.rover.silent())
        for no in (OSError("gone"), asyncio.TimeoutError()):
            self.brain.no = no
            await self.rover.called()
            self.assertEqual(await self.rover.opened(), 0)
            self.assertEqual(await self.rover.speech(), v.low_tone())
            await self.rover.send("D", b"\0" * 4)
            await asyncio.sleep(.05)
        self.assertEqual(self.brain.turns, [])
        self.brain.no = None                            # and the next call works
        await self.rover.called()
        self.assertEqual(await self.rover.opened(), 6000)

    async def test_the_name_during_an_answer_changes_nothing(self):
        self.brain.long = 50
        await self.ask()
        await self.rover.called()
        kinds = []
        while "E" not in kinds:
            kind, _, body = await self.rover.next()
            kinds.append(kind)
            self.assertTrue(kind != "M" or body == b"\0\0")
        self.assertEqual((kinds.count("P"), kinds.count("M"), self.brain.named_times), (50, 1, 1))

    async def test_a_failed_brain_silences_the_rover_and_the_next_call_works(self):
        self.brain.fail = True
        await self.ask()
        self.assertEqual((await self.rover.next())[0], "X")
        await self.rover.called()
        self.assertEqual(await self.rover.opened(), 6000)

    async def test_driving_off_ends_the_answer(self):
        self.brain.long = 250                           # 10 s
        await self.ask()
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
        self.assertEqual((self.brain.turns, self.brain.named_times), ([], 0))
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
        await self.ask()

    async def test_the_owner_hears_that_it_failed(self):
        await self.failing("bad_audio")
        self.assertEqual((await self.rover.next())[0], "X")
        self.assertEqual(await self.rover.speech(), v.low_tone())

    async def test_busy_and_quiet_hours_stay_silent(self):
        for reason in ("busy", "unavailable"):
            await self.failing(reason)
            self.assertEqual((await self.rover.next())[0], "X")
            with self.assertRaises(asyncio.TimeoutError):
                await self.rover.ws.receive(timeout=.3)
            await self.rover.ws.close()
            await asyncio.sleep(.05)
            self.rover = Rover(await self.client.ws_connect("/voice"))


class CarSocket:
    """The car's own connection code (VoiceWire.h), compiled for this computer: voice_wire.cpp with a port."""
    program = None

    @classmethod
    async def connect(cls, port):
        self = cls()
        self.child = await asyncio.create_subprocess_exec(cls.program, str(port), stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        if (await self.receive(3)).type != WSMsgType.BINARY:
            raise WSServerHandshakeError(None, ())
        return self

    async def send_bytes(self, data):
        self.child.stdin.write(struct.pack(">H", len(data)) + data)

    async def receive(self, timeout=None):
        try:
            async with asyncio.timeout(timeout):
                size = struct.unpack(">H", await self.child.stdout.readexactly(2))[0]
                return SimpleNamespace(type=WSMsgType.BINARY, data=await self.child.stdout.readexactly(size))
        except asyncio.IncompleteReadError:
            return SimpleNamespace(type=WSMsgType.CLOSED, data=None)

    async def close(self):
        self.child.stdin.close()
        await self.child.wait()


@unittest.skipUnless(shutil.which("clang++"), "needs a C++ compiler")
class CarsOwnCode(Gateway):
    """Every test above once more, with the rover's end of the line being the code the car runs."""
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        CarSocket.program = f"{folder.name}/wire"
        subprocess.run(["clang++", "-std=c++17", "-O1", str(Path(__file__).with_name("voice_wire.cpp")), "-o", CarSocket.program], check=True)

    async def asyncSetUp(self):
        async def connect(_client, _path):
            ws = await CarSocket.connect(_client.port)
            self.addAsyncCleanup(ws.close)
            return ws
        patch = unittest.mock.patch.object(TestClient, "ws_connect", connect)
        patch.start()
        self.addCleanup(patch.stop)
        await super().asyncSetUp()

    async def test_strangers_and_recorded_greetings_keep_no_rover_out(self):
        self.skipTest("the bridge cannot ping on demand; what the gateway does is tested above")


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
            await asyncio.sleep(.05)                    # the D counts before it drives off
            await rover.send("X")
        return await asyncio.wait_for(brain.verdict(), 8), brain.passed

    async def test_every_changeover_must_be_answered(self):
        good, silent, driving = await asyncio.gather(
            self.play(2, [2560, 2560]), self.play(2, [2560, 1920]), self.play(3, [2560], drives_off=True))
        self.assertEqual((good, silent, driving), ((0, 2), (1, 1), (1, 1)))


class DeckSocket(unittest.IsolatedAsyncioTestCase):
    """Format v2, against a FAKE Deck."""

    async def asyncSetUp(self):
        self.seen, self.script, self.scripts, self.reply = [], [], [], {"type": "wake", "session": "s1"}
        folder = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(folder.cleanup)
        self.server = await asyncio.start_unix_server(self.deck, folder.name + "/s")
        self.brain = v.Brain(folder.name + "/s")

    async def asyncTearDown(self):
        await self.brain.close()
        self.server.close()

    def tell(self, message):
        """The Deck speaks up in the middle of the current turn."""
        data = json.dumps({"v": 2, **self.brain.asking, **message}).encode() + b"\n"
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
            if m["type"] == "named" and self.reply:
                replies = [(self.reply, b"")]
            elif m["type"] == "turn":
                replies = [({"session": m["session"], "id": m["id"], **r}, b) for r, b in (self.scripts.pop(0) if self.scripts else self.script)]
            for reply, sound in replies:
                if reply["type"] == "hangup":
                    return writer.close()
                data = json.dumps({"v": 2, **reply}).encode() + b"\n" + sound
                writer.write(struct.pack("!I", len(data)) + data)

    async def wake(self):
        await self.brain.named()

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

    async def test_only_the_name_and_the_question_reach_the_deck(self):
        self.script = [({"type": "done", "route": "local"}, b"")]
        await self.wake()
        await self.turn()
        self.assertEqual([(m["type"], m["v"], len(b)) for m, b in self.seen], [("named", 2, 0), ("turn", 2, 4)])

    async def test_a_no_a_silence_and_a_late_yes(self):
        for told, means in (("busy", "busy"), ("unavailable", "unavailable"), ("words of a person", "internal")):
            self.reply = {"type": "error", "reason": told}
            with self.assertRaisesRegex(v.BrainError, means):
                await self.brain.named()
        self.reply, self.brain.ANSWERS = None, .1
        with self.assertRaises(asyncio.TimeoutError):
            await self.brain.named()
        data = json.dumps({"v": 2, "type": "wake", "session": "late"}).encode() + b"\n"
        self.link.write(struct.pack("!I", len(data)) + data)
        await asyncio.sleep(.05)
        with self.assertRaises(OSError):                # nobody is waiting for it any more
            await self.turn()
        self.reply = {"type": "hangup"}
        with self.assertRaises(OSError):
            await self.brain.named()
        self.reply = {"type": "wake", "session": "s1"}
        await self.wake()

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

    async def test_no_session_no_question(self):
        with self.assertRaises(OSError):
            await self.turn()
        self.assertEqual(self.seen, [])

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


CALL = NAME * 20 + SOFT * 5


class WholeLink(unittest.IsolatedAsyncioTestCase):
    """The pretend rover, the real gateway and a FAKE Deck, in real time on a free local port. Made-up sound."""
    asyncSetUpDeck, asyncTearDown = DeckSocket.asyncSetUp, DeckSocket.asyncTearDown
    deck, tell = DeckSocket.deck, DeckSocket.tell

    async def asyncSetUp(self):
        await self.asyncSetUpDeck()
        self.server_web = TestServer(v.Gateway(KEY, self.brain).app())
        await self.server_web.start_server()
        self.addAsyncCleanup(self.server_web.close)

    async def ask(self, script, during=None, sound=LOUD * 25, known=25):
        """The car knows its name `known` frames into the sound: in time, or late, in the middle of the question."""
        self.script = script
        async with pretend_rover.rover("127.0.0.1", self.server_web.port, KEY) as car:
            async def work():
                if during:
                    asyncio.create_task(during(car))
                return await car.ask(CALL + sound, known), car
            return await pretend_rover.beside(car, work())

    async def test_a_question_is_answered(self):
        got, car = await self.ask([({"type": "speech", "seq": 1}, v.to_wav(LOUD * 25)), ({"type": "done"}, b"")])
        self.assertEqual((got["result"], got["spoken"], got["gaps"], car.unasked), ("answered", 1.0, 0, 0))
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
            data = json.dumps({"v": 2, **self.brain.asking, **message}).encode() + b"\n" + sound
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
        self.assertEqual(got["result"], "no answer")
        answer = [({"type": "speech", "seq": 1}, v.to_wav(LOUD * 25)), ({"type": "done"}, b"")]
        got, _ = await self.ask(answer, sound=LOUD * 25 + SOFT * 50 + LOUD * 25)
        self.assertEqual(got["result"], "answered before the question was over")
        only_the_name = [({"type": "error", "reason": "no_words"}, b"")]
        self.scripts = [only_the_name]
        got, _ = await self.ask(answer, sound=LOUD * 5)
        self.assertEqual(got["result"], "only a chirp")
        self.scripts = [only_the_name]
        got, _ = await self.ask(answer, sound=SOFT * 65 + LOUD * 25)
        self.assertEqual((got["result"], got.get("chirp"), got["spoken"]), ("answered", True, 1.0))

    async def test_a_name_that_is_known_late_costs_no_word(self):
        steps = [(np.sin(np.arange(v.FRAME) / (4 + i)) * 8000).astype("<i2").tobytes() for i in range(12)]
        for known in (25, 32, 37, 45):                  # with it, in the question, at its end, .3 s after it
            self.seen.clear()
            got, car = await self.ask([({"type": "speech", "seq": 1}, v.to_wav(LOUD * 25)), ({"type": "done"}, b"")],
                                      sound=b"".join(steps), known=known)
            self.assertEqual((got["result"], got.get("chirp"), car.unasked), ("answered", None, 0), known)
            asked = next(v.from_wav(b) for m, b in self.seen if m["type"] == "turn")
            self.assertIn(b"".join(steps), asked, known)

    async def test_without_the_name_nothing_leaves(self):
        async with pretend_rover.rover("127.0.0.1", self.server_web.port, KEY) as car:
            async def work():
                car.source.extend(pretend_rover.frames(LOUD * 75))
                await asyncio.sleep(4)
                return car.sent, len(self.seen)
            self.assertEqual(await pretend_rover.beside(car, work()), (0, 0))

    async def test_do_not_disturb_busy_and_then_yes(self):
        """What the car had sent before the no goes no further than the gateway."""
        self.script = [({"type": "speech", "seq": 1}, v.to_wav(LOUD * 25)), ({"type": "done"}, b"")]
        async with pretend_rover.rover("127.0.0.1", self.server_web.port, KEY) as car:
            async def work():
                results = []
                for reply in ({"type": "error", "reason": "unavailable"}, {"type": "error", "reason": "busy"},
                              {"type": "wake", "session": "s1"}):
                    self.reply = reply
                    results.append((await car.ask(CALL + LOUD * 25, 25))["result"])
                    if results[-1] == "refused":
                        self.assertLessEqual(car.sent, len(results) * pretend_rover.BEFORE)
                        self.assertEqual({m["type"] for m, _ in self.seen}, {"named"})
                return results
            self.assertEqual(await pretend_rover.beside(car, work()), ["refused", "refused", "answered"])
        self.assertEqual(car.unasked, 0)

    async def test_the_first_words_reach_the_deck_whole(self):
        self.script = [({"type": "done"}, b"")]
        steps = [(np.sin(np.arange(v.FRAME) / (4 + i)) * 8000).astype("<i2").tobytes() for i in range(20)]
        got, _ = await self.ask(self.script, sound=b"".join(steps))
        self.assertTrue(got["woke"])
        asked = next(v.from_wav(b) for m, b in self.seen if m["type"] == "turn")
        self.assertIn(b"".join(steps), asked)

    async def test_a_failed_question_gives_the_low_tone(self):
        self.script = [({"type": "error", "reason": "bad_audio"}, b"")]
        async with pretend_rover.rover("127.0.0.1", self.server_web.port, KEY) as car:
            async def work():
                return [(await car.ask(CALL + LOUD * 25, 25))["result"] for _ in range(2)]
            self.assertEqual(await pretend_rover.beside(car, work()), ["error, low tone"] * 2)
        self.script = [({"type": "error", "reason": "no_words"}, b"")]
        self.assertEqual((await self.ask(self.script))[0]["result"], "not understood, a chirp")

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
