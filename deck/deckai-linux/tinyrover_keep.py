"""How long TinyRover recordings stay on the SSD (owner policy, 2026-12-21). Spec: docs section 20.

    bench     idle pictures: the newest 500 MB
    repeat    clips that were judged "repeat" or undone: 7 days, 500 MB
    shadow    recordings of a shadow test: 30 days, 1 GB
    accepted  labelled clips, evaluation routes too: never deleted by the program; the page warns at 4 GB, stops at
              5 GB and lets the owner delete a training place (`chosen` below), never an evaluation one
    models    only measured, with a warning at 800 MB: the queue still refers to every candidate it staged

Keep is the default. A round is deleted only when all of this holds: its folder name, its own run.json and (for
`repeat`) our index state/record.json agree on what it is; it holds only the station's own files; it has no labels;
no job manifest and no approval refers to it; the station cannot have it open. Anything else is counted as unknown
and stays. An unreadable index, an unreadable queue database or a failed store check stops all deletion.

A pass first moves a round to captures/.trash (one atomic rename, out of the sight of the station and the watcher),
then empties it, run.json last. A crash leaves only a part-empty folder there that the next pass checks and finishes.
All steps go through directory descriptors; no link is followed. The watcher is stopped for a pass that deletes and
no pass deletes while a job trains.

The station writes one bench round for as long as the car is connected, so `rotate` seals it every ROTATE seconds
with the same FINISH the page uses: never during a clip, a shadow test, or before the station's evidence is complete.
"""
from collections import namedtuple
import contextlib
from itertools import islice
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import threading
import time

import tinyrover_learn as L
import tinyrover_ready as R
import tinyrover_service as T
import tinyrover_station as S

MB, DAY = 1_000_000, 86400
CAPS = {"bench": 500 * MB, "repeat": 500 * MB, "shadow": 1000 * MB, "accepted": 5000 * MB, "models": 1000 * MB}
AGES = {"repeat": 7 * DAY, "shadow": 30 * DAY}
WARN = 4000 * MB
LOW = 0.8                               # idle pictures over their cap go down to this part, not a round at a time
FIRST, EVERY, SOON = 300, 600, 60       # seconds after Home's first sync, between passes, when work is left
ROTATE = 600                            # an idle bench round becomes at most about ten minutes long
STEADY = 3600                           # ages count only after the clock has run evenly for this long
NEW_ROUNDS, MAX_FILES = 300, 20_000     # looked at, and removed, in one pass
TRASH = ".trash"
NAME = re.compile(r"(\d{16,20})-([0-9A-Fa-f]{16})-(\d{1,10})")
FILES = re.compile(r"[1-9]\d{0,9}\.jpg|run\.json|events\.jsonl|context\.json|labels\.json|DONE|DISCONNECTED")
Round = namedtuple("Round", "name kind size at closed")     # kind None: unknown, never deleted


class Busy(Exception):
    """args[0]: why this pass deletes nothing."""


# ---------------------------------------------------------------- directories by descriptor

class Folder:
    """One open directory of this user. Everything below it is reached from the descriptor, never through a link."""
    FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)

    def __init__(self, path, parent=None):
        self.fd = os.open(path, self.FLAGS, dir_fd=parent and parent.fd)
        info = os.fstat(self.fd)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() \
                or parent and info.st_dev != os.fstat(parent.fd).st_dev:
            self.close()
            raise OSError("not a folder of this store")

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def sub(self, name):
        return type(self)(name, self)

    def entries(self):
        """(name, is a plain file) one by one: a round of a whole day holds hundreds of thousands of files."""
        with os.scandir(self.fd) as found:
            for entry in found:
                yield entry.name, entry.is_file(follow_symlinks=False)

    def read(self, name, limit=1 << 20):
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fd)
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise OSError("not a plain file")
            data = f.read(limit + 1)
        if len(data) > limit:
            raise OSError("too large")
        return data

    def make(self, name):
        with contextlib.suppress(FileExistsError):
            os.mkdir(name, 0o700, dir_fd=self.fd)

    def move(self, name, target, folder):
        """Rename `name` into `target`, only while it still is `folder`; checked again afterwards."""
        self.same(name, folder)
        os.rename(name, name, src_dir_fd=self.fd, dst_dir_fd=target.fd)
        target.same(name, folder)

    def same(self, name, folder):
        there, here = os.stat(name, dir_fd=self.fd, follow_symlinks=False), os.fstat(folder.fd)
        if (there.st_dev, there.st_ino) != (here.st_dev, here.st_ino):
            raise OSError("another folder")

    def unlink(self, name):
        os.unlink(name, dir_fd=self.fd)

    def rmdir(self, name):
        os.rmdir(name, dir_fd=self.fd)


# ---------------------------------------------------------------- what must stay

def index(root):
    """({accepted}, {repeat: (split, group)}, {shadow: job}, {chosen: (split, group)}) round names of our own record;
    `chosen` are the clips of places the owner deleted on the page. Busy when it is unreadable."""
    try:
        book = L.load(root)
    except T.Stop:
        raise Busy("index_unreadable") from None
    accepted, repeat, shadow, chosen = set(), {}, {}, {}
    for clip in book["clips"] if book else ():
        route = L.slots(clip["pass"])[clip["slot"]] if clip["slot"] < len(L.slots(clip["pass"])) else None
        if clip["state"] == "undone" and route:
            repeat[clip["episode"]] = tuple(route)
        elif clip["state"] == "discard" and route and route[0] == "train":
            chosen[clip["episode"]] = tuple(route)
        else:
            accepted.add(clip["episode"])
    for extra in book["extra"] if book else ():
        if extra["kind"] == "repeat":
            repeat[extra["episode"]] = (extra["split"], extra["group"])
        else:
            shadow[extra["episode"]] = extra["job"]
    for name in accepted:       # a name in both lists stays
        repeat.pop(name, None)
        shadow.pop(name, None)
        chosen.pop(name, None)
    return accepted, repeat, shadow, chosen


def references(root):
    """({round names in any job manifest}, {approved job and the one to roll back to}, a job waits or runs)."""
    path = Path(root) / "state" / "training.sqlite"
    if not os.path.lexists(path):
        return set(), set(), False
    try:
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            names, waits = set(), False
            for manifest, receipt in db.execute("SELECT manifest, receipt IS NOT NULL FROM visual_jobs"):
                names.update(row["episode"] for row in json.loads(manifest)["records"])
                waits = waits or not receipt
            jobs = {row[0] for row in db.execute("SELECT job FROM visual_shadow_reviews ORDER BY seq DESC LIMIT 2")}
            return names, jobs, waits
    except (sqlite3.Error, ValueError, KeyError, TypeError):
        raise Busy("database_unreadable") from None


def must_stay(root, known, named, reviewed):
    """Accepted clips, rounds of any job, and the shadow recordings of the newest test and of approved versions."""
    request = T.read_json(root / "state" / "shadow.json")
    jobs = reviewed | ({request.get("job")} if isinstance(request, dict) else set())
    return known[0] | named - set(known[3]) | {name for name, job in known[2].items() if job in jobs}


def open_rounds(run=subprocess.run, proc=Path("/proc"), unit=None):
    """Names of the rounds the station has open: its own descriptors, so no clock is involved. None: cannot tell."""
    props = unit or (lambda: S.unit_props(S.STATION_UNIT, run))
    first = props()
    if first.get("ActiveState") in ("inactive", "failed"):
        return set()
    pid = S.pid_of(first)
    if first.get("ActiveState") != "active" or not pid:
        return None
    try:
        links = [os.readlink(entry.path) for entry in os.scandir(proc / str(pid) / "fd")]
    except OSError:
        return None
    if S.pid_of(props()) != pid:
        return None
    return {Path(x).parent.name for x in links if Path(x).name == "events.jsonl"}


# ---------------------------------------------------------------- what a round is

def describe(folder, name):
    """(split, group) from the round's own run.json when it fits the folder's name; OSError or ValueError otherwise."""
    match = NAME.fullmatch(name)
    run = json.loads(folder.read("run.json"))
    device = run["device"]
    if (not match or run["schema"] != 1 or type(run["created"]) is not int
            or abs(run["created"] - int(match[1])) > 5 * 10**9      # a renamed folder no longer fits
            or (str(device["epoch"]), str(device["session"])) != (match[2], match[3])):
        raise ValueError("not this round")
    return run["split"], run["group"]


def unlabelled(folder, names):
    return "labels.json" not in names or json.loads(folder.read("labels.json")) == {}


def kind_of(name, route, known):
    """The class of a round from its own run.json and the index; None is unknown and stays."""
    accepted, repeat, _shadow, chosen = known
    split, group = route
    if name in accepted:
        return "accepted"
    if name in chosen:
        return "chosen" if split == "train" and chosen[name] == (split, group) else None
    if split == "bench":
        return {"bench": "bench", L.SHADOW_GROUP: "shadow"}.get(group)
    return "repeat" if split in ("train", "eval") and repeat.get(name) == (split, group) else None


class Keeper:
    """The passes. One instance per Home process, driven by `tick` from tinyrover_station.sync."""

    def __init__(self, home, *, store=None, folder=Folder, run=subprocess.run, now=time.time, mono=time.monotonic,
                 pause=time.sleep, opened=None, emit=None, post=L.console_post, get=None):
        self.home, self.run, self.now, self.mono, self.pause = Path(home), run, now, mono, pause
        self.store = store or (lambda: T.store(self.home))
        self.folder, self.post, self.get = folder, post, get or S.console_get
        self.opened = opened or (lambda: open_rounds(run))
        self.emit = emit or (lambda text: print(text, flush=True))
        self.seen = {}          # name -> (route, size): a closed round never changes, labels are read again
        self.due, self.rotated = mono() + FIRST, mono()
        self.clock, self.even_since = None, mono()
        self.stuck = set()      # names that are not clearly ours after all: looked at once per Home start
        self.thread = None

    def tick(self):
        """The next step, in its own thread. Called every 30 s; most of the time it is one read of /state."""
        if self.thread is None or not self.thread.is_alive():
            self.thread = threading.Thread(target=self.step, daemon=True, name="tinyrover-keep")
            self.thread.start()

    def step(self):
        try:
            self.rotate()
            if self.mono() >= self.due:
                self.due = self.mono() + (SOON if self.round() else EVERY)
        except Exception as exc:  # noqa: BLE001 - keeping everything is always safe
            L.CLEANING.clear()      # never a watcher held off for good
            self.due = self.mono() + EVERY
            self.emit(f"DECKAI_TINYROVER_KEEP failed={T.token(type(exc).__name__)}")

    # ---- seal the idle round

    def rotate(self):
        """FINISH the idle bench round and go on with a new one. True when the station was asked. A route or shadow
        round that Home left open (a restart in the middle) is sealed at once."""
        if not L.STATION.acquire(timeout=1):
            return False        # a clip or another command of the page is running
        try:
            root = self.store()
            ui = S.read_ui_token(root) or ""
            state = json.loads(self.get("/state", ui)[1])
            frame, capture = state.get("frame") or {}, state.get("capture")
            if not capture or state.get("finishing") or state.get("camera") != "live" or frame.get("active") != "STOP" \
                    or capture == {"split": "bench", "group": "bench"} and self.mono() - self.rotated < ROTATE \
                    or S.is_active(S.unit_props(L.SHADOW_UNIT, self.run)):
                return False
            pid = S.pid_of(S.unit_props(S.STATION_UNIT, self.run))
            evidence = T.read_json(S.evidence_path(root)) or {}
            if not pid or evidence.get("pid") != pid or len(evidence.get("frames") or ()) < S.FRAMES:
                return False    # Stage B still collects its frames: leave the round alone
            status, _body = self.post("/input?a=FINISH&next_split=bench&next_group=bench", ui)
            if status == 200:
                self.rotated = self.mono()
                self.pause(2)   # the station seals after 1.1 s; a clip that waits for the lock finds it done
            return status == 200
        except (OSError, ValueError, T.Stop):
            return False
        finally:
            L.STATION.release()

    # ---- one pass

    def even(self):
        """True when the wall clock has agreed with the monotonic one for STEADY seconds: only then ages count."""
        now = (self.now(), self.mono())
        if self.clock is None or abs((now[0] - self.clock[0]) - (now[1] - self.clock[1])) > 60:
            self.even_since = now[1]
        self.clock = now
        return now[1] - self.even_since >= STEADY

    def look(self, root, captures, known):
        """([Round], rounds not looked at yet). At most NEW_ROUNDS new ones are read, the newest first."""
        found, left, fresh = [], 0, 0
        names = sorted((n for n, plain in captures.entries() if not plain and n != TRASH), reverse=True,
                       key=lambda n: (int(NAME.fullmatch(n)[1]) if NAME.fullmatch(n) else 0, n))
        for name in names:
            have = self.seen.get(name)
            try:
                if have is None:
                    if fresh == NEW_ROUNDS:
                        left += 1
                        continue
                    with captures.sub(name) as folder:
                        route = describe(folder, name)
                        fresh += 1
                        size = R.run_size(root / "captures" / name)[0]
                        try:
                            marked = any(self.exists(folder, m) for m in ("DONE", "DISCONNECTED"))
                        except OSError:
                            marked = False
                    have = (route, size)
                    closed = marked
                    if closed:
                        self.seen[name] = have
                    self.pause(0.002)
                else:
                    closed = True
                found.append(Round(name, kind_of(name, have[0], known), have[1], int(NAME.fullmatch(name)[1]) / 1e9, closed))
            except (OSError, ValueError, KeyError, TypeError):
                found.append(Round(name, None, 0, 0, False))
        for name in set(self.seen) - set(names):
            del self.seen[name]
        return found, left

    @staticmethod
    def exists(folder, name):
        try:
            folder.read(name, 0)
            return True
        except FileNotFoundError:
            return False

    def plan(self, found, protected, even):
        """The names to delete: per class the oldest over the cap, and those over the age."""
        out = []
        newest = max((r.at for r in found), default=0)
        for kind in ("bench", "repeat", "shadow"):
            total = 0
            for i, r in enumerate(x for x in found if x.kind == kind):       # newest first
                total += r.size
                old = even and kind in AGES and self.now() >= newest and self.now() - r.at > AGES[kind]
                over = total > (LOW if kind == "bench" else 1) * CAPS[kind]
                if (over or old) and r.closed and r.name not in protected and (i > 0 or kind != "bench"):
                    out.append(r)
        if sum(r.size for r in found if r.kind == "bench") <= CAPS["bench"]:
            out = [r for r in out if r.kind != "bench"]     # trimmed to LOW only when it went over the cap
        out += [r for r in found if r.kind == "chosen" and r.closed and r.name not in protected]
        return [r.name for r in out]

    def remove(self, captures, name, known, budget):
        """Move one verified round to the trash and empty it; the number of files removed."""
        with captures.sub(name) as folder:
            self.verify(folder, name, known)
            captures.make(TRASH)
            with captures.sub(TRASH) as trash:
                captures.move(name, trash, folder)
                self.seen.pop(name, None)
                return self.empty(trash, folder, name, budget)

    def verify(self, folder, name, known):
        """The last look, on the open descriptor: still a deletable class, only the station's files, no label."""
        names = set()
        for name_, plain in folder.entries():
            if not plain or not FILES.fullmatch(name_):
                raise ValueError("foreign file")
            if not name_.endswith(".jpg"):
                names.add(name_)
        kind = kind_of(name, describe(folder, name), known)
        if kind != "chosen" and (kind not in ("bench", "repeat", "shadow") or not unlabelled(folder, names)):
            raise ValueError("not deletable")

    def empty(self, trash, folder, name, budget):
        """Pictures first, run.json last: a part-empty folder still says what it is."""
        order = {"events.jsonl": 1, "context.json": 1, "labels.json": 2, "DONE": 3, "DISCONNECTED": 3, "run.json": 4}
        gone = 0
        for picture in (True, False):
            batch = list(islice((n for n, _plain in folder.entries() if n.endswith(".jpg") == picture), budget - gone))
            for entry in sorted(batch, key=lambda n: order.get(n, 0)):
                folder.unlink(entry)
                gone += 1
                if gone % 50 == 0:
                    self.pause(0.01)
            if gone >= budget:
                return gone
        trash.rmdir(name)
        return gone

    def leftovers(self, captures, known, protected, budget):
        """Finish what an earlier pass or a crash left in the trash; what is not clearly ours stays there."""
        gone = stuck = 0
        try:
            trash = captures.sub(TRASH)
        except FileNotFoundError:
            return 0, 0
        with trash:
            for name in sorted({n for n, _plain in trash.entries()} - self.stuck):
                if gone >= budget:
                    break
                try:
                    with trash.sub(name) as folder:
                        if next(folder.entries(), None):
                            if name in protected:
                                raise ValueError("protected")
                            self.verify(folder, name, known)
                        gone += self.empty(trash, folder, name, budget - gone)
                except (OSError, ValueError, KeyError, TypeError):
                    stuck += 1
                    self.stuck.add(name)
        return gone, stuck

    def waiting(self, captures):
        """True when the trash holds something to finish."""
        try:
            with captures.sub(TRASH) as trash:
                return any(n not in self.stuck for n, _plain in trash.entries())
        except FileNotFoundError:
            return False

    def quiet_watcher(self, root):
        """No watcher may be looking at the folders. One that trains is left alone: Busy."""
        if references(root)[2] and S.is_active(S.unit_props(S.WATCH_UNIT, self.run)):
            raise Busy("training")
        for _ in range(2):
            props = S.unit_props(S.WATCH_UNIT, self.run)
            if props.get("ActiveState") in ("inactive", "failed"):
                return
            S.stop_watcher(self.run, "keep", timeout=40)
        raise Busy("watcher_active")

    def round(self):
        """One pass. True when work is left. Reports in one log line and in state/keep.json for the page."""
        even, why, gone, stuck, cleaned = self.even(), None, 0, 0, False
        try:
            root = self.store()
        except T.Stop:
            L.CLEANING.clear()
            self.emit("DECKAI_TINYROVER_KEEP pass=skipped:no_store")
            return False
        with self.folder(str(root)) as top, top.sub("captures") as captures:
            try:
                known = index(root)
                named, reviewed, _waits = references(root)
            except Busy as exc:
                known, named, reviewed, why = (set(), {}, {}, {}), set(), set(), exc.args[0]
            protected = must_stay(root, known, named, reviewed)
            found, left = self.look(root, captures, known)
            opened = self.opened()      # after run.json was read: the station opens a round before it writes that file
            for i, r in enumerate(found):
                if r.kind and not r.closed and opened is not None and r.name not in opened:
                    found[i] = r._replace(closed=True)      # an ended station (reboot, Talk) leaves no mark
                    with contextlib.suppress(OSError, ValueError, KeyError, TypeError), captures.sub(r.name) as folder:
                        self.seen[r.name] = (describe(folder, r.name), r.size)
            found.sort(key=lambda r: -r.at)
            doomed = [] if why else self.plan(found, protected | (opened or set()) | self.stuck, even)
            deleted = {}
            if not why and (doomed or self.waiting(captures)):
                L.CLEANING.set()        # the sync does not start the watcher meanwhile (tinyrover_learn.hold)
                cleaned = True
                try:
                    self.quiet_watcher(root)
                    gone, _new = self.leftovers(captures, known, protected, MAX_FILES)
                    sizes = {r.name: r for r in found}
                    for name in doomed:
                        if gone >= MAX_FILES:
                            break
                        # the owner may have recorded meanwhile: read what must stay again for every round
                        known, (named, reviewed, _waits) = index(root), references(root)
                        if name in must_stay(root, known, named, reviewed):
                            continue
                        if S.is_active(S.unit_props(S.WATCH_UNIT, self.run)):
                            raise Busy("watcher_active")
                        try:
                            gone += self.remove(captures, name, known, MAX_FILES - gone)
                            kind = sizes[name].kind
                            deleted[kind] = deleted.get(kind, 0) + 1
                            found.remove(sizes[name])
                        except OSError:
                            stuck += 1              # a full disk, for example: tried again
                        except (ValueError, KeyError, TypeError):
                            self.stuck.add(name)
                except Busy as exc:
                    why = exc.args[0]
                except BaseException:
                    L.CLEANING.clear()
                    raise
            if known[3]:
                with L.STATION:
                    L.forget(root)
        more, stuck = left > 0 or gone >= MAX_FILES, stuck + len(self.stuck)
        if not (cleaned and more and not why):
            # A pass that stopped at MAX_FILES goes on in SOON seconds: the watcher stays stopped until the last
            # one, or the sync starts it in between and the next pass stops it again (12/23: active, then failed).
            L.CLEANING.clear()
        self.report(root, found, deleted, stuck, why, left, more)
        return more

    def report(self, root, found, deleted, stuck, why, left, more):
        use = {kind: [0, 0] for kind in ("bench", "repeat", "shadow", "accepted", "chosen", "unknown")}
        for r in found:
            row = use[r.kind or "unknown"]
            row[0], row[1] = row[0] + 1, row[1] + round(r.size)
        use["models"] = models(root)
        clips = use["accepted"]
        each = clips[1] / clips[0] if clips[0] >= len(L.ACTIONS) else 0
        room = min(CAPS["accepted"] - clips[1], shutil.disk_usage(root).free - 11_000 * MB)
        passes = max(0, int(room / (each * 2 * len(L.ACTIONS)))) if each else None      # a later pass: two routes
        with contextlib.suppress(OSError):      # a full disk must not stop the pass
            T.private_write(root / "state" / "keep.json", {"at": int(self.now()), "use": use, "passes": passes,
                                                           "why": why, "more": more})
        said = " ".join(f"{k}={n}/{size / 1e6:.0f}MB" for k, (n, size) in use.items() if n or k != "chosen")
        gone = ",".join(f"{k}:{n}" for k, n in sorted(deleted.items())) or "none"
        self.emit(S.cut(f"DECKAI_TINYROVER_KEEP pass={'skipped:' + why if why else 'ok'} {said} deleted={gone} "
                        f"stuck={stuck} left={left}"))


def models(root):
    """[candidates, bytes] of the queue's database, the staged candidates and models/. Measured only."""
    count = size = 0
    for path in (root / "state" / "training.sqlite", *(root / "state" / "shadow-ready").glob("*/*"), *(root / "models").glob("**/*")):
        with contextlib.suppress(OSError):
            info = path.lstat()
            if stat.S_ISREG(info.st_mode):
                size += info.st_size
                count += path.name == "donkey.keras"
    return [count, size]


_KEEPER = None


def soon():
    """The owner deleted a place: the next tick starts a pass."""
    if _KEEPER is not None:
        _KEEPER.due = 0.0


def tick(home):
    global _KEEPER
    if _KEEPER is None:
        _KEEPER = Keeper(home)
    _KEEPER.tick()
