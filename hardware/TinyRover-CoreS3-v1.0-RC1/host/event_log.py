"""The log of a recording: events.jsonl while it is written, events.jsonl.gz once it was compressed. Same lines.

Everything that reads finished recordings opens the log here, so it does not matter which of the two is there.
Programs that follow the running car read events.jsonl itself: a log that is still written is never compressed.
"""
import gzip
import hashlib
import os
import struct
from pathlib import Path

NAME, PACKED = "events.jsonl", "events.jsonl.gz"
MOST = 4 * 1024**3 - 1                  # gzip keeps the size of the content in 32 bits


def has_log(folder):
    return (Path(folder) / NAME).is_file() or (Path(folder) / PACKED).is_file()


def open_log(folder, binary=False):
    """Lines of text, broken letters replaced; or bytes. The plain file may be replaced at any moment."""
    folder, how = Path(folder), {} if binary else dict(encoding="utf-8", errors="replace")
    mode = "rb" if binary else "rt"
    try:
        return open(folder / NAME, mode, **how)
    except FileNotFoundError:
        try:
            return gzip.open(folder / PACKED, mode, **how)
        except FileNotFoundError:
            raise FileNotFoundError(folder / NAME) from None


def log_size(folder):
    """Bytes of the lines themselves, the same before and after compressing."""
    folder = Path(folder)
    try:
        return (folder / NAME).stat().st_size
    except FileNotFoundError:
        with open(folder / PACKED, "rb") as f:
            f.seek(-4, os.SEEK_END)
            return struct.unpack("<I", f.read(4))[0]


def compress(folder):
    """Replace a finished log by its compressed twin. (bytes before, bytes after), or None when nothing was done.

    The twin is read back and compared before the plain file goes. Cut off at any point, one whole log is left."""
    plain, packed = Path(folder) / NAME, Path(folder) / PACKED
    try:
        before = plain.stat()
    except FileNotFoundError:
        return None
    for old in Path(folder).glob(PACKED + ".*"):
        old.unlink(missing_ok=True)                 # of a run that was cut off
    temp = Path(folder) / f"{PACKED}.{os.getpid()}"     # two of these at once must not write into one file
    if before.st_size > MOST:
        return None
    wrote, back = hashlib.sha256(), hashlib.sha256()
    try:
        with open(plain, "rb") as source, open(temp, "wb") as raw:
            with gzip.GzipFile(NAME, "wb", 6, raw, mtime=0) as out:
                while part := source.read(1 << 20):
                    wrote.update(part)
                    out.write(part)
            raw.flush()
            os.fsync(raw.fileno())
        with gzip.open(temp, "rb") as again:
            while part := again.read(1 << 20):
                back.update(part)
        now = plain.stat()
        if (wrote.digest() != back.digest()
                or (now.st_size, now.st_mtime_ns, now.st_ino) != (before.st_size, before.st_mtime_ns, before.st_ino)):
            return None                             # somebody still writes it, or the disk is at fault
        os.utime(temp, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = temp.stat().st_size
        os.replace(temp, packed)
        if hasattr(os, "O_DIRECTORY"):
            ident = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(ident)                     # the new name is on the disk before the old one goes
            finally:
                os.close(ident)
        plain.unlink(missing_ok=True)
        return before.st_size, after
    except FileNotFoundError:
        return None                                 # another one was faster
    finally:
        temp.unlink(missing_ok=True)
