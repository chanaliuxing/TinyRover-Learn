"""Small signed release over an installed Home: TinyRover Stage B and Muse, or the plain Home again.

The microSD has no room for another 62 MiB Home (a deploy writes it twice). This app.pyz carries only the
changed modules and pins the Home already on the card (`base-home.json`: release and SHA-256, checked by
home_recovery.pinned_home on every start). That Home then runs from its own unchanged archive.

overlay.json {"mode": "stage-b"}:
    --serve         load OVERLAY from this archive in place of the Home's copies, start the Stage B loop, run Home
    --healthcheck   load OVERLAY, then the pinned Home's own healthcheck
    --tinyrover watch|shadow <release> <store>   the Stage B watcher and shadow units
    --tinyrover provision|acceptance <release> <store>   Stage A's units: tinyrover_service.sync names this archive
                    (own_launcher), whose pins and manual patch the base Home has not (review B1)
    --muse link|setup <release>   the Muse units (muse_link, muse_setup); nothing of them runs until the owner connects
A stage-b overlay may also carry the signed voice worker with the Muse router (worker/): install_worker, and
settings for Talk (talk.json): talk_settings.
overlay.json {"mode": "restore"}: stop the two Stage B units, then run the pinned Home with nothing replaced.
"""
import collections
import contextlib
import importlib
import itertools
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile

from home_recovery import pinned_home

OVERLAY = ("home_theme", "tinyrover_service", "tinyrover_station", "rover_ble", "models_panel",
           "tinyrover_restart",   # new here; the Home has none
           "consumer_voice", "jupiter_conversation_audio", "battery_voice_guard",   # the Talk tap microphone
           "live_voice",   # consumer_voice needs its mouth()
           "model_storage",   # models_panel's SSD / SD card choice (source_choices, set_source, copies)
           "standby_motion", "talk_panel")   # the 16-picture mouth (home_mouth16): bank constants, talk.mouth
MUSE = ("muse_link", "muse_setup", "muse_qr", "muse_panel", "muse_ble")     # new modules, not in the pinned Home
# The last one is battery_worker_cache.WORKER_LIMIT, written out: the pinned Home's copy of that module has no such name.
WORKER, WORKER_LIMITS = "worker/", (4096, 16384, 8 << 20)
UNITS = ("deckai-tinyrover-watch.service", "deckai-tinyrover-station.service")
FIRST_SYNC, SYNC = 60, 30   # Wi-Fi and load settle first, as in Home's own TinyRover loop
PROBE_MIC_WAIT = 1800       # s probe_mic_check waits for a pending or running probe (its CHECK_LIMIT and more)
# The only log of a Deck that can be read from afar is the last 384 bytes. Home prints its long TinyRover probe
# line 60 s after its start; the evidence comes after that, one line at a time.
FIRST_LINE, LINE_SPACING = 90, 12


def mode_of(launcher):
    with zipfile.ZipFile(launcher) as app:
        config = json.loads(app.read("overlay.json"))
    if config not in ({"mode": "stage-b"}, {"mode": "restore"}):
        raise ValueError("invalid overlay mode")
    return config["mode"]


def load_overlay(launcher):
    """Import the replaced modules now, so the Home finds them loaded; everything else comes from its archive."""
    with zipfile.ZipFile(launcher) as app:
        present = set(app.namelist())
    for name in OVERLAY + tuple(name for name in MUSE if name + ".py" in present):
        if Path(importlib.import_module(name).__file__).parent != launcher:
            raise ValueError("overlay module came from another archive")


class PacedLog:
    """Called with a line from any thread; `run` prints them in order, spaced so that each can be read.
    logged= is the Deck's UTC time when the line was handed over, not when it was printed. An urgent line (a Talk
    answer's note) goes before the waiting ones: behind the station's lines it waited minutes, past its session.
    Review 2026-12-22: an urgent line (STEP1, MIC_OPEN, CHILD_END, the hum, the mouth) is printed at once, unpaced."""

    def __init__(self, clock=time.monotonic, sleep=time.sleep, out=None):
        self.lines, self.clock, self.sleep = queue.PriorityQueue(), clock, sleep
        self.out = out or (lambda text: print(text, flush=True))
        self.after = clock() + FIRST_LINE
        self.order = itertools.count()      # first come, first printed, within each rank
        self.printing = threading.Lock()

    def put(self, item, rank=1):
        self.lines.put((rank, next(self.order), item))

    def drain(self, seconds):
        """Wait until every line given so far is printed; False when it takes longer."""
        done = threading.Event()
        self.put(done)
        return done.wait(seconds)

    def __call__(self, text, gap=LINE_SPACING, rank=1):
        self.put(text and (f"{text} logged={time.strftime('%H:%M:%SZ', time.gmtime())}", gap), rank)

    def urgent(self, text):
        with self.printing:
            self.out(f"{text} logged={time.strftime('%H:%M:%SZ', time.gmtime())}")

    def run(self):
        while (item := self.lines.get()[2]) is not None:
            if isinstance(item, threading.Event):
                item.set()
                continue
            text, gap = item
            self.sleep(max(0, self.after - self.clock()))
            with self.printing:
                self.out(text)
            self.after = self.clock() + gap


def station_loop(home, launcher, release, log=print, sleep=time.sleep, rounds=None):
    import tinyrover_station
    import tinyrover_restart
    sleep(FIRST_SYNC)
    if tinyrover_restart.Restart(home, launcher, release, log).run():   # only a package that orders it; never raises
        tinyrover_station._SHOWN.clear()    # its syncs were silent: say the lines now
    told = kept = False
    while rounds is None or rounds > 0:
        try:
            tinyrover_station.sync(home, launcher, release, emit=log, block={})   # no other restart op here
            if not kept:
                kept = True
                with contextlib.suppress(tinyrover_station.T.Stop):     # no SSD: nothing kept to show
                    for text in tinyrover_station.receipt_lines(tinyrover_station.T.store(home)):
                        log(text)
            if not told and tinyrover_station.pairing_ready():
                import rover_ble
                told = True
                log(rover_ble.ready_line())
        except Exception as exc:  # noqa: BLE001 - Home keeps running whatever the TinyRover step does
            log(f"DECKAI_TINYROVER_STATION failed={type(exc).__name__}"[:200])
        rounds = None if rounds is None else rounds - 1
        sleep(SYNC)


NOTE_POLL = .3      # the note is gone as soon as Talk closes, often right after the last answer
# conversation.talk_note: up to 24 fields
TALK_NOTE = re.compile(r"DECKAI_TALK_STEP1( [a-z0-9_]{1,15}=[0-9/]{1,9}){1,24}")
TALK_CUE = re.compile(r"DECKAI_TALK_CUE(S ready=[0-9]{1,3}/[0-9]{1,3}| hum=(cached|kept|rejected|no-store|failed|skipped)( id=[0-9]{1,3} len=[0-9]{1,4})? ms=[0-9]{1,6})")  # cue_report, cues_report
TALK_REF = re.compile(r"DECKAI_TALK_REF seconds=[0-9]{1,2}\.[0-9]{2} source=(derived|default)( cut=(pause|token))?")    # resident_tts.report_reference
TALK_EN = re.compile(r"DECKAI_TALK_EN route=(espeak|kokoro) why=[a-z0-9-]{1,24} lib=(bundled|system|none)")   # resident_tts.EN_LINE
CHILD_END = re.compile(r"DECKAI_VOICE_CHILD_END code=(None|-?[0-9]{1,3}) err=[A-Za-z_][A-Za-z0-9_.]{0,59}")
CHILD_END_NOTE = "voice-child-end"      # voice_runtime.CHILD_END_NOTE: the worker's own journal is not read
MIC_OPEN = re.compile(r"DECKAI_TALK_MIC_OPEN ms=[0-9]{1,7} mode=(kept|thread|timeout)")
MUSE_NEAR = re.compile('DECKAI_MUSE_NEAR slot=[a-z0-9]{1,6}')     # = avatar/muse_route.NEAR_LINE
_MS = r"(-?[0-9]{1,4}|none)"
MOUTH = re.compile(rf"DECKAI_TALK_MOUTH lead_ms={_MS} paint_lag_ms_p50={_MS} p90={_MS} audio_latency_ms={_MS}"
                   rf" device_delay_ms={_MS} tail_ms=[0-9]{{1,3}} samples=[0-9]{{1,5}}(?: drift_p50={_MS} drift_p90={_MS})?")
# live_voice.MouthSync.line: at the session's park (warm) and at its close, each with new samples only
# live_voice.MouthSync.split_line: where the drift comes from (session start, clip start, device delay steps)
MOUTH_SPLIT = re.compile(rf"DECKAI_TALK_MOUTH_SPLIT s={_MS} r={_MS} c={_MS} k={_MS} dn=[0-9]{{1,4}} dmax=[0-9]{{1,4}}"
                         r" h=[0-9]{1,5}(?:,[0-9]{1,5}){11}(?: lo0=[0-9]{1,5} lo1=[0-9]{1,5} st=[0-9]{1,5})?")
HANDED_NOTES = ((CHILD_END_NOTE, CHILD_END), ("voice-mic-open", MIC_OPEN),   # the player's: avatar/main.cpp
                ("voice-mouth", MOUTH),   # Home's own: consumer_voice.MOUTH_NOTE
                ("voice-mouth-split", MOUTH_SPLIT))   # consumer_voice.MOUTH_SPLIT_NOTE


def to_probe(text):
    """A running Talk probe (talk_probe, only in a package that orders one) reads the same numbers-only lines."""
    probe = sys.modules.get("talk_probe")
    if probe is not None:
        probe.note(text)


def talk_notes(_home, _launcher, _release, log=print, sleep=time.sleep, rounds=None, runtime=None):
    """Print the voice worker's one numbers-only line per answer: only Home's journal can be read from afar.
    Talk closing moves the last note out of its folder (consumer_voice.LAST_TALK_NOTE), so it is not lost."""
    runtime = Path(f"/run/user/{os.getuid()}/deckai-app") if runtime is None else runtime
    told = collections.deque(maxlen=8)
    while rounds is None or rounds > 0:
        for path in [*runtime.glob("talk-*/talk-note"), runtime / "talk-note-last", *runtime.glob("talk-*/talk-cue*"),
                     *runtime.glob("talk-*/talk-ref"), *runtime.glob("talk-*/talk-en"), *runtime.glob("talk-*/talk-near")]:
            with contextlib.suppress(OSError, ValueError):
                with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
                    text = stream.read(257).decode("ascii").strip()
                if text not in told and len(text) <= 256 and (TALK_NOTE.fullmatch(text) or TALK_CUE.fullmatch(text)
                                                                    or TALK_REF.fullmatch(text) or TALK_EN.fullmatch(text)
                                                                    or MUSE_NEAR.fullmatch(text)):
                    told.append(text)
                    getattr(log, "urgent", log)(text)     # each answer's line before the station's waiting ones
                    to_probe(text)
        for name, pattern in HANDED_NOTES:
            with contextlib.suppress(OSError, ValueError):
                path = runtime / name
                with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
                    text = stream.read(201).decode("ascii").strip()   # MOUTH_SPLIT: up to 171 B
                path.unlink()                     # once per session: the next session's line may be the same
                if pattern.fullmatch(text):
                    getattr(log, "urgent", log)(text)
                    to_probe(text)
        rounds = None if rounds is None else rounds - 1
        sleep(NOTE_POLL)


def muse_loop(home, launcher, release, _log=print):
    """Keep the Muse link as the owner chose it; a release without Muse has nothing to do."""
    try:
        import muse_link
    except ImportError:
        return
    muse_link.home_loop(home, launcher, release)


def settled(home, release):
    """True once this release is the confirmed one: a trial that fails must leave the voice worker alone."""
    state = json.loads((home / ".deckai-managed/managed.json").read_text())
    return state["current"] == release and state["pending"] is None


def install_worker(home, launcher, release, run=subprocess.run):
    """Put the carried voice worker in the release cache and make it the one Talk starts. Returns a state word.

    The worker is a signed release of its own, checked with the Deck's enrolled key here and again at every Talk.
    It first passes its own preflight against the voice profile in use; if not, the current worker stays."""
    with zipfile.ZipFile(launcher) as app:
        if WORKER + "manifest.json" not in app.namelist():
            return "none"
        from app_release import FILES, Releases, check_bundle, sync_dir
        from consumer_policy import WORKER_POINTER
        from consumer_voice import write_private_file
        parts = {}
        for name, limit in zip(FILES, WORKER_LIMITS):
            if not 0 < app.getinfo(WORKER + name).file_size <= limit:
                raise ValueError("worker member outside its size limit")
            parts[name] = app.read(WORKER + name)
    if not settled(home, release):
        return "waiting"
    worker = hashlib.sha256(parts[FILES[0]]).hexdigest()
    config = home / ".config/deckai"
    pointer = config / WORKER_POINTER
    store = Releases(home / ".deckai-managed/cache", config / "release.pub")
    target = store.versions / worker
    if not target.exists():
        for leftover in store.versions.glob(".muse-worker-*"):
            shutil.rmtree(leftover, ignore_errors=True)
        with tempfile.TemporaryDirectory(prefix=".muse-worker-", dir=store.versions) as scratch:
            bundle = Path(scratch) / "worker"
            bundle.mkdir(mode=0o700)
            for name, data in parts.items():
                with os.fdopen(os.open(bundle / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
                    out.write(data)
                    out.flush()
                    os.fsync(out.fileno())
            check_bundle(bundle, store.key, worker)
            profile = config / "consumer-policy/voice.json"
            if profile.exists() and run([sys.executable, "-I", "-B", str(bundle / FILES[2]), "--healthcheck",
                                         "--preflight-profile", str(profile)], cwd=bundle, timeout=60,
                                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL).returncode:
                return "preflight_failed"
            with store.lock():
                sync_dir(bundle)
                os.rename(bundle, target)
                sync_dir(store.versions)
    check_bundle(target, store.key, worker)
    if not pointer.exists() or pointer.read_text() != worker + "\n":
        write_private_file(pointer, (worker + "\n").encode())
    return "ready"


def worker_loop(home, launcher, release, log=print, sleep=time.sleep, rounds=60):
    """Try until the worker is in place, for about ten minutes; Talk keeps the current worker meanwhile."""
    failures, told = 0, None
    for _ in range(rounds):
        try:
            state = install_worker(home, launcher, release)
        except Exception as exc:  # noqa: BLE001 - Home and Talk go on with the current worker
            state = f"failed:{type(exc).__name__}"
            failures += 1
        if state not in ("none", "waiting", told):
            told = state
            log(f"DECKAI_MUSE_WORKER {state}")
        if state in ("none", "ready", "preflight_failed") or failures == 3:
            return state
        sleep(10)


TALK = "talk.json"


def talk_settings(home, launcher, release, log=print, sleep=time.sleep, rounds=60):
    """Put the Talk settings this package carries into ~/.config/deckai/talk.json, for the next Talk; the other
    settings there stay. A package without them, or still on trial, changes nothing. The voice worker checks every
    value again (voice_runtime.talk_options) and uses its defaults when one is not its own."""
    with zipfile.ZipFile(launcher) as app:
        if TALK not in app.namelist():
            return
        wanted = json.loads(app.read(TALK))
    path = home / ".config/deckai" / TALK
    for _ in range(rounds):
        try:
            if settled(home, release):
                try:
                    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
                        old = json.loads(stream.read(1024))
                except (OSError, ValueError):
                    old = None      # none yet, or one that no worker reads
                new = {**(old if isinstance(old, dict) else {}), **wanted}
                if new != old:      # not one write to the microSD more than needed
                    from consumer_voice import write_private_file
                    write_private_file(path, json.dumps(new, sort_keys=True).encode())
                log("DECKAI_TALK_SETTINGS " + " ".join(f"{key}={value}" for key, value in sorted(wanted.items())))
                return
        except Exception as exc:  # noqa: BLE001 - Talk goes on with the settings it has
            log(f"DECKAI_TALK_SETTINGS failed:{type(exc).__name__}")
            return
        sleep(10)


DND = "talk-dnd.json"


def talk_dnd_order(home, launcher, release, log=print, sleep=time.sleep, rounds=60):
    """The do-not-disturb setting this package carries (talk_dnd: on, start, end), written to
    ~/.config/deckai/talk-dnd.json once the package is kept, and once only: the owner's later Settings taps stay."""
    with zipfile.ZipFile(launcher) as app:
        if DND not in app.namelist():
            return
        wanted = json.loads(app.read(DND))
    for _ in range(rounds):
        try:
            if settled(home, release):
                import talk_dnd
                talk_dnd.apply_order(wanted, release, talk_dnd.path(home), log)
                return
        except Exception as exc:  # noqa: BLE001 - the setting the Deck has stays
            log(f"DECKAI_TALK_DND_ORDER failed:{type(exc).__name__}")
            return
        sleep(10)


# The Talk models read once into the page cache, so that a tap loads them from memory, not from the SSD or SD.
PRELOAD = (("llm/Qwen3-0.6B-Q8_0.gguf", False), ("asr/sensevoice-small-int8", True), ("tts/zipvoice", True),
           ("tts/kokoro", True))
PRELOAD_LIMIT, PRELOAD_POLL = 2 << 30, 5


def on_ac(supplies=Path("/sys/class/power_supply")):
    for node in supplies.glob("*"):
        with contextlib.suppress(OSError):
            if (node / "type").read_text().strip() == "Mains" and (node / "online").read_text().strip() == "1":
                return True
    return False


PRELOAD_BATTERY = 50    # on battery, preload only above this charge (%)


def battery_percent(supplies=Path("/sys/class/power_supply")):
    for node in supplies.glob("*"):
        with contextlib.suppress(OSError, ValueError):
            if (node / "type").read_text().strip() == "Battery":
                return int((node / "capacity").read_text())
    return None


def preload(home, log=print, ac=on_ac, battery=battery_percent):
    """Read the Talk models once, on AC power or above PRELOAD_BATTERY % charge; None otherwise."""
    if not ac() and (battery() or 0) <= PRELOAD_BATTERY:
        return None
    import model_storage
    started, total = time.monotonic(), 0
    shared = getattr(sys.modules.get("talk_probe"), "_SHARED", {})
    shared["preload"] = True        # 9p: whether the preload was reading (kept for the tests' view of it)
    try:
        for relative, directory in PRELOAD:
            with contextlib.suppress(Exception):   # a missing or refused model is only not preloaded
                found = model_storage.pick(home, relative, lambda _path: None, directory)
                if found is None:
                    continue
                files = sorted(f for f in found[1].rglob("*") if f.is_file() and not f.is_symlink()) if directory else [found[1]]
                for name in files:
                    with open(name, "rb", buffering=0) as stream:
                        while total < PRELOAD_LIMIT and (chunk := stream.read(1 << 20)):
                            total += len(chunk)
    finally:
        shared["preload"] = False
    line = f"DECKAI_TALK_PRELOAD bytes={total} ms={round((time.monotonic() - started) * 1000)}"
    log(line)
    return line


def idle_io():
    """This thread's reads at the idle I/O class (9p: an fsync waited for the SD)."""
    if sys.platform.startswith("linux") and os.uname().machine == "x86_64":
        with contextlib.suppress(Exception):
            import ctypes
            ctypes.CDLL(None).syscall(251, 1, 0, 3 << 13)    # ioprio_set(WHO_PROCESS, this thread, CLASS_IDLE)


def home_painted(timeout=FIRST_SYNC, sleep=time.sleep):
    """Wait until Home is painted (home_boot), at most timeout s; a package without home_boot waits it all.
    True when Home has painted its first frame."""
    try:
        import home_boot
    except ImportError:
        sleep(timeout)
        return False
    return home_boot.PAINTED.wait(timeout)


def preload_loop(home, launcher, release, log=print, sleep=time.sleep, rounds=None, runtime=None, ac=on_ac,
                 painted=home_painted, battery=battery_percent):
    """Once Home is painted, and after each Talk session ends (its talk-* folder is gone), at the lowest priority."""
    with contextlib.suppress(OSError, AttributeError):   # no nice() off Linux
        os.nice(19)     # this thread only: Linux gives each thread its own nice value
    idle_io()
    runtime = Path(f"/run/user/{os.getuid()}/deckai-app") if runtime is None else runtime
    shown = painted()
    talking = None
    while rounds is None or rounds > 0:
        now = any(path.is_dir() for path in runtime.glob("talk-*"))     # not talk-note-last
        if not now and talking is not False:    # Home has started, or a session has just ended
            preload(home, log, ac, battery)
        if shown:
            # Home painted and the models read (or not to be read on battery): the warm session of Home's start
            # may begin now, not 75 s after it (talk_panel.PRELOADED; lead decision 2026-12-23, R2).
            shown = False
            panel = sys.modules.get("talk_panel")
            if panel is not None and hasattr(panel, "PRELOADED"):
                panel.PRELOADED.set()
        talking = now
        rounds = None if rounds is None else rounds - 1
        sleep(PRELOAD_POLL)


def prune_loop(home, launcher, release, log=print, sleep=time.sleep, rounds=60):
    """Free the SD of old releases once, after this release is the confirmed one: never during its trial, so a
    rollback still finds everything. release_prune keeps the worker, the pinned Home and every way back."""
    try:
        import release_prune
    except ImportError:
        return None
    for _ in range(rounds):
        try:
            ready = settled(home, release)
        except Exception:  # noqa: BLE001 - no managed state yet: wait, delete nothing
            ready = False
        if ready:
            line = release_prune.run(home / ".deckai-managed/cache", launcher, release, log)
            if "skipped=busy" not in line:      # a worker going in holds the release lock: try again
                return line
        sleep(10)
    return None


def restored_worker(home, _launcher=None, _release=None, log=print, sleep=time.sleep):
    """After a restore: say which voice worker Talk starts now, and whether it is there and verifies."""
    sleep(FIRST_SYNC)       # Home's own start has put the pointer back (consumer_voice.import_bundled_policy)
    worker = "none"
    try:
        from app_release import check_bundle
        from consumer_voice import worker_release
        config = home / ".config/deckai"
        worker = worker_release(config)
        check_bundle(home / ".deckai-managed/cache/versions" / worker, config / "release.pub", worker)
        state = "ready"
    except Exception as exc:  # noqa: BLE001 - a report only
        state = f"failed:{type(exc).__name__}"
    log(f"DECKAI_RESTORE_WORKER {worker[:12]} {state}")


def stop_units(run=subprocess.run):
    for unit in UNITS:
        for verb in ("stop", "reset-failed"):
            try:
                run(["/usr/bin/systemctl", "--user", verb, unit], timeout=40, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (OSError, subprocess.SubprocessError):
                pass


def keep_lan_choice():
    """Home applies its signed "LAN API on" once per release ID. This release is the same Home, already applied:
    a new ID must not turn the API back on after the owner turned it off."""
    import lan_api
    lan_api.apply_release = lambda *_args: "DECKAI_LAN_API_RELEASE overlay=unchanged"


def sd_models(home, launcher, release, log=print):
    """One signed order to delete or restore superseded SD models; a package without one has nothing to do."""
    try:
        import sd_model_cleanup
    except ImportError:
        return
    sd_model_cleanup.loop(home, launcher, release, log)


def shadow_diag(home, launcher, release, log=print):
    """One signed still read + diagnostic shadow run + viewer (tinyrover_shadow_order); a package without the
    option carries no such module and has nothing to do."""
    try:
        import tinyrover_shadow_order
    except ImportError:
        return None
    return tinyrover_shadow_order.loop(home, launcher, release, log)


def probe_loop(home, launcher, release, log=print):
    """One signed remote Talk check (talk_probe); a package without the order carries no talk_probe."""
    try:
        import talk_probe
    except ImportError:
        return
    talk_probe.loop(home, launcher, release, log, settled=settled)    # this module is the package's __main__


def talk_log_replay(home, launcher, _release, log=print):
    """--talk-log-replay N: the owner's last N Talk turns from the SSD turn log, once, in parts (talk_lines)."""
    try:
        import talk_lines
        talk_lines.replay_turn_log(home, launcher, log)
    except Exception as exc:  # noqa: BLE001 - a line rather than a thread that ends without one
        getattr(log, "urgent", log)("DECKAI_TALK_LOG_REND " + json.dumps({"error": type(exc).__name__[:30]}))


def ready_loop(home, _launcher, _release, log=None):
    """Read-only: is the car's data good enough to train on? A release without the module has nothing to do."""
    try:
        import tinyrover_ready
    except ImportError:
        return
    tinyrover_ready.loop(home, log)


def boot_mark(name):
    """home_boot's uptime mark; a package without it (restore) has nothing to mark."""
    with contextlib.suppress(ImportError):
        import home_boot
        home_boot.mark(name)


def boot_line(_home, _launcher, _release, log=print):
    """One DECKAI_BOOT_TIMING line once Home is painted, printed at once (urgent)."""
    try:
        import home_boot
    except ImportError:
        return None
    return home_boot.report(getattr(log, "urgent", log))


def screen_loop(_home, _launcher, _release, log=print):
    """The idle screen-off and the power button (home_screen); its lines are printed at once (urgent)."""
    try:
        import home_screen
    except ImportError:
        return None
    return home_screen.run(getattr(log, "urgent", log), on_ac)


def probe_mic_check(home, _launcher, _release, log=print, sleep=time.sleep, rounds=6, wait=30, run=subprocess.run,
                    probe_wait=PROBE_MIC_WAIT):
    """Once per Home start: a default microphone a Talk probe left on its source goes back. With a probe in the
    package probe_mic.heal (the saved owner value); else that default is cleared (WirePlumber picks one)."""
    say = getattr(log, "urgent", log)
    try:
        import probe_mic
        heal = probe_mic.heal
    except ImportError:
        def heal(_home, run, say, why):
            key, meta = "default.configured.audio.source", "/usr/bin/pw-metadata"
            try:
                text = run([meta, "0"], capture_output=True, text=True, timeout=3).stdout or ""
                if any(f"key:'{key}'" in line and '"deckai_probe_mic"' in line for line in text.splitlines()):
                    run([meta, "-d", "0", key], capture_output=True, timeout=3)
                    say(f"DECKAI_TALK_PROBE_RESTORE ok value=none why={why}")
                return "key:'default." in text
            except (OSError, subprocess.SubprocessError):
                return False
    waited = 0
    while rounds > 0:
        sleep(wait)
        probe = sys.modules.get("talk_probe")
        if probe is not None and probe.keeping_lit() and waited < probe_wait:
            # A probe is pending or running: its source is its own, it heals and restores itself (9j: this check
            # put the owner's default back during its turns). Heal once it is over (9l: a run order stays "lit").
            waited += wait
            continue
        rounds -= 1
        if heal(home, run, say, "home-start"):
            return True
    return False


def reboot_order(home, launcher, release, log=print):
    """One signed reboot (power_order, --reboot-order); a package without the module has nothing to do."""
    try:
        import power_order
    except ImportError:
        return None
    return power_order.loop(home, launcher, release, getattr(log, "urgent", log), settled)


def display_diag(_home, _launcher, _release, log=print, sleep=time.sleep, rounds=13):
    """DECKAI_DISPLAY_DIAG at start and every 10 s for 2 minutes, printed at once (urgent)."""
    import standby_motion
    for index in range(rounds):
        with contextlib.suppress(Exception):
            getattr(log, "urgent", log)(standby_motion.display_diag())
        if index < rounds - 1:
            sleep(10)


def main():
    boot_mark("main")
    launcher = Path(sys.argv[0]).resolve(strict=True)
    home = Path.home().resolve(strict=True)
    base = pinned_home(launcher, home)
    boot_mark("pinned")
    stage_b, args = mode_of(launcher) == "stage-b", sys.argv[1:]
    sys.path.append(str(base))   # after this archive: the Home's other modules
    if args[:1] == ["--tinyrover"]:
        if not stage_b or len(args) != 4 or args[1] not in ("watch", "shadow", "provision", "acceptance"):
            return 2
        import tinyrover_service    # shadow: a candidate's read-only look at the live pictures (tinyrover_learn)
        return tinyrover_service.run_op(launcher, *args[1:])
    if args[:1] == ["--muse"]:
        if not stage_b:
            return 2
        import muse_setup
        return muse_setup.main(launcher, args[1:])
    if args not in (["--healthcheck"], ["--serve"]):
        return 2
    if stage_b:
        load_overlay(launcher)
    keep_lan_choice()
    if args == ["--serve"]:
        print(f"DECKAI_TINYROVER_OVERLAY mode={'stage-b' if stage_b else 'restore'} "
              f"base={base.parent.name[:12]}", flush=True)
        log = PacedLog()
        extra = (home, launcher, os.environ["DECKAI_RELEASE_ID"], log)
        if not stage_b:
            threading.Thread(target=stop_units, daemon=True, name="overlay-stop_units").start()
        for target in (station_loop, muse_loop, worker_loop, ready_loop, talk_notes, sd_models, talk_settings, talk_dnd_order,
                       prune_loop, shadow_diag, preload_loop, probe_loop, boot_line, screen_loop,
                       reboot_order, display_diag, probe_mic_check, talk_log_replay) if stage_b else (restored_worker,):
            threading.Thread(target=target, args=extra, daemon=True, name="overlay-" + target.__name__).start()
        threading.Thread(target=log.run, daemon=True, name="overlay-log").start()
    if stage_b:
        import home_mouth16     # the Home itself, with the 16-picture mouth when this package carries it
        home_mouth16.run(base, launcher)
    else:
        runpy.run_path(str(base), run_name="__main__")
    return 0


if __name__ == "__main__":
    sys.exit(main())
