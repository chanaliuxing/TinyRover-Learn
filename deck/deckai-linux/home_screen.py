"""Idle screen-off and the power button (overlay thread; owner 2026-12-22): idle blanks the screen and a tap
wakes it; a short power press turns it off and the next one on; nothing shuts down by itself.

tinyrover_overlay.screen_loop reads its own evdev copies of the touchscreen, the controller and every KEY_POWER
device (deckai is in `input`; nothing is grabbed, so Home still gets every event):

- idle: IDLE_BATTERY s on battery, IDLE_AC s on AC, with no input and no Talk session (a talk-* folder in the
  runtime dir), nor while a Talk probe order holds the screen (talk_probe.keeping_lit()), nor while a watch-only
  page holds it (keep_awake: the TinyRover Observe page, renewed by its poll; idle counts again from its end).
- wake: a touch-down or any key press. Home swallows the waking tap: while the screen is dark
  standby_motion.allowed() and backlight_state() say so (Screen.dark), the loop drops touches and closes the
  keyboard, and drops the first touch after the screen is back (home_standby visible_at_touch).
- a short power press toggles the screen; a hold of HOLD s asks root for a power-off (power-v1: poweroff.request
  in the runtime dir), screen on first so Home's SIGTERM path shows the shutdown page. A device that reports press
  and release in one report (the ACPI button) cannot time a hold: two presses within DOUBLE s ask instead.
- blank by bl_power when power-v1's udev rule made it writable, and FBIOBLANK on Home's /dev/fb0 fd too
  (bl_power=4 may only dim an amdgpu panel); the lines name the ways that took effect.

    DECKAI_SCREEN ready mode=bl+fbblank|fbblank fb=<fb0 name> touch=<n> keys=<n> power=<n>
    DECKAI_SCREEN off|on why=idle|power|tap|key|probe wake_ms=<n> mode=bl+fbblank|bl|fbblank
    DECKAI_SCREEN poweroff how=hold|double request=written|failed:<error>
    DECKAI_VOLUME_INPUT dev=<volume key nodes> perm=ok|denied grabbed=<nodes held by another process>|none
Off lines give the ms the blank took; on lines the ms from the waking input to Home's loop seeing the lit screen.
"""
import atexit
import contextlib
import errno
import os
from pathlib import Path
import select
import stat
import struct
import sys
import threading
import time

IDLE_BATTERY, IDLE_AC = 120, 300
HOLD = 1.5          # a press held this long asks for a power-off
TOGETHER = .02      # press and release closer than this (event times) came in one report: no hold can be timed
DOUBLE = .5         # on such a device, a second press this soon after the first asks for the power-off
SAME_PRESS = .3     # a press on another KEY_POWER device this soon is the same press, seen twice
POLL, TALK_POLL, AC_POLL, RESCAN = .25, 1.0, 5.0, 30.0
SEEN_WAIT = 2.0     # an on line waits this long for Home's loop to see the lit screen
EVENT = struct.Struct("@llHHi")
EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
KEY_POWER, BTN_TOUCH, ABS_MT_TRACKING_ID = 116, 330, 57
LAST_VOLUME = [None, float("-inf")]     # the last volume key's node, time.monotonic()
INPUT_PROP_DIRECT = 1
EVIOCGBIT_KEY, EVIOCGPROP = 0x80604521, 0x80044509   # EVIOCGBIT(EV_KEY, 96), EVIOCGPROP(4)
FBIOBLANK, FB_BLANK_UNBLANK, FB_BLANK_POWERDOWN = 0x4611, 0, 4
POWEROFF = "poweroff.request"   # power-v1: an empty file of deckai; root turns it into a power-off
CONTROL = [None]                # the running thread's Control, for lit_for_power
MARKER = "screen-off"           # holds the mode while the screen is dark, so the next Home start lights it again
AWAKE = {}                      # name -> time.monotonic() until which a watch-only page keeps the screen lit
AWAKE_LOCK = threading.Lock()


def keep_awake(name, until):
    """A watch-only page (tinyrover_observe) holds the idle blank off until `until` (monotonic); it renews this
    from its poll, so a page that stops being drawn lets go by itself. A power press still blanks."""
    with AWAKE_LOCK:
        AWAKE[name] = until


def let_sleep(name):
    """The page is closed: normal blanking returns, idle counted from now."""
    with AWAKE_LOCK:
        AWAKE.pop(name, None)


def awake_held(now):
    with AWAKE_LOCK:
        for name in [n for n, until in AWAKE.items() if until <= now]:
            del AWAKE[name]
        return bool(AWAKE)


class Screen:
    """Lit or dark, as Home's loop reads it (standby_motion.SCREEN). After a wake Home reads dark once more if it
    never saw the screen dark, so its loop always drops the waking tap."""

    def __init__(self, clock=time.monotonic):
        self.clock, self.lock = clock, threading.Lock()
        self.lit, self.seen, self.saw_lit = True, True, None

    def dark(self):
        with self.lock:
            if not self.lit or not self.seen:
                self.seen = True
                return True
            if self.saw_lit is None:
                self.saw_lit = self.clock()
            return False

    def set(self, lit):
        with self.lock:
            self.lit = lit
            if not lit:
                self.seen = False
            self.saw_lit = None

    def relight(self):
        """Undo a set(False) whose blank did not happen: lit, as if it never went dark."""
        with self.lock:
            self.lit, self.seen, self.saw_lit = True, True, None


class Blanker:
    """Screen off by bl_power (when writable) and then FBIOBLANK too: on amdgpu bl_power=4 may only dim the panel.
    set() returns the ways that took effect, "bl+fbblank", "bl" or "fbblank", or None when none did."""

    def __init__(self, backlight=Path("/sys/class/backlight"), fb="/dev/fb0", ioctl=None, fds=Path("/proc/self/fd")):
        self.backlight, self.fb, self.ioctl, self.fds = Path(backlight), fb, ioctl, Path(fds)

    def bl_power(self):
        panels = [path for path in self.backlight.glob("amdgpu_bl*") if path.name[9:].isdigit()]
        if len(panels) != 1:
            return None
        node = panels[0] / "bl_power"
        return node if os.access(node, os.W_OK) else None

    def mode(self):
        return "bl+fbblank" if self.bl_power() is not None else "fbblank"

    def home_fd(self):
        """Home's own open /dev/fb0 (startup_page.display, this process), or None."""
        with contextlib.suppress(OSError):
            for name in os.listdir(self.fds):
                with contextlib.suppress(OSError):
                    if name.isdigit() and os.readlink(self.fds / name) == self.fb:
                        return int(name)
        return None

    def fb_blank(self, value):
        ioctl = self.ioctl
        if ioctl is None:
            import fcntl
            ioctl = fcntl.ioctl
        fd = self.home_fd()
        if fd is not None:
            ioctl(fd, FBIOBLANK, value)
            return
        fd = os.open(self.fb, os.O_RDWR | getattr(os, "O_CLOEXEC", 0))   # Home has not opened it (yet)
        try:
            ioctl(fd, FBIOBLANK, value)
        finally:
            os.close(fd)

    def set(self, lit, mode=None):
        """Light or blank the screen by every way in mode ("bl+fbblank"); mode None tries both, bl first."""
        took = []
        for way in mode.split("+") if mode else ("bl", "fbblank"):
            try:
                if way == "bl":
                    node = self.bl_power()
                    if node is None:
                        continue
                    node.write_text("0" if lit else "4")
                elif way == "fbblank":
                    self.fb_blank(FB_BLANK_UNBLANK if lit else FB_BLANK_POWERDOWN)
                else:
                    continue
                took.append(way)
            except OSError:
                continue
        return "+".join(took) or None


def fb_name(path=Path("/sys/class/graphics/fb0/name")):
    try:
        name = path.read_text().strip()
    except OSError:
        return "na"
    return "".join(c for c in name if c.isalnum() or c in "-_.")[:24] or "na"


class Control:
    """The idle and power-button state machine; events and ticks come with the time (monotonic) they were read."""

    def __init__(self, blanker, runtime, log, ac=lambda: False, clock=time.monotonic):
        self.blanker, self.runtime, self.log, self.ac, self.clock = blanker, Path(runtime), log, ac, clock
        self.screen = Screen(clock)
        now = clock()
        self.last_input, self.mode, self.why_off = now, None, None
        self.talking, self.on_ac, self.next_talk, self.next_ac = False, False, now, now
        self.press = None           # [device, read time, woke the screen]
        self.down = {}              # device: event time of its press, until its release
        self.last_power = (None, float("-inf"))     # device and time of the last press seen
        self.last_together = float("-inf")
        self.together = set()       # devices that report press and release in one report
        self.timed = set()          # devices that time a hold: once one is known, the others are ignored
        self.waking = None          # (why, read time, mode) until the on line is logged
        self.powering_off, self.failed = False, False
        self.held = False           # a Talk probe order holds the screen lit (talk_probe.keeping_lit)

    # -- screen
    def blank(self, why, now):
        started = time.perf_counter()
        # Dark for Home first, then the panel: Deck 9c16 21:30:02, the panel went dark while SCREEN still said lit,
        # and Home's loop in between read it as another owner of the display ("leased-unconfirmed"), which closed
        # the parked Talk worker (released why=close) instead of keeping it (talk_panel.confirm_display kept_dark).
        self.screen.set(False)
        mode = self.blanker.set(False)
        if mode is None:
            self.screen.relight()
            if not self.failed:
                self.log("DECKAI_SCREEN failed why=" + why + " mode=none")
                self.failed = True
            return False
        self.mode, self.why_off, self.waking = mode, why, None
        with contextlib.suppress(OSError):
            (self.runtime / MARKER).write_text(mode)
        self.log(f"DECKAI_SCREEN off why={why} wake_ms={round((time.perf_counter() - started) * 1000)} mode={mode}")
        return True

    def wake(self, why, read_at):
        if self.screen.lit:
            return False
        mode = self.blanker.set(True, self.mode) or self.blanker.set(True)
        self.screen.set(True)
        with contextlib.suppress(OSError):
            (self.runtime / MARKER).unlink()
        self.last_input, self.waking = self.clock(), (why, read_at, mode or self.mode)
        return True

    def restore(self):
        """At start: light a screen an earlier Home left dark (its marker names the way)."""
        try:
            mode = (self.runtime / MARKER).read_text().strip()
        except OSError:
            return None
        if mode in ("bl", "fbblank", "bl+fbblank"):
            self.blanker.set(True, mode)
        with contextlib.suppress(OSError):
            (self.runtime / MARKER).unlink()
        return mode

    def lit_for_power(self):
        """Light the screen for a power-off or reboot: Home's SIGTERM path then shows its shutdown page."""
        self.powering_off = True
        self.wake("power", self.clock())

    def light(self):
        """Leave the screen lit (thread failure, interpreter exit)."""
        if not self.screen.lit:
            self.blanker.set(True, self.mode)
            self.screen.set(True)
            with contextlib.suppress(OSError):
                (self.runtime / MARKER).unlink()

    # -- input
    def touch_down(self, now):
        self.last_input = now
        self.wake("tap", now)

    def key(self, device, code, value, now, stamp):
        if code == KEY_POWER:
            self.power(device, value, now, stamp)
            return
        if value in (1, 2):
            self.last_input = now
            if value == 1:
                self.wake("key", now)

    def power(self, device, value, now, stamp):
        if value == 1:
            self.down[device] = stamp
        elif value == 0 and device in self.down:   # learnt on every press, also on one counted elsewhere
            (self.together if stamp - self.down.pop(device) < TOGETHER else self.timed).add(device)
        if self.timed and device in self.together:
            return      # the ACPI copy of a press that a timing device reports too
        if value == 1:
            last_device, last_at = self.last_power
            if device != last_device and now - last_at < SAME_PRESS:
                return      # the same press from a second KEY_POWER device
            self.last_power = (device, now)
            self.last_input = now
            self.press = [device, now, self.wake("power", now)]
            return
        if value != 0 or self.press is None or self.press[0] != device:
            return
        _, pressed_at, woke = self.press
        self.press = None
        if device in self.together:      # press and release in one report: count presses instead
            double = now - self.last_together < DOUBLE
            self.last_together = now
            if double:
                self.poweroff("double", now)
                return
        if not woke and now - pressed_at < HOLD:
            if self.screen.lit:
                self.blank("power", now)
            else:
                self.wake("power", now)

    def poweroff(self, how, now):
        if self.powering_off:
            return
        self.powering_off = True
        self.wake("power", now)      # Home shows its shutdown page on the SIGTERM that follows
        request = self.runtime / POWEROFF
        try:
            request.unlink(missing_ok=True)
            with request.open("x"):
                pass
            state = "written"
        except OSError as exc:
            state = "failed:" + type(exc).__name__
        self.log(f"DECKAI_SCREEN poweroff how={how} request={state}")

    # -- time
    def talk_open(self):
        # Not talk-note-last; and not a parked worker (consumer_voice.park: "parked" in its folder, microphone closed),
        # which Home keeps through its own blank (talk_panel.confirm_display): the screen still goes dark when idle.
        return any(path.is_dir() and not (path / "parked").exists() for path in self.runtime.glob("talk-*"))

    def probe_hold(self):
        probe = sys.modules.get("talk_probe")        # in-process hook; a package without the order has none
        return probe is not None and bool(getattr(probe, "keeping_lit", lambda: False)())

    def light_for_probe(self, now):
        """A probe order starts: the screen on, every way, also when this thread thinks it is lit already (a
        Home before this one may have left bl_power or FBIOBLANK off); a dark one wakes as for a tap."""
        if not self.screen.lit:
            self.wake("probe", now)
            return
        mode = self.blanker.set(True)
        self.log(f"DECKAI_SCREEN on why=probe wake_ms=0 mode={mode or 'none'}")

    def tick(self, now):
        if self.press is not None and self.press[0] not in self.together and now - self.press[1] >= HOLD:
            self.press = None
            self.poweroff("hold", now)
        if now >= self.next_talk:
            hold = self.probe_hold()
            if hold and not self.held:
                self.light_for_probe(now)       # once per order: an owner's power press later still blanks
            self.held = hold
            with contextlib.suppress(OSError):
                self.talking = hold or self.talk_open()
            self.next_talk = now + TALK_POLL
        if self.talking or awake_held(now):
            self.last_input = now       # idle counts from the end of the session, or of the watch-only page
        if now >= self.next_ac:
            with contextlib.suppress(Exception):
                self.on_ac = bool(self.ac())
            self.next_ac = now + AC_POLL
        idle = IDLE_AC if self.on_ac else IDLE_BATTERY
        if (self.screen.lit and not self.talking and not self.powering_off and not self.failed
                and now - self.last_input >= idle):
            self.blank("idle", now)
        if self.waking is not None:
            why, read_at, mode = self.waking
            saw = self.screen.saw_lit
            if saw is not None or now - read_at >= SEEN_WAIT:
                self.waking = None
                at = saw if saw is not None else now
                self.log(f"DECKAI_SCREEN on why={why} wake_ms={max(0, round((at - read_at) * 1000))} mode={mode}")


# -- evdev
def has(bits, code):
    return bool(bits[code // 8] & (1 << (code % 8)))


def probe(fd):
    """touch, power, keys or None for an open evdev node."""
    import fcntl
    keys, props = bytearray(96), bytearray(4)
    fcntl.ioctl(fd, EVIOCGBIT_KEY, keys, True)
    with contextlib.suppress(OSError):
        fcntl.ioctl(fd, EVIOCGPROP, props, True)
    if has(keys, BTN_TOUCH) and has(props, INPUT_PROP_DIRECT):
        return "touch"
    if has(keys, KEY_POWER):
        return "power"
    return "keys" if any(keys) else None


def node_name(fd):
    import fcntl
    raw = bytearray(64)
    with contextlib.suppress(OSError):
        fcntl.ioctl(fd, 0x80404506, raw, True)  # EVIOCGNAME(64)
    return "".join(c if c.isalnum() or c in "._-" else "_" for c in raw.decode("latin-1").split("\0")[0])[:32] or "-"


def volume_input(inputs):
    import fcntl
    nodes, held = [], []
    for fd in sorted(inputs.open):
        keys = bytearray(96)
        with contextlib.suppress(OSError):
            fcntl.ioctl(fd, EVIOCGBIT_KEY, keys, True)
        if has(keys, 114) or has(keys, 115):
            nodes.append(node_name(fd))
            try:
                fcntl.ioctl(fd, 0x40044590, 1)  # EVIOCGRAB
                fcntl.ioctl(fd, 0x40044590, 0)
            except OSError as exc:
                held += nodes[-1:] if exc.errno == errno.EBUSY else []
    return (f"DECKAI_VOLUME_INPUT dev={','.join(nodes)[:100] or 'none'} perm={'denied' if inputs.denied else 'ok'} "
            f"grabbed={','.join(held)[:60] or 'none'}")


class Inputs:
    """Every evdev node worth reading: {fd: (path, kind)}; new nodes are picked up at each scan."""

    def __init__(self, root=Path("/dev/input"), probe=probe):
        self.root, self.probe, self.open, self.denied = Path(root), probe, {}, False

    def scan(self):
        known = {path for path, _ in self.open.values()}
        for path in sorted(self.root.glob("event*")):
            if path in known or not path.name[5:].isdigit():
                continue
            fd = None
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
                if not stat.S_ISCHR(os.fstat(fd).st_mode):
                    continue
                kind = self.probe(fd)
                if kind is not None:
                    self.open[fd], fd = (path, kind), None
            except OSError as exc:
                self.denied |= exc.errno in (errno.EACCES, errno.EPERM)
            finally:
                if fd is not None:
                    os.close(fd)

    def counts(self):
        kinds = [kind for _, kind in self.open.values()]
        return {kind: kinds.count(kind) for kind in ("touch", "keys", "power")}

    def read(self, fd):
        """The (seconds, type, code, value) events waiting on fd; a gone device is closed and dropped."""
        try:
            raw = os.read(fd, EVENT.size * 64)
        except BlockingIOError:
            return []
        except OSError:
            raw = b""
        if not raw or len(raw) % EVENT.size:
            self.open.pop(fd, None)
            with contextlib.suppress(OSError):
                os.close(fd)
            return []
        return [(sec + usec / 1e6, kind, code, value) for sec, usec, kind, code, value in EVENT.iter_unpack(raw)]


def feed(control, path, kind, events, now):
    for stamp, ev, code, value in events:
        if kind == "touch":
            if (ev == EV_KEY and code == BTN_TOUCH and value == 1) or (ev == EV_ABS and code == ABS_MT_TRACKING_ID
                                                                       and value >= 0):
                control.touch_down(now)
            elif ev == EV_ABS:
                control.last_input = now        # a finger moving on the screen
        elif ev == EV_KEY:
            control.key(path, code, value, now, stamp)


def runtime_dir():
    return Path(f"/run/user/{os.getuid()}/deckai-app")


def run(log=print, ac=lambda: False, runtime=None, blanker=None, inputs=None, clock=time.monotonic, rounds=None,
        select_=select.select):
    """The thread: never raises; any failure leaves the screen lit and Home as it was before this module."""
    import standby_motion as motion
    control = None
    try:
        control = Control(blanker or Blanker(), runtime_dir() if runtime is None else runtime, log, ac, clock)
        control.restore()
        inputs = inputs or Inputs()
        inputs.scan()
        motion.SCREEN, CONTROL[0] = control.screen, control
        atexit.register(control.light)
        counts = inputs.counts()
        log(f"DECKAI_SCREEN ready mode={control.blanker.mode()} fb={fb_name()} touch={counts['touch']} "
            f"keys={counts['keys']} power={counts['power']}")
        with contextlib.suppress(Exception):
            log(volume_input(inputs))
        next_scan = clock() + RESCAN
        while rounds is None or rounds > 0:
            ready = select_(list(inputs.open), [], [], POLL)[0] if inputs.open else (time.sleep(POLL) or [])
            now = clock()
            for fd in ready:
                path, kind = inputs.open.get(fd, (None, None))
                if kind is not None:
                    events = inputs.read(fd)
                    if any(e[1:] in ((EV_KEY, 114, 1), (EV_KEY, 115, 1)) for e in events):
                        LAST_VOLUME[:] = [node_name(fd), time.monotonic()]
                    feed(control, path, kind, events, now)
            control.tick(now)
            if now >= next_scan:
                inputs.scan()
                next_scan = now + RESCAN
            rounds = None if rounds is None else rounds - 1
    except Exception as exc:  # noqa: BLE001 - Home goes on with a lit screen
        log(f"DECKAI_SCREEN failed:{type(exc).__name__}")
    finally:
        if control is not None:
            with contextlib.suppress(Exception):
                control.light()
        motion.SCREEN, CONTROL[0] = None, None


def lit_for_power():
    """For another thread (power_order): light the screen before a power request; False without this thread."""
    control = CONTROL[0]
    if control is None:
        return False
    control.lit_for_power()
    return True
