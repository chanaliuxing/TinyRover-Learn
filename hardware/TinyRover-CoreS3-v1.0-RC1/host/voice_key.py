"""The key of the voice link alone: derived from the pairing key, which cannot be got back from it. So a
voice gateway that goes wrong gives nobody the rover's motors. See docs/Voice.md.

    python host/voice_key.py --pair-key PAIRING_FILE --output NEW_FILE     # run by hand, once per computer

Prints a fingerprint to compare between computers, never a key.
"""
import argparse
import hashlib
import hmac
import os
from pathlib import Path
import re

from pairing import check, pairing, private_file

LABEL = b"rover-voice-v1"


def derive(pairing_key):
    return hmac.digest(pairing_key, LABEL, "sha256")


def fingerprint(key):
    return hashlib.sha256(key).hexdigest()[:12]


def voice_key(path):
    """64 hex digits and nothing else: a pairing file (32) put here by mistake is refused."""
    data = private_file(path).rstrip(b"\r\n")
    check(re.fullmatch(rb"[a-f0-9]{64}", data), "not a voice key file")
    return bytes.fromhex(data.decode())


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pair-key", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    key = derive(pairing(args.pair_key))
    with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
        out.write(key.hex())
    print("voice key written, fingerprint", fingerprint(key))


if __name__ == "__main__":
    main()
