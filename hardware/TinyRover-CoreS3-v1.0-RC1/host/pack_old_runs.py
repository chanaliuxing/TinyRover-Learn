"""Take the self-driven part of old recordings to another computer in one file. Changes and deletes nothing here.

    python pack_old_runs.py CAPTURES OUT.tar [--logs-only]          on the computer that has them
    python pack_old_runs.py --unpack OUT.tar FOLDER                 on the other one: FOLDER/<recording>/...

Of every recording since firmware V20 in which the car drove by itself: the lines of its log from those drives, unchanged
and compressed, and the pictures of those drives. Closed floor sessions retain the complete compressed log and
original markers, including exclusions. Hours of standing pictures stay behind. It holds pictures of the home: only for
a computer in the home, over the home's own network, never for Git or a cloud.
"""
import argparse
import contextlib
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tarfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from drive_labels import after                      # noqa: E402
from event_log import PACKED, open_log              # noqa: E402
from way_count import LATE_MS, recordings           # noqa: E402

PROOF = ("run.json", "context.json", "kinds.json", "DONE", "EXPERIENCE_CLOSED")
INSIDE = re.compile(r"[0-9]{8,24}-[0-9A-Fa-f]{1,32}-[0-9]+/(events\.jsonl\.gz|[0-9]+\.jpg|" +
                    "|".join(map(re.escape, PROOF)) + ")")
SPARE = 2 << 30


def drives(folder):
    """(lines of the log, pictures) of the self-driven part. The first line stays: it says when the recording began."""
    lines, seqs, last = [], [], None
    with open_log(folder, binary=True) as log:
        for i, line in enumerate(log):
            if i == 0:
                lines.append(line)
                continue
            if b'"roam"' not in line:
                continue
            try:
                e = json.loads(line)
                on = e.get("mode") == "ROAM"
                if on:
                    last = e["ms"]
                if last is None or not on and not 0 <= after(e["ms"], last) <= LATE_MS:
                    continue
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            lines.append(line)
            if on and e.get("type") == "frame":
                seqs.append(e["seq"])
    return (lines, seqs) if last is not None else ([], [])


def pack(captures, out, photos=True):
    out, captures = Path(out), Path(captures)
    if captures.resolve() in out.resolve().parents:
        raise SystemExit("OUT must not lie among the recordings")
    many = pictures = 0
    try:
        with tarfile.open(out, "x") as tar:
            for d in recordings([captures]):
                if d.is_symlink() or any((d / k).is_symlink() for k in (*PROOF, PACKED, "events.jsonl")):
                    raise ValueError("indirect recording")
                lines, seqs = drives(d)
                if not lines:
                    continue
                if shutil.disk_usage(out.parent).free < SPARE:
                    raise SystemExit("too little room on this disk")
                # Never drop a USB, holdout, context transition or restore receipt.
                # Without original closure and identity, the old archive is analysis-only.
                proof = [d / k for k in PROOF if (d / k).is_file()]
                if (d / "run.json").is_file() and any((d / k).is_file() for k in ("DONE", "EXPERIENCE_CLOSED")):
                    stream = io.BytesIO()
                    with open_log(d, binary=True) as source, gzip.GzipFile(fileobj=stream, mode="wb", compresslevel=6, mtime=0) as writer:
                        shutil.copyfileobj(source, writer)
                    raw = stream.getvalue()
                else:
                    raw = gzip.compress(b"".join(x if x.endswith(b"\n") else x + b"\n" for x in lines), 6, mtime=0)
                head = tarfile.TarInfo(f"{d.name}/{PACKED}")
                head.size, head.mode = len(raw), 0o600
                tar.addfile(head, io.BytesIO(raw))
                many += 1
                files = [d / f"{s}.jpg" for s in seqs if photos and type(s) is int and s >= 0]
                for file in proof + files:
                    if file.is_file() and not file.is_symlink():
                        raw = file.read_bytes()
                        head = tarfile.TarInfo(f"{d.name}/{file.name}")
                        head.size, head.mode = len(raw), 0o600
                        tar.addfile(head, io.BytesIO(raw))
                        pictures += file.suffix == ".jpg"
    except BaseException:
        if not isinstance(sys.exc_info()[1], FileExistsError):
            out.unlink(missing_ok=True)
        raise
    whole = hashlib.sha256()
    with open(out, "rb") as f:
        while part := f.read(1 << 20):
            whole.update(part)
    return dict(recordings=many, pictures=pictures, bytes=out.stat().st_size, sha256=whole.hexdigest())


def unpack(file, folder):
    """Checked as a whole first, then moved beside what is there. A file that is there already stays as it is."""
    folder = Path(folder)
    part = folder.with_name(folder.name + ".part")
    shutil.rmtree(part, ignore_errors=True)
    part.mkdir(mode=0o700, parents=True)
    with tarfile.open(file) as tar:
        for member in tar:
            if not member.isfile() or not INSIDE.fullmatch(member.name):
                raise ValueError("this is not a file that pack_old_runs.py made")
            (part / member.name).parent.mkdir(mode=0o700, exist_ok=True)
            with tar.extractfile(member) as source, open(part / member.name, "xb") as to:
                shutil.copyfileobj(source, to)
    # Never graft a new receipt onto an old cropped log, or vice versa.
    for source in part.iterdir():
        dest = folder / source.name
        if folder.is_symlink() or dest.is_symlink() or not (source / PACKED).is_file():
            raise ValueError("unexpected recording")
        if dest.exists():
            if (dest / "events.jsonl").exists():
                raise ValueError("mixed archive")
            for k in (*PROOF, PACKED):
                old, new = dest / k, source / k
                if old.is_symlink() or old.exists() != new.exists():
                    raise ValueError("different archive for this recording")
                if old.exists():
                    opener = gzip.open if k == PACKED else open
                    with opener(old, "rb") as a, opener(new, "rb") as b:
                        while True:
                            block = a.read(1 << 20)
                            if block != b.read(1 << 20):
                                raise ValueError("different archive for this recording")
                            if not block:
                                break
    new = 0
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    for source in list(part.iterdir()):
        dest = folder / source.name
        if not dest.exists():
            # A stop at any moment leaves either no recording or the complete one.
            new += sum(1 for _ in source.iterdir())
            source.rename(dest)
            continue
        for file in source.glob("*.jpg"):
            to = dest / file.name
            if not to.exists():
                file.rename(to)
                new += 1
    shutil.rmtree(part)
    return new


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("source", type=Path)
    p.add_argument("to", type=Path)
    p.add_argument("--unpack", action="store_true")
    p.add_argument("--logs-only", action="store_true", help="when the other computer has no room for the pictures")
    a = p.parse_args()
    os.umask(0o077)
    with contextlib.suppress(OSError):
        os.nice(19)
    print(json.dumps(dict(new=unpack(a.source, a.to)) if a.unpack else pack(a.source, a.to, not a.logs_only)))


if __name__ == "__main__":
    main()
