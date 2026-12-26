"""Reads the owner-only pairing file. Kept apart from rover_ota.py so that driving needs
no cryptography package."""
import os
import re


def check(condition, error):
    if not condition:
        raise ValueError(error)


def private_file(path):
    info = path.stat()
    check(info.st_uid == os.getuid() and not info.st_mode & 0o077, "require owner-only file")
    return path.read_bytes()


def pairing(path):
    data = private_file(path)
    key = data[113:145] if len(data) == 146 else data.rstrip(b"\r\n")
    check(re.fullmatch(rb"[a-f0-9]{32}", key), "invalid pairing file")
    return key
