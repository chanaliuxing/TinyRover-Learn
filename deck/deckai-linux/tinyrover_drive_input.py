"""TinyRover manual drive: the Deck input bridge (docs/tinyrover-drive-interface.md).

Home reports a tap only once the finger is lifted, and talk_keyboard reports presses only, so neither can drive a
hold. While the Drive page is open, InputThread reads the Deck's own touchscreen and built-in controller itself and
feeds down / move / up to DrivePanel.handle_input. Nothing is grabbed: Talk and Home keep their own readers.

Self-contained (stdlib only) so the overlay carries all of it: the device rules are the pinned Home's own
(home_standby.Touch / reference_point / touch_transform, talk_keyboard.built_in), copied here, not imported.
"""
import json
import os
from pathlib import Path
import re
import stat
import struct
import subprocess
import threading
import time

UP, DOWN, LEFT, RIGHT = "UP", "DOWN", "LEFT", "RIGHT"
# evdev codes: lizard mode (hid-steam keyboard: KEY_UP/DOWN/LEFT/RIGHT) and gamepad mode (BTN_DPAD_*).
KEYS = {103: UP, 108: DOWN, 105: LEFT, 106: RIGHT, 544: UP, 545: DOWN, 546: LEFT, 547: RIGHT}
HAT_X, HAT_Y = 16, 17   # ABS_HAT0X / ABS_HAT0Y
W, H = 1280, 800        # Home's reference frame
INPUT_ID = struct.Struct("HHHH")
BUILT_IN = (0x03, 0x28DE, 0x1205)       # USB, Valve, the Deck's controller (talk_keyboard.BUILT_IN)


def built_in(fd):
    """True only for the Deck's own controller, by its kernel input id (EVIOCGID)."""
    import fcntl
    raw = bytearray(INPUT_ID.size)
    try:
        fcntl.ioctl(fd, 0x80084502, raw, True)
    except OSError:
        return False
    return INPUT_ID.unpack(raw)[:3] == BUILT_IN


def viewport(width, height, rotated):
    sw, sh = (H, W) if rotated else (W, H)
    nw = min(width, height * sw // sh)
    nh = min(height, width * sh // sw)
    if not nw or not nh:
        raise ValueError("empty viewport")
    return (width - nw) // 2, (height - nh) // 2, nw, nh


def reference_point(x, y, width, height, rotated, transform="native"):
    """home_standby.reference_point: 0..1 of the panel to Home's frame."""
    if transform == "landscape":
        return x * W, y * H
    if transform == "reverse-landscape":
        return (1 - x) * W, (1 - y) * H
    if transform == "reverse-native":
        x, y = 1 - x, 1 - y
    ox, oy, nw, nh = viewport(width, height, rotated)
    x, y = (x * width - ox) / nw, (y * height - oy) / nh
    return (y * W, (1 - x) * H) if rotated else (x * W, y * H)


def touch_transform():
    """home_standby.touch_transform: the owner's private touch orientation, default native."""
    path = Path.home() / ".config/deckai/home-standby.json"
    if not path.exists():
        return "native"
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > 1024:
        raise ValueError("invalid private standby touch configuration")
    obj = json.loads(path.read_text())
    if set(obj) != {"touch_transform"} or obj["touch_transform"] not in (
            "native", "reverse-native", "landscape", "reverse-landscape"):
        raise ValueError("unsupported touch transform")
    return obj["touch_transform"]


class Touch:
    """The one touchscreen (udev ID_INPUT_TOUCHSCREEN, not a keyboard), as home_standby.Touch.open finds it."""

    def __init__(self, fd, mt, ranges):
        self.fd, self.mt, self.ranges = fd, mt, ranges

    @staticmethod
    def axis(fd, code):
        import fcntl
        buf = bytearray(24)
        fcntl.ioctl(fd, 0x80184540 + code, buf, True)       # EVIOCGABS(code)
        _, low, high, *_ = struct.unpack("6i", buf)
        if high <= low:
            raise ValueError("invalid touch axis")
        return low, high

    @classmethod
    def open(cls):
        candidates = []
        for path in sorted(Path("/dev/input").glob("event*")):
            if not re.fullmatch(r"event\d+", path.name):
                continue
            try:
                props = subprocess.check_output(["udevadm", "info", "--query=property", "--name=" + str(path)],
                                                text=True, stderr=subprocess.DEVNULL, timeout=2).splitlines()
            except (OSError, subprocess.SubprocessError):
                continue
            if "ID_INPUT_TOUCHSCREEN=1" in props and "ID_INPUT_KEYBOARD=1" not in props:
                candidates.append(path)
        if len(candidates) != 1:
            return None
        fd = None
        try:
            fd = os.open(candidates[0], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            if not stat.S_ISCHR(os.fstat(fd).st_mode):
                raise ValueError("not a character device")
            try:
                return cls(fd, True, (cls.axis(fd, 53), cls.axis(fd, 54)))
            except (OSError, ValueError):
                return cls(fd, False, (cls.axis(fd, 0), cls.axis(fd, 1)))
        except (OSError, ValueError):
            if fd is not None:
                os.close(fd)
            return None

    def close(self):
        os.close(self.fd)


EVENT_MAX_AGE = 0.15    # a raw input event older than this when read was queued behind a stall: never acted on
INPUT_LEASE = 0.25      # the reader renews its lease every loop; older than this, the sender stops and sends no hold
EVIOCSCLOCKID = 0x400445A0
CLOCK_MONOTONIC = 1


def monotonic_stamps(fd):
    """Ask evdev for CLOCK_MONOTONIC event times (EVIOCSCLOCKID), so a queued event's age can be told. False: the
    device keeps CLOCK_REALTIME stamps."""
    import fcntl
    try:
        fcntl.ioctl(fd, EVIOCSCLOCKID, struct.pack("i", CLOCK_MONOTONIC))
        return True
    except OSError:
        return False


def event_age(sec, usec, mono, now_mono=None, now_wall=None):
    t = sec + usec / 1e6
    return ((time.monotonic() if now_mono is None else now_mono) if mono else
            (time.time() if now_wall is None else now_wall)) - t


class DrivePad:
    """The Deck's own controller (built_in) from evdev, D-pad presses and releases. Fail closed: a vanished pad, a
    SYN_DROPPED (the kernel lost events: what is held is unknown) or an event queued too long gives a blur (STOP; the
    keys are forgotten, so only a fresh DOWN drives again)."""

    EVENT = struct.Struct("@llHHi")

    def __init__(self):
        self.devices = {}       # path -> fd
        self.mono = {}          # fd -> monotonic stamps
        self.dropped = set()    # fds inside a SYN_DROPPED: events are skipped up to the next SYN_REPORT

    def refresh(self):
        """Rescan /dev/input. Returns a blur event for each pad that went away (none: [])."""
        out = []
        paths = {p for p in Path("/dev/input").glob("event*") if re.fullmatch(r"event\d+", p.name)}
        for path in set(self.devices) - paths:
            self.forget(path)
            out.append({"type": "blur", "why": "pad_removed"})
        for path in sorted(paths - set(self.devices)):
            import fcntl
            fd = None
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
                keys = bytearray(96)
                fcntl.ioctl(fd, 0x80604521, keys, True)      # EVIOCGBIT(EV_KEY, 96)
                if any(keys[k // 8] & (1 << (k % 8)) for k in KEYS) and built_in(fd):
                    self.mono[fd] = monotonic_stamps(fd)
                    self.devices[path], fd = fd, None
            except OSError:
                pass
            finally:
                if fd is not None:
                    os.close(fd)
        return out

    def forget(self, path):
        fd = self.devices.pop(path)
        self.mono.pop(fd, None)
        self.dropped.discard(fd)
        try:
            os.close(fd)
        except OSError:
            pass

    def fds(self):
        return list(self.devices.values())

    def read(self, ready):
        """Events for DrivePanel.handle_input: {"type": "key"|"abs", "code", "value"} or {"type": "blur", "why"}."""
        for path, fd in tuple(self.devices.items()):
            if fd not in ready:
                continue
            try:
                raw = os.read(fd, 32 * self.EVENT.size)
            except BlockingIOError:
                continue
            except OSError:
                raw = b""
            if not raw:
                self.forget(path)
                yield {"type": "blur", "why": "pad_removed"}     # the controller went away: STOP
                continue
            yield from self.events(fd, raw)

    def events(self, fd, raw, now_mono=None, now_wall=None):
        for sec, usec, kind, code, value in self.EVENT.iter_unpack(raw[:len(raw) - len(raw) % self.EVENT.size]):
            if kind == 0 and code == 3:                          # SYN_DROPPED
                self.dropped.add(fd)
                yield {"type": "blur", "why": "syn_dropped"}
                continue
            if fd in self.dropped:
                if kind == 0 and code == 0:
                    self.dropped.discard(fd)
                continue
            if kind in (1, 3) and event_age(sec, usec, self.mono.get(fd, False), now_mono, now_wall) > EVENT_MAX_AGE:
                yield {"type": "blur", "why": "stale_input"}     # queued behind a stall: the rest of it too
                return
            if kind == 1 and code in KEYS:
                yield {"type": "key", "code": code, "value": value}
            elif kind == 3 and code in (HAT_X, HAT_Y):
                yield {"type": "abs", "code": code, "value": value}

    def close(self):
        for path in tuple(self.devices):
            self.forget(path)


class HoldTracker:
    """One finger on the touchscreen as down / move / up (home_standby.TapTracker gives only finished taps). A second
    finger or SYN_DROPPED cancels. Positions are 0..1 of the device's own axes."""

    def __init__(self, mt, ranges):
        self.mt, self.ranges = mt, ranges
        self.slot, self.x, self.y = 0, None, None
        self.active, self.down_sent, self.pending, self.dropped = False, False, None, False

    def norm(self):
        return tuple(max(0.0, min(1.0, (v - lo) / (hi - lo))) for v, (lo, hi) in zip((self.x, self.y), self.ranges))

    def feed(self, kind, code, value):
        """A list of ("down", x, y) / ("move", x, y) / ("up",) / ("cancel",)."""
        if kind == 0 and code == 3:                                 # SYN_DROPPED: what we hold may be wrong
            self.dropped = True
            was, self.active, self.down_sent, self.pending = self.down_sent, False, False, None
            return [("cancel",)] if was else []
        if self.dropped:
            if kind == 0 and code == 0:
                self.dropped = False
            return []
        if self.mt and kind == 3 and code == 47:
            self.slot = value
        elif self.mt and kind == 3 and code == 57:
            if self.slot != 0:
                if value >= 0 and self.active:
                    self.pending = "cancel"                         # a second finger
            elif value >= 0:
                self.active, self.pending = True, "down"
            else:
                self.active, self.pending = False, "up"
        elif not self.mt and kind == 1 and code == 330:
            self.active, self.pending = bool(value), "down" if value else "up"
        elif kind == 3 and (not self.mt or self.slot == 0):
            if code == (53 if self.mt else 0):
                self.x = value
            elif code == (54 if self.mt else 1):
                self.y = value
            if self.down_sent and self.pending is None:
                self.pending = "move"
        if not (kind == 0 and code == 0):
            return []
        what, self.pending = self.pending, None
        if what == "down" and self.x is not None and self.y is not None:
            self.down_sent = True
            return [("down", *self.norm())]
        if what == "move" and self.down_sent:
            return [("move", *self.norm())]
        if what in ("up", "cancel") and self.down_sent:
            self.down_sent = False
            if what == "cancel":
                self.active = False
            return [(what,)]
        return []


def screen_map():
    """Touch (0..1 of the panel's axes) to Home's 1280x800 frame, as home_standby maps a tap."""
    transform = touch_transform()
    try:
        w, h = (int(v) for v in Path("/sys/class/graphics/fb0/virtual_size").read_text().strip().split(","))
    except (OSError, ValueError):
        w, h = 800, 1280                # the Deck's panel, natively portrait
    rotated = w < h
    return lambda x, y: reference_point(x, y, w, h, rotated, transform)


class InputThread:
    """The Deck's own controller and touchscreen, read directly (down AND up), fed to the panel while it is open.

    Its liveness is a lease on the panel's sender (Controller.lease "input"): renewed on every loop, revoked when the
    thread ends for any reason. The sender checks it before every hold, so a reader that freezes or dies after a DOWN
    stops the car and nothing moves until it reads again and a fresh DOWN comes."""

    def __init__(self, panel, touch_map=None):
        self.panel, self.touch_map = panel, touch_map
        self.pad, self.touch, self.tracker = None, None, None
        self.touch_mono = False
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self.run, name="tinyrover-drive-input", daemon=True)

    def start(self):
        self.panel.controller.lease("input", INPUT_LEASE)
        self.thread.start()

    def renew(self):
        self.panel.controller.renew("input")

    def fail(self, why):
        self.panel.handle_input({"type": "blur", "why": why})

    def open_touch(self):
        try:
            touch = Touch.open()
        except Exception:       # noqa: BLE001 - no touchscreen: the D-pad still drives
            return
        if touch is None:
            return
        try:
            self.touch_map = self.touch_map or screen_map()
        except Exception:       # noqa: BLE001
            touch.close()
            return
        self.touch, self.tracker = touch, HoldTracker(touch.mt, touch.ranges)
        self.touch_mono = monotonic_stamps(touch.fd)

    def run(self):
        import select
        try:
            self.pad = DrivePad()
            self.open_touch()
            last_scan = 0.0
            while not self.stopped.is_set():
                self.renew()
                now = time.monotonic()
                if now - last_scan >= 1.0:
                    last_scan = now
                    for event in self.pad.refresh():
                        self.panel.handle_input(event)
                fds = self.pad.fds() + ([self.touch.fd] if self.touch else [])
                ready = set(select.select(fds, [], [], 0.02)[0]) if fds else set()
                if not fds:
                    self.stopped.wait(0.02)
                for event in self.pad.read(ready):
                    self.panel.handle_input(event)
                if self.touch and self.touch.fd in ready:
                    self.read_touch()
        except Exception:       # noqa: BLE001 - any reader fault: fail closed
            self.fail("input_error")
        finally:
            self.panel.controller.revoke("input")       # the sender sends no hold from now on
            self.fail("input_exit")
            if self.pad is not None:
                self.pad.close()
            if self.touch:
                self.touch.close()

    def read_touch(self):
        try:
            raw = os.read(self.touch.fd, DrivePad.EVENT.size * 64)
        except BlockingIOError:
            return
        except OSError:
            raw = b""
        if not raw:
            self.fail("touch_removed")
            self.touch.close()
            self.touch = None
            return
        self.touch_events(raw)

    def touch_events(self, raw, now_mono=None, now_wall=None):
        for sec, usec, kind, code, value in DrivePad.EVENT.iter_unpack(raw[:len(raw) - len(raw) % DrivePad.EVENT.size]):
            if kind == 0 and code == 3:
                self.tracker.feed(kind, code, value)
                self.fail("syn_dropped")
                continue
            if kind in (1, 3) and event_age(sec, usec, self.touch_mono, now_mono, now_wall) > EVENT_MAX_AGE:
                self.tracker.feed(0, 3, 0)                       # forget the finger, as after SYN_DROPPED
                self.fail("stale_input")
                return
            for what, *xy in self.tracker.feed(kind, code, value):
                if xy:
                    x, y = self.touch_map(*xy)
                    self.panel.handle_input({"type": "touch_" + what, "x": int(x), "y": int(y)})
                else:
                    self.panel.handle_input({"type": "touch_" + what})

    def stop(self):
        self.stopped.set()
        if self.thread.is_alive():
            self.thread.join(1.0)
