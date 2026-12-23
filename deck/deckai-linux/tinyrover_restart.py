"""Restart the TinyRover station once, with proof before and after: one signed nonce, one Deck boot, one try for ever.

The signed member tinyrover-restart.json {"nonce": 8-32 hex, "boot": the 12 hex the STATION line shows} orders it.
tinyrover_overlay runs it in its own thread 60 s after `--serve`; a healthcheck or a restore package never does.

1. Wait until the installer has accepted this Home (managed.json), so nothing happens during its live check.
2. Claim the nonce: state/stage-b/restart-<nonce>.json, made with O_EXCL and synced. A file that is already there,
   whatever it says, ends it: no restart, reboot, reinstall or crash can run the same nonce again.
3. Read the old state, save it, print it, leave it readable. Anything missing, stale or inconsistent, or any station
   gate, is REFUSED:<reason>: nothing is stopped, and the refusal is final too.
4. Read it all again, then stop the station, once. The normal sync starts it through its gates; only the watcher's
   "the station is down" rule is off for that moment.
5. The new process, a new CoreS3 session and three frames of it, then PASS or FAIL:<reason>, within a bounded time.
   Every line is then printed once more, slowly (again=1).

It asks the station's loopback console only GET /state and GET /image. The key and the console token are never saved
or printed.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import time
import zipfile

import tinyrover_service as T
import tinyrover_station as S

MEMBER = "tinyrover-restart.json"
PREFIX = "DECKAI_ROVER_RESTART "
MAX_LINE = 224                    # below 250 with again=1 and logged=; the two OLD lines fit in 384 bytes together
AGAIN_GAP = 20
SETTLE, LIVE, HOLD, DOWN, UP, PROOF = 120, 60, 26, 15, 90, 180     # seconds
# frame_check needs /state, /image and /state within one camera frame (100 ms). Asked right after a new frame that
# fits about three times as often as at a random moment, so both loops watch closely for the next one.
WATCH = 0.02
RELEASES = ".deckai-managed/managed.json"


class Refuse(Exception):
    """Before the stop: nothing was stopped."""


class Fail(Exception):
    """After the stop."""


def check_order(data):
    if not isinstance(data, dict) or set(data) != {"nonce", "boot"} \
            or not all(isinstance(value, str) for value in data.values()) \
            or not S.NONCE.fullmatch(data["nonce"]) or not re.fullmatch(r"[0-9a-f]{12}", data["boot"]):
        raise ValueError("invalid station restart order")
    return data


def order(launcher):
    """The order this signed package carries, or None."""
    with zipfile.ZipFile(launcher) as app:
        if MEMBER not in app.namelist():
            return None
        if app.getinfo(MEMBER).file_size > 256:
            raise ValueError("invalid station restart order")
        return check_order(json.loads(app.read(MEMBER)))


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def cmdline(pid):
    return Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace").split("\0")[:-1]


def clock(at):
    return time.strftime("%H:%M:%SZ", time.gmtime(at))


def frame_text(frame):
    """One proven frame; metadata=equal only when both full SHA-256 values are there and the same."""
    image, station = frame["image_sha256"], frame["station_sha256"]
    if not re.fullmatch(r"[0-9a-f]{64}", str(image)) or image != station or frame["active"] != "STOP":
        raise ValueError("not a proven frame")
    return f"seq={frame['seq']} sha256={image} metadata=equal active=STOP at={clock(frame['at'])}"


class Restart:
    def __init__(self, home, launcher, release, log, *, run=subprocess.run, get=None, now=time.time,
                 mono=time.monotonic, sleep=time.sleep, args_of=cmdline, address=None):
        self.home, self.launcher, self.release, self.log = Path(home), launcher, release, log
        self.exec, self.get, self.now, self.mono, self.sleep = run, get or S.console_get, now, mono, sleep
        self.args_of, self.address = args_of, address or S.wifi_address
        self.root = self.path = None
        self.receipt, self.said = {}, []

    def say(self, text):
        self.said.append((PREFIX + text)[:MAX_LINE])
        self.log(self.said[-1])

    def say_again(self):
        for text in self.said:
            self.log(text + " again=1", gap=AGAIN_GAP)

    # ------------------------------------------------------------ the one receipt

    def claim(self, nonce, boot):
        """True when this process is the first ever to hold the nonce."""
        self.receipt = {"schema": 1, "nonce": nonce, "expected_boot": boot, "state": "claimed",
                        "home_pid": os.getpid(), "release": self.release, "claimed_at": self.now()}
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except FileExistsError:
            return False
        except OSError:
            raise Refuse("claim_failed") from None
        try:
            with os.fdopen(fd, "w") as out:
                json.dump(self.receipt, out, sort_keys=True)
                out.flush()
                os.fsync(out.fileno())
            sync_dir(self.path.parent)
        except OSError:
            raise Refuse("claim_failed") from None
        return True

    def save(self, **fields):
        self.receipt.update(fields)
        T.private_write(self.path, self.receipt)
        sync_dir(self.path.parent)

    # ------------------------------------------------------------ what is true now

    def settled(self):
        """The installer has kept this release: its live check is over and no rollback is pending."""
        state = T.read_json(self.home / RELEASES)
        return isinstance(state, dict) and state.get("current") == self.release and state.get("pending") is None

    def gate(self):
        """The reason the station may not run now, by the station's own gates; else None."""
        try:
            _step, key = T.next_step(self.home, T.launcher_reader(self.launcher), self.root)
            return S.station_gate(self.root, key) or S.runtime_gate(self.home, self.root)
        except T.Stop as exc:
            return exc.args[0]
        except (OSError, ValueError, KeyError) as exc:
            return "gate_" + type(exc).__name__.lower()

    def unit(self, name):
        for _ in range(3):              # one unanswered question decides nothing
            props = S.unit_props(name, self.exec)
            if props.get("ActiveState"):
                break
            self.sleep(1)
        us = props.get("ExecMainStartTimestampMonotonic") or "0"
        active = props.get("ActiveState") == "active"
        return {"pid": S.pid_of(props) if active else 0, "start_us": int(us) if active and us.isdigit() else 0,
                "started": S.started_epoch(props, self.now, self.mono), "state": props.get("ActiveState") or "unknown"}

    def frame(self):
        ui = S.read_ui_token(self.root)
        if ui is None:
            return None, {}
        frame = S.state_frame(self.get("/state", ui)[1])
        return ui, frame if type(frame.get("session")) is int and frame["session"] > 0 and frame.get("epoch") else {}

    def check(self, ui, before, link, last):
        """(reason, the frame's facts) by the station's own frame_check: fresh, STOP, same session, equal hashes."""
        reason, full = S.frame_check(self.get, ui, before, link, last, 0)
        return reason, {"session": before["session"], "epoch": before["epoch"], "seq": before.get("seq"),
                        "active": before.get("active"), "image_sha256": full.get("sha256"),
                        "station_sha256": before.get("sha256"), "image_seq": full.get("image_seq"),
                        "bytes": full.get("bytes"), "at": self.now()}

    def observe(self, boot):
        """The whole old state, or Refuse."""
        seen = S.boot_id()
        if seen != boot:
            raise Refuse("wrong_boot")
        reason = self.gate()
        if reason:
            raise Refuse("gate_" + reason)
        station, watcher = self.unit(S.STATION_UNIT), self.unit(S.WATCH_UNIT)
        pid = station["pid"]
        if not pid or not station["start_us"] or not station["started"]:
            raise Refuse("station_not_active")
        try:
            wanted = S.station_command(self.root, T.read_json(self.root / "state" / "env.json"),
                                       S.bind_address(self.address()))
        except T.Stop as exc:
            raise Refuse(exc.args[0]) from None
        memo = T.read_json(self.root / "state" / "station.json") or {}
        if memo.get("argv") != wanted or memo.get("boot") != boot:
            raise Refuse("station_record_differs")
        try:
            args = self.args_of(pid)
        except OSError:
            raise Refuse("station_argv_unreadable") from None
        if "--no-remote-drive" not in args or "--allow-drive" in args or args != wanted[wanted.index("--") + 1:]:
            raise Refuse("station_argv_differs")
        kept = [T.read_json(p) or {} for p in (S.evidence_path(self.root), S.receipts_path(self.root, boot, pid))]
        if not any(k.get("pid") == pid and k.get("boot") == boot for k in kept):
            raise Refuse("station_pid_not_in_evidence")
        until, why, judged, rejected = self.mono() + LIVE, "no_session", None, {}
        while True:
            try:
                ui, before = self.frame()
                key = [before.get("session"), before.get("epoch"), before.get("seq")]
                if before and key != judged:
                    judged = key
                    why, frame = self.check(ui, before, [str(before["session"]), str(before["epoch"])], 0)
                    if why is None:
                        break
                    rejected[why] = rejected.get(why, 0) + 1
            except (OSError, ValueError, AttributeError, TypeError):
                why = "console_unreadable"
            if self.mono() >= until:
                self.receipt["old_rejected"] = rejected
                raise Refuse("no_live_frame_" + why)
            self.sleep(WATCH)
        return {"boot": seen, "home_pid": os.getpid(), "station": station, "watcher": watcher, "argv": args,
                "frame": frame}

    # ------------------------------------------------------------ the procedure

    def run(self):
        """Everything; never raises. Returns the last word, or None without an order."""
        try:
            wish = order(self.launcher)
        except (OSError, ValueError, KeyError, zipfile.BadZipFile):
            self.say("REFUSED:invalid_order")
            return "REFUSED"
        if wish is None:
            return None
        nonce, boot = wish["nonce"], wish["boot"]
        stopped = False
        try:
            try:
                self.root = T.store(self.home)
            except (T.Stop, OSError):
                raise Refuse("store_unavailable") from None      # nowhere to claim: not recorded
            self.path = self.root / "state" / "stage-b" / f"restart-{nonce}.json"
            until = self.mono() + SETTLE
            while not os.path.lexists(self.path) and not self.settled() and self.mono() < until:
                self.sleep(2)
            if os.path.lexists(self.path) or not self.claim(nonce, boot):
                kept = T.read_json(self.path)
                self.say(f"ALREADY_USED nonce={nonce} state={T.token((kept or {}).get('state', 'unreadable'), 60)}")
                return "ALREADY_USED"
            self.say(f"CLAIMED nonce={nonce} boot={boot}")
            if not self.settled():
                raise Refuse("install_not_settled")
            old = self.observe(boot)
            self.save(state="observed", old=old)
            self.show_old(old)
            if not self.log.drain(HOLD + 120):
                raise Refuse("not_printed")
            self.sleep(HOLD)
            again = self.observe(boot)
            for name in ("station", "watcher"):
                if [again[name][k] for k in ("pid", "start_us")] != [old[name][k] for k in ("pid", "start_us")]:
                    raise Refuse(name + "_changed")
            if [again["frame"][k] for k in ("session", "epoch")] != [old["frame"][k] for k in ("session", "epoch")] \
                    or again["frame"]["seq"] < old["frame"]["seq"]:
                raise Refuse("session_changed")
            if not self.settled():
                raise Refuse("install_not_settled")
            reason = self.gate()        # once more: the frame may have taken up to LIVE seconds
            if reason:
                raise Refuse("gate_" + reason)
            self.save(state="stopping", old_before_stop=again["frame"], stop_at=self.now())
            stopped = True
            new = self.restart(old)
            self.prove(boot, old, new)
            self.save(state="PASS", new=new, ended_at=self.now())
            self.say(f"VERDICT PASS nonce={nonce} stopped=once recorded=yes")
            self.say_again()
            return "PASS"
        except Exception as exc:  # noqa: BLE001 - Home and the normal sync go on whatever happens here
            reason = str(exc.args[0]) if isinstance(exc, (Refuse, Fail)) else "error_" + type(exc).__name__.lower()
            word = "FAIL" if stopped else "REFUSED"
            verdict = f"{word}:{T.token(reason, 60)}"
            kept = "yes"
            try:
                if self.path is None or not self.receipt or not self.path.exists():
                    raise OSError("no claim")
                self.save(state=verdict, ended_at=self.now())
            except (OSError, ValueError):
                kept = "no"
            self.say(f"VERDICT {verdict} nonce={nonce} stopped={'once' if stopped else 'no'} recorded={kept}")
            self.say_again()
            return word

    def show_old(self, old):
        station, frame = old["station"], old["frame"]
        self.say(f"OLD boot={old['boot']} home={old['home_pid']} station={station['pid']} started={station['started']}"
                 f" no_remote_drive=yes watcher={old['watcher']['pid']} evidence=same_pid")
        self.say(f"OLD session={frame['session']} epoch={T.token(frame['epoch'], 16)} {frame_text(frame)}")

    def restart(self, old):
        """The one stop, and the normal sync until the station runs again."""
        at = self.now()
        try:
            self.exec(["/usr/bin/systemctl", "--user", "stop", S.STATION_UNIT], timeout=25, stdin=subprocess.DEVNULL,
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            pass                         # judged by what systemd says next; never a second stop
        until = self.mono() + DOWN
        while self.unit(S.STATION_UNIT)["state"] not in ("inactive", "failed"):
            if self.mono() >= until:
                raise Fail("station_did_not_stop")
            self.sleep(0.2)
        down = self.now()
        memo = T.read_json(self.root / "state" / "station.json") or {}
        T.private_write(self.root / "state" / "station.json", dict(memo, started_at=0))   # no retry_later wait
        until = self.mono() + UP
        while True:
            said = S.sync(self.home, self.launcher, self.release, run=self.exec, now=self.now, mono=self.mono,
                          address=self.address, emit=lambda _text: None, start_thread=False, block={}, keep_watcher=True)
            station = self.unit(S.STATION_UNIT)
            if station["pid"]:
                break
            if said.startswith("station:waiting"):
                raise Fail("gate_" + said.rsplit(":", 1)[1])
            if self.mono() >= until:
                raise Fail("station_did_not_start_" + said.rsplit(":", 1)[1])
            self.sleep(2)
        new = {"boot": S.boot_id(), "home_pid": os.getpid(), "station": station, "watcher": self.unit(S.WATCH_UNIT),
               "argv": self.args_of(station["pid"]), "stop_at": at, "stopped_at": down, "up_at": self.now(),
               "sessions": [], "frames": [], "rejected": {}}
        self.receipt["new"] = new
        self.say(f"STOP station={old['station']['pid']} asked={clock(at)} stopped={clock(down)}"
                 f" up={clock(new['up_at'])}")
        self.say(f"NEW boot={new['boot']} home={new['home_pid']} station={station['pid']} started={station['started']}"
                 f" no_remote_drive={'yes' if '--no-remote-drive' in new['argv'] else 'no'} watcher={new['watcher']['pid']}")
        if new["argv"] != old["argv"]:
            raise Fail("station_argv_differs")
        if station["pid"] == old["station"]["pid"]:
            raise Fail("same_station_pid")
        if station["start_us"] <= old["station"]["start_us"]:
            raise Fail("station_start_not_newer")
        return new

    def same(self, boot, old, new):
        """Still this boot and Home, the new station, the old watcher."""
        if S.boot_id() != boot or os.getpid() != old["home_pid"]:
            raise Fail("home_or_boot_changed")
        station = self.unit(S.STATION_UNIT)
        if [station["pid"], station["start_us"]] != [new["station"]["pid"], new["station"]["start_us"]]:
            raise Fail("station_changed")
        if old["watcher"]["pid"]:
            watcher = self.unit(S.WATCH_UNIT)
            if [watcher["pid"], watcher["start_us"]] != [old["watcher"]["pid"], old["watcher"]["start_us"]]:
                raise Fail("watcher_changed")

    def prove(self, boot, old, new):
        """A new session and three frames of that one session. A new session starts the count again."""
        until, look, link, judged = self.mono() + PROOF, 0, None, None
        while len(new["frames"]) < S.FRAMES:
            if self.mono() >= until:
                worst = max(new["rejected"], key=new["rejected"].get, default="none")
                raise Fail(f"timeout_frames_{len(new['frames'])}_{worst}" if link else "timeout_no_session")
            if self.mono() >= look:
                look = self.mono() + 5
                self.same(boot, old, new)
                reason = self.gate()
                if reason:
                    raise Fail("gate_" + reason)
            try:
                ui, before = self.frame()
                key = [before.get("session"), before.get("epoch"), before.get("seq")]
                if before and before.get("type") == "frame" and key != judged:
                    judged = key
                    if before["session"] == old["frame"]["session"]:
                        raise Fail("old_session_again")
                    if [str(before["session"]), str(before["epoch"])] != link:
                        link = [str(before["session"]), str(before["epoch"])]
                        new["sessions"].append(link)
                        new["frames"] = []
                    last = new["frames"][-1]["seq"] if new["frames"] else 0
                    reason, frame = self.check(ui, before, link, last)
                    if reason:
                        new["rejected"][reason] = new["rejected"].get(reason, 0) + 1
                    else:
                        new["frames"].append(frame)
            except (OSError, ValueError, AttributeError, TypeError):
                pass                     # the console is still starting, or was between two answers
            self.sleep(WATCH)
        self.same(boot, old, new)
        for n, frame in enumerate(new["frames"], 1):
            self.say(f"NEW frame={n} session={frame['session']} {frame_text(frame)}")
