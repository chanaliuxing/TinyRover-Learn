import asyncio
import hashlib
import hmac
import os
import socket
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives import serialization
from cryptography.exceptions import InvalidSignature

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
import rover_ota as ota


def fixture():
    key = ec.generate_private_key(ec.SECP256R1())
    pub = key.public_key()
    der = pub.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    app = bytearray(1024)
    app[0] = 233
    app[12] = 9
    app[32:36] = bytes.fromhex("3254cdab")
    app.extend(b"TR-MAC-RGB-OTA:2:" + hashlib.sha256(der).hexdigest()[:24].encode())
    app.extend(hashlib.sha256(app).digest())
    return ota.pack(bytes(app), key), pub


def simulate(bundle, version=1, trial=0, wrong=False, interrupted=False):
    key = os.urandom(32)
    client, peer = socket.socketpair()
    client.settimeout(3)
    peer.settimeout(3)

    def server():
        with peer:
            nonce = ota.read(peer, 16)
            hello = ota.HELLO.pack(b"TR01", version, 16, trial, os.urandom(16))
            transcript = nonce + hello
            peer.sendall(hello + hmac.digest(key, transcript, "sha256"))
            if wrong or not bundle or trial or version >= bundle[0]:
                assert not peer.recv(1)
                return
            head = ota.read(peer, 44)
            assert head == bundle[1]
            assert ota.read(peer, 32) == hmac.digest(key, transcript + head, "sha256")
            assert ota.read(peer, len(bundle[2])) == bundle[2]
            peer.sendall(b"R")
            assert ota.read(peer, len(bundle[3])) == bundle[3]
            if not interrupted:
                peer.sendall(b"B")

    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(server)
        try:
            with client:
                return ota.exchange(client, os.urandom(32) if wrong else key, bundle)
        finally:
            result.result()


class TestOTA(unittest.TestCase):
    def test_signatures(self):
        package, pub = fixture()
        self.assertEqual(ota.unpack(package, pub)[0], 2)
        for i in (7, 11, 43, 46, -1):
            bad = bytearray(package)
            bad[i] ^= 1
            with self.assertRaises((ValueError, InvalidSignature)):
                ota.unpack(bytes(bad), pub)
        with self.assertRaises(InvalidSignature):
            ota.unpack(package, fixture()[1])

    def test_upload(self):
        bundle = ota.unpack(*fixture())
        self.assertEqual(simulate(None), (1, 16, 0))
        self.assertEqual(simulate(bundle), (1, 16, 0))
        for opts in (dict(version=2), dict(version=3), dict(trial=1), dict(wrong=True)):
            with self.assertRaises(ValueError):
                simulate(bundle, **opts)
        with self.assertRaises(ConnectionError):
            simulate(bundle, interrupted=True)


class TrialReceipt(unittest.IsolatedAsyncioTestCase):
    async def test_only_new_rgb_stop(self):
        from types import SimpleNamespace
        from station import Station, clock

        for trial, patch, expected in [
            (1, {}, True), (0, {}, False), (1, {"jpeg_mode": "L"}, False),
            (1, {"fresh": "gap"}, False), (1, {"active": "F"}, False),
            (1, {"age_upper_ns": 280000000}, False), (1, {"ingress_ns": 0}, False)
        ]:
            ws = SimpleNamespace(closed=False)
            sent = []

            async def send(op, proof):
                sent.append((op, proof))
                ws.closed = True

            frame = dict(jpeg_mode="RGB", active="STOP", fresh="fresh", seq=31,
                         ingress_ns=clock(), age_upper_ns=20000000)
            frame.update(patch)
            obj = SimpleNamespace(ws=ws, auto=None, hello=dict(trial=trial), frames=[frame],
                                  trial_frame=asyncio.Event(), send=send,
                                  heartbeat_wait=lambda: asyncio.sleep(.09))
            await Station.heartbeats(obj, ws)
            self.assertEqual(sent, [("HB", frame if expected else None)])


class StreamAcceptance(unittest.TestCase):
    def test_one_trial_only(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = root / 'new'
            run.mkdir()
            hello = dict(ota='TR-MAC-RGB-OTA:4:test', trial=1, reset_reason=3)
            (run / 'run.json').write_text(json.dumps(dict(device=hello)))
            frames = [dict(type='frame', active='STOP', jpeg_mode='RGB',
                           logged_ns=i * 500000000, seq=i) for i in range(1, 22)]

            def validate(rows, now=10600000000):
                (run / 'events.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
                return ota.verify_capture(root, set(), 4, now)

            self.assertEqual(validate(frames), 21)
            for patch in [dict(active='F'), dict(seq=1), dict(jpeg_mode='L')]:
                with self.assertRaises(ValueError):
                    validate([frames[0], dict(frames[1], **patch)] + frames[2:])
            with self.assertRaises(ValueError):
                validate(frames[:5] + frames[6:])
            with self.assertRaises(ValueError):
                validate(frames, 12000000000)
            (root / 'second').mkdir()
            (root / 'second/run.json').write_text('{}')
            with self.assertRaises(ValueError):
                validate(frames)
