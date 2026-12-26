"""TinyRover CoreS3 signed application packer and authenticated LAN sender."""
import argparse
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import struct
import time

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.exceptions import InvalidSignature

HEADER = struct.Struct("!4sII32s")
HELLO = struct.Struct("!4sIBB16s")
SIGN = ec.ECDSA(hashes.SHA256())
PIN = Path(__file__).resolve().parents[1] / "firmware/cores3/TinyRover/OtaPublic.h"


def check(condition, error):
    if not condition:
        raise ValueError(error)


def public():
    match = re.search(r'otaPublic\[\]\s*=\s*\{([\d,\s]+)\}', PIN.read_text())
    check(match, "missing owner public key")
    return serialization.load_der_public_key(bytes(map(int, match[1].split(","))))


def private_file(path):
    info = path.stat()
    check(info.st_uid == os.getuid() and not info.st_mode & 0o077, "require owner-only file")
    return path.read_bytes()


def pairing(path):
    data = private_file(path)
    key = data[113:145] if len(data) == 146 else data.rstrip(b"\r\n")
    check(re.fullmatch(rb"[a-f0-9]{32}", key), "invalid pairing file")
    return key


def manifest(app, pub):
    check(1024 <= len(app) <= 0x640000 and app[0] == 0xe9 and app[12:14] == b"\x09\0"
          and app[32:36] == b"\x32\x54\xcd\xab", "expected ESP32-S3 app image")
    check(hmac.compare_digest(hashlib.sha256(app[:-32]).digest(), app[-32:]), "image checksum")
    marks = set(re.findall(rb"TR-MAC-RGB-OTA:([1-9]\d{0,9}):([a-f0-9]{24})", app))
    check(len(marks) == 1, "missing or ambiguous version")
    version, fingerprint = marks.pop()
    der = pub.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    check(fingerprint == hashlib.sha256(der).hexdigest()[:24].encode(), "signer mismatch")
    check(int(version) <= 0xffffffff, "version overflow")
    return HEADER.pack(b"TRS3", int(version), len(app), hashlib.sha256(app).digest())


def pack(app, key):
    head = manifest(app, key.public_key())
    sig = key.sign(head, SIGN)
    return head + bytes([len(sig)]) + sig + app


def unpack(data, pub):
    check(len(data) > 45 and 8 <= data[44] <= 72, "bad envelope")
    offset = 45 + data[44]
    pub.verify(data[45:offset], data[:44], SIGN)
    check(data[:44] == manifest(data[offset:], pub), "manifest mismatch")
    return HEADER.unpack(data[:44])[1], data[:44], data[44:offset], data[offset:]


def read(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("peer closed")
        buf.extend(chunk)
    return bytes(buf)


def exchange(sock, key, bundle=None):
    nonce = secrets.token_bytes(16)
    sock.sendall(nonce)
    hello = read(sock, HELLO.size)
    transcript = nonce + hello
    check(hmac.compare_digest(read(sock, 32), hmac.digest(key, transcript, "sha256")), "peer authentication")
    magic, version, slot, trial, _ = HELLO.unpack(hello)
    check(magic == b"TR01" and slot in (16, 17) and trial in (0, 1), "bad hello")
    if bundle:
        new, head, signature, app = bundle
        check(not trial and new > version, "trial or non-increasing version")
        sock.sendall(head + hmac.digest(key, transcript + head, "sha256") + signature)
        check(read(sock, 1) == b"R", "not ready")
        sock.settimeout(125)
        sock.sendall(app)
        check(read(sock, 1) == b"B", "readback failed")
    return version, slot, trial


def verify_capture(root, previous, version, now):
    """Check a dedicated local station's capture directory after confirmation."""
    runs = set(root.glob("*/run.json")) - previous
    check(len(runs) == 1, "expected exactly one new station session")
    run = runs.pop()
    hello = json.loads(run.read_bytes())["device"]
    check(hello["ota"].startswith(f"TR-MAC-RGB-OTA:{version}:")
          and hello["trial"] == 1 and hello["reset_reason"] == 3, "unexpected boot")
    log = (run.parent / "events.jsonl").read_bytes()
    rows = [json.loads(line) for line in log.split(b"\n")[:-1]]
    frames = [row for row in rows if row.get("type") == "frame"]
    check(len(frames) >= 3 and 0 <= now - frames[-1]["logged_ns"] < 1_000_000_000,
          "no fresh frames")
    check(frames[-1]["logged_ns"] - frames[0]["logged_ns"] >= 10_000_000_000,
          "short stream")
    for i, frame in enumerate(frames):
        check(frame["active"] == "STOP" and frame["jpeg_mode"] == "RGB", "unexpected frame")
        if i:
            last = frames[i-1]
            check(frame["seq"] > last["seq"] and
                  0 < frame["logged_ns"] - last["logged_ns"] < 1_000_000_000,
                  "interrupted stream")
    return len(frames)


def init_public(key):
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ValueError("expected a P-256 signing key")
    der = key.public_key().public_bytes(serialization.Encoding.DER,
                                        serialization.PublicFormat.SubjectPublicKeyInfo)
    fingerprint = hashlib.sha256(der).hexdigest()[:24]
    header = ('#pragma once\n#define TR_KEY_ID "' + fingerprint + '"\n'
              'static const uint8_t otaPublic[] = {' + ','.join(map(str, der)) + '};\n')
    with PIN.open("x") as out:
        out.write(header)


def run(args):
    if args.op == "init-public":
        init_public(serialization.load_pem_private_key(private_file(args.key), None))
        return
    if args.op == "sign":
        key = serialization.load_pem_private_key(private_file(args.key), None)
        data = pack(args.app.read_bytes(), key)
        bundle = unpack(data, public())
        with args.out.open("xb") as out:
            out.write(data)
        print("signed", bundle[0], hashlib.sha256(bundle[-1]).hexdigest())
        return
    ip = ipaddress.IPv4Address(args.host)
    check(any(ip in ipaddress.ip_network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")),
          "expected LAN IPv4")
    key = pairing(args.pair_key)

    def contact(bundle=None):
        with socket.create_connection((str(ip), 3232), timeout=6) as sock:
            return exchange(sock, key, bundle)

    if args.op == "status":
        print("version=%d slot=%d trial=%d" % contact())
        return
    bundle = unpack(args.package.read_bytes(), public())
    if args.captures:
        check(args.captures.is_dir(), "missing local capture root")
        previous = set(args.captures.glob("*/run.json"))
    old, slot, _ = contact(bundle)
    print("readback OK, waiting for reboot and RGB confirmation", flush=True)
    deadline = time.monotonic() + 100
    seen = False
    while time.monotonic() < deadline:
        time.sleep(2)
        try:
            v, active, pending = contact()
        except OSError:
            continue
        if v == bundle[0] and active != slot:
            seen = True
            if not pending:
                if args.captures:
                    time.sleep(12)
                    check(contact() == (v, active, 0), "changed boot state")
                    count = verify_capture(args.captures, previous, v, time.monotonic_ns())
                    print("single boot, RGB STOP frames", count)
                print("confirmed", v, active)
                return
        elif seen and v == old and active == slot:
            raise ValueError("rolled back")
    raise ValueError("unconfirmed, inspect status before retrying")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="op", required=True)
    sub.add_parser("init-public").add_argument("--key", required=True, type=Path)
    sign = sub.add_parser("sign")
    for arg in ("key", "app", "out"):
        sign.add_argument("--" + arg, required=True, type=Path)
    for op in ("status", "push"):
        p = sub.add_parser(op)
        p.add_argument("--host", required=True)
        p.add_argument("--pair-key", required=True, type=Path)
        if op == "push":
            p.add_argument("--captures", type=Path, help="verify single session at local station")
            p.add_argument("--package", required=True, type=Path)
    try:
        run(parser.parse_args())
    except (OSError, ValueError, InvalidSignature, TypeError, KeyError) as exc:
        parser.exit(1, "OTA incomplete (%s). Check status before retrying.\n" % type(exc).__name__)
