"""Drive the rover by hand from the Deck: live preview, touch and D-pad hold, STOP on every release.

Owner requirement 2 (via Codex, 2026-12-24). Interface for Home: docs/tinyrover-drive-interface.md. Station and
CoreS3 protocol, capture and tests: docs/tinyrover-manual-drive.md.

Three parts, stdlib only:

- Controller: the input state machine and the sender. Motion starts only on a down event; any up event, and every
  stop trigger (cancel, blur, exit, Talk, stale frame, dropped console or link, stalled sender, refused hold, session
  or arm change), ends the gesture at once: `release` to the station, then `/input?a=STOP`. There is no auto resume:
  after a stop nothing moves until the next down event. While a direction is held the sender posts one `hold` every
  HOLD_EVERY; a hold that would leave later than STALL_S after the previous one is never sent (the gesture is
  stopped instead), so a hold queued behind lag is dropped, not replayed. Each hold carries the time it was made; the
  station refuses one older than 100 ms. The station checks fresh range, IMU and frame on every hold (the CoreS3's
  WEB_BENCH hold has no range check of its own) and ends a gesture that gets no hold for 150 ms; the CoreS3 releases
  after 200 ms.
- DrivePad: the Deck's own controller from evdev, presses AND releases (talk_keyboard reports presses only).
- DrivePanel: what Home draws and feeds (open / poll / draw / controls / handle_input / close).

Only the manual-drive build (tinyrover_drive_build.MANUAL_DRIVE, packed by build_tinyrover_overlay --manual-drive)
starts the sender. In the default build the panel only explains that driving is off, and the station refuses /bench.
"""
import os
from pathlib import Path
import re
import struct
import threading
import time
import uuid

HOLD_EVERY = 0.05       # one hold this often while a direction is held (the CoreS3 lets a hold live 200 ms)
STALL_S = 0.15          # a hold later than this after the previous one is never sent: the gesture stops
BEGIN_WINDOW = 0.5      # a held press waits at most this long for the car to be ready (WEB_BENCH, the arm after the
                        # last STOP: about 100-300 ms), then is dropped; each hold itself must still be < 100 ms old
STATE_EVERY = 0.1       # /state is read this often while the page is open
STATE_STALE = 0.3       # no good /state for this long: the link counts as dropped (the station checks each hold)
REQUEST_TIMEOUT = 0.12  # one console request; a slower answer is a stall
TICK = 0.01
UI_LEASE = 0.5          # Home's UI loop (poll) renews this; a frozen page stops the car and sends no hold
PREVIEW_LEASE = 0.6     # renewed only while the preview is live and fresh: no hold while driving blind
PREVIEW_AGE = 0.6       # the live record must be younger than this (s) ...
PREVIEW_FRAME_MS = 400  # ... and its picture younger than this when the worker judged it
SETTLE = 0.03           # a press begins once it has not changed for this long (two keys of a diagonal: one gesture)

from tinyrover_drive_input import (DOWN, HAT_X, HAT_Y, KEYS, LEFT, RIGHT, UP,  # noqa: F401 - the API
                                   DrivePad, HoldTracker, InputThread, screen_map)
ACTIONS = {frozenset({UP}): "F", frozenset({DOWN}): "B", frozenset({LEFT}): "L", frozenset({RIGHT}): "R",
           frozenset({UP, LEFT}): "FL", frozenset({UP, RIGHT}): "FR",
           frozenset({DOWN, LEFT}): "BL", frozenset({DOWN, RIGHT}): "BR"}
# Words the station's /bench answers that mean "not ready yet" for a begin: the press may wait BEGIN_WINDOW.
NOT_READY = ("link", "not_bench", "telemetry_stale", "frame_stale", "arm_changed")
# The CoreS3's 200 ms cool-down after a release (Codex 12-24 rule 5): never a delayed start; the page says busy and
# the next press is a new one.
COOLING = ("cooling", "busy", "car_busy")
QUIET_STOPS = ("released", "opposite", "not_ready", "changed", "busy")
STOP_WORDS = ("released", "cancel", "blur", "exit", "talk", "stale_frame", "link", "stalled", "refused", "changed",
              "session", "arm", "not_ready", "button", "opposite", "busy")


def action_of(directions):
    """The drive action for the D-pad directions held together, or None (nothing, or opposites: STOP)."""
    return ACTIONS.get(frozenset(directions))


def mono_ns():
    return time.monotonic_ns()      # CLOCK_MONOTONIC, the station's own clock() on the same Deck


# ---------------------------------------------------------------- the station's loopback console

class Console:
    """GET /state and POST /bench, /input?a=STOP on the station's loopback console, short timeouts, no retries."""

    def __init__(self, root):
        self.root = Path(root)

    def token(self):
        import tinyrover_station as S
        return S.read_ui_token(self.root)

    def state(self):
        import json
        import tinyrover_station as S
        token = self.token()
        if token is None:
            raise OSError("no_console_token")
        _headers, body = S.console_get("/state", token, timeout=REQUEST_TIMEOUT)
        return json.loads(body)

    def post(self, path):
        """(status, text). Never raises: (0, why) when nothing answered."""
        from urllib.error import HTTPError
        from urllib.request import Request
        import tinyrover_station as S
        token = self.token()
        if token is None:
            return 0, "no_console_token"
        request = Request(S.CONSOLE + path, data=b"", method="POST", headers={"X-Station": token})
        try:
            with S.console_open(request, REQUEST_TIMEOUT) as response:
                return response.status, response.read(200).decode("utf-8", "replace")
        except HTTPError as exc:
            return exc.code, exc.read(200).decode("utf-8", "replace")
        except OSError as exc:
            return 0, type(exc).__name__


# ---------------------------------------------------------------- the controller (input + sender)

class Controller:
    """All drive decisions. UI calls press/release/stop from any thread; step() runs on the sender thread."""

    def __init__(self, console, *, talk_busy=None, mono=time.monotonic, clock_ns=mono_ns, log=None):
        self.console, self.mono, self.clock_ns = console, mono, clock_ns
        self.talk_busy = talk_busy or (lambda: False)
        self.log = log or (lambda row: None)
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.want = None            # the action of the current press; None: nothing may move
        self.pressed_at = None      # when that press went down
        self.gesture = None         # {"token", "action", "session", "arm", "last"} once begun at the station
        self.stops = []             # gestures (or None) to end, with why, oldest first
        self.state, self.state_at = None, None
        self.state_tried = None
        self.poller = False         # True while run()'s own /state thread reads the state (holds never wait for it)
        self.leases = {}            # name -> [renewed at, bound]: input reader, UI loop, live preview (fail closed)
        self.failed = False         # a fail-closed stop: the keys still held are forgotten at the next DOWN
        self.last_stop = None       # (why, at) for the page
        self.sent = {"begin": 0, "hold": 0, "release": 0, "stop": 0, "refused": 0}

    # ---- inputs (UI thread)

    def press(self, action):
        """A down event for `action` (None: opposites, STOP). The only way anything starts."""
        now = self.mono()
        with self.lock:
            if action is None:
                self._stop("opposite")
            elif self.talk_busy():
                self._stop("talk")
            else:
                if self.gesture is not None and self.gesture["action"] != action:
                    self.stops.append((self.gesture, "changed"))
                    self.gesture = None
                self.want, self.pressed_at = action, now
        self.wake.set()

    def stop(self, why):
        """Every up event and every stop trigger. STOP goes out on the next tick (at most TICK later)."""
        with self.lock:
            self._stop(why)
        self.wake.set()

    def _stop(self, why):
        self.want, self.pressed_at = None, None
        self.stops.append((self.gesture, why))
        self.gesture = None
        self.last_stop = (why, self.mono())

    # ---- sender (one thread)

    def step(self):
        """One sender tick: STOPs first, then the state, then begin or keep-alive."""
        now = self.mono()
        with self.lock:
            stops, self.stops = self.stops, []
        for gesture, why in stops:
            self._end(gesture, why)
        if not self.poller and (self.state_tried is None or now - self.state_tried >= STATE_EVERY):
            self.state_tried = now
            self.read_state()
        with self.lock:
            if self.want is None:
                return
            why = self._fault(now)
            if why:
                self._stop(why)
                self.wake.set()
                return
            gesture, want = self.gesture, self.want
        if gesture is None:
            if now - self.pressed_at < SETTLE:
                return              # a second key of a diagonal is usually a few ms behind the first
            self._begin(want, self.mono())
        else:
            self._hold(gesture, self.mono())

    def lease(self, name, bound, fresh=True):
        """A liveness lease the sender checks before every begin and hold (Codex 12-24): stale means STOP.
        fresh=False: stale until its first renewal (the preview counts only once it has been seen live)."""
        with self.lock:
            self.leases[name] = [self.mono() if fresh else -1e18, bound]

    def renew(self, name):
        lease = self.leases.get(name)
        if lease is not None and lease[0] != float("-inf"):
            lease[0] = self.mono()

    def revoke(self, name):
        """For good: nothing may begin or hold until a new lease of that name."""
        lease = self.leases.get(name)
        if lease is not None:
            lease[0] = float("-inf")

    def _fault(self, now):
        """Why the held press must stop now, or None. Called with the lock held."""
        if self.talk_busy():
            return "talk"
        for name, (at, bound) in self.leases.items():
            if now - at >= bound:
                self.failed = True
                return name + "_stale"
        if self.state_at is None or now - self.state_at >= STATE_STALE:
            return "link" if self.gesture is not None or now - self.pressed_at >= BEGIN_WINDOW else None
        frame = self.state["frame"]
        if self.state.get("camera") != "live" or frame.get("type") == "frame" and frame.get("fresh") != "fresh":
            return "stale_frame" if self.gesture is not None or now - self.pressed_at >= BEGIN_WINDOW else None
        if self.gesture is not None:
            if str(frame.get("session")) != self.gesture["session"]:
                return "session"
            if str(frame.get("arm")) != self.gesture["arm"]:
                return "arm"
        return None

    def _begin(self, action, now):
        if now - self.pressed_at >= BEGIN_WINDOW:
            with self.lock:
                if self.want == action:
                    self._stop("not_ready")
            return
        frame = (self.state or {}).get("frame") or {}
        if frame.get("mode") != "WEB_BENCH":
            return                                  # not ready yet: wait inside BEGIN_WINDOW
        gesture = {"token": str(uuid.uuid4()), "action": action, "session": str(frame.get("session")),
                   "arm": str(frame.get("arm")), "last": None}
        status, text = self._post(self._query("begin", gesture, a=action), "begin")
        if status != 200:
            if text.strip() in NOT_READY:
                return                              # the next tick tries again, still inside the window
            if text.strip() in COOLING:
                with self.lock:
                    if self.want == action:
                        self._stop("busy")
                self.wake.set()
                return
            with self.lock:
                if self.want == action:
                    self.sent["refused"] += 1
                    self._stop("refused:" + _word(text))
            self.wake.set()
            return
        with self.lock:
            if self.want != action or self.gesture is not None:
                self.stops.append((gesture, "released"))     # released while the begin was on its way
                self.wake.set()
                return
            self.gesture = gesture
        self._hold(gesture, self.mono())

    def _hold(self, gesture, now):
        last = gesture["last"]
        if last is not None and now - last < HOLD_EVERY:
            return
        if last is not None and now - last >= STALL_S:
            with self.lock:
                if self.gesture is gesture:
                    self._stop("stalled")
            self.wake.set()
            return
        status, text = self._post(self._query("hold", gesture), "hold")
        with self.lock:
            if self.gesture is not gesture:
                return
            if status == 200:
                gesture["last"] = now
            elif text.strip() in COOLING:
                self._stop("busy")              # the car answered busy: shown, a new press needed, never a late start
            else:
                self.sent["refused"] += 1
                self._stop("refused:" + _word(text))
        self.wake.set()

    def _end(self, gesture, why):
        """A gesture's release: the station sends REL and STOP to the car. When the release got no answer, and for
        every stop without a gesture except a plain key or finger release (nothing of ours is moving then, and an
        extra STOP would only make the next press wait for a new arm), a plain STOP."""
        if gesture is not None:
            status, _text = self._post(f"/bench?op=release&token={gesture['token']}&why={_word(why)}", "release")
            if status == 200:
                return
        elif why in QUIET_STOPS:
            return
        self._post("/input?a=STOP", "stop")

    def _query(self, op, gesture, **extra):
        parts = [f"op={op}", f"token={gesture['token']}", f"session={gesture['session']}", f"arm={gesture['arm']}",
                 *(f"{k}={v}" for k, v in extra.items()), f"t={self.clock_ns()}"]
        return "/bench?" + "&".join(parts)

    def _post(self, path, kind):
        self.sent[kind] += 1
        status, text = self.console.post(path)
        self.log({"kind": kind, "status": status, "text": _word(text), "at": self.mono()})
        return status, text

    def read_state(self):
        try:
            state = self.console.state()
        except (OSError, ValueError):
            return
        if isinstance(state, dict) and isinstance(state.get("frame"), dict):
            with self.lock:
                self.state, self.state_at = state, self.mono()

    def poll_state(self, stopped):
        """run()'s /state reader, on its own thread: a slow /state never delays a hold."""
        while not stopped.wait(STATE_EVERY):
            self.read_state()

    def holding(self):
        with self.lock:
            return self.gesture["action"] if self.gesture else None

    def run(self, stopped):
        """The sender thread: tick until `stopped` is set; a last STOP on the way out."""
        self.read_state()
        self.poller = True
        threading.Thread(target=self.poll_state, args=(stopped,), name="tinyrover-drive-state", daemon=True).start()
        while not stopped.is_set():
            self.wake.wait(TICK)
            self.wake.clear()
            try:
                self.step()
            except Exception:       # noqa: BLE001 - a sender bug must stop the car, not the thread silently
                with self.lock:
                    self._stop("stalled")
        with self.lock:
            if self.gesture is not None or self.want is not None:
                self._stop("exit")
            else:
                self.stops.append((None, "exit"))
        with self.lock:
            stops, self.stops = self.stops, []
        for gesture, why in stops:
            self._end(gesture, why)


def _word(text):
    return re.sub(r"[^a-z_]", "", str(text).strip().lower())[:24] or "none"


# ---------------------------------------------------------------- input: D-pad and touch

class Inputs:
    """Raw events to Controller calls: which directions are held, and the touch's cell."""

    def __init__(self, controller):
        self.controller = controller
        self.keys = {}          # (source, code) -> direction
        self.touch = None       # the action the finger started on

    def directions(self):
        return set(self.keys.values())

    def key(self, code, value, source="key"):
        direction = KEYS.get(code)
        if direction is None or value == 2:     # unknown, or autorepeat: the key is simply still held
            return direction is not None
        if value == 1:
            if self.controller.failed:          # after a fail-closed stop only this fresh DOWN counts
                self.controller.failed = False
                self.keys.clear()
            self.keys[(source, code)] = direction
            self.controller.press(action_of(self.directions()))
        else:
            self.keys.pop((source, code), None)
            self.controller.stop("released")
        return True

    def hat(self, code, value):
        if code not in (HAT_X, HAT_Y):
            return False
        negative, positive = (LEFT, RIGHT) if code == HAT_X else (UP, DOWN)
        had = self.keys.pop(("hat", code), None)
        if value == 0:
            if had is not None:
                self.controller.stop("released")
            return True
        self.keys[("hat", code)] = negative if value < 0 else positive
        if had is not None and had != self.keys[("hat", code)]:
            self.controller.stop("released")     # rocked straight across: a release first, then the new press
        self.controller.press(action_of(self.directions()))
        return True

    def touch_down(self, action):
        self.touch = action
        if action == "STOP":
            self.controller.stop("button")
        else:
            self.controller.press(action)

    def touch_move(self, action):
        if self.touch is not None and action != self.touch:
            self.touch = None
            self.controller.stop("released")

    def touch_up(self):
        self.touch = None
        self.controller.stop("released")

    def clear(self, why):
        self.keys.clear()
        self.touch = None
        self.controller.stop(why)


# ---------------------------------------------------------------- the page

PAGE = (64, 222, 1152, 552)
CLOSE = (1032, 164, 184, 48)
PIC, SCALE = (80, 284), 3                 # the 160x120 live thumbnail drawn 480x360 (tinyrover_live)
PAD_X, PAD_Y, CELL = 640, 284, 120
GRID = (("FL", "F", "FR"), ("L", "STOP", "R"), ("BL", "B", "BR"))
STRINGS = {
    "drive_title": {"zh": "手动驾驶", "en": "Drive by hand"},
    "drive_off": {"zh": "这个版本不能手动驾驶", "en": "Manual drive is off in this build"},
    "drive_hint": {"zh": "按住方向键或格子行驶，松开立即停车", "en": "Hold a direction to drive; let go to stop"},
    "drive_moving": {"zh": "行驶中", "en": "Driving"},
    "drive_ready": {"zh": "已停车，按下方向开始", "en": "Stopped. Press a direction"},
    "drive_stopped": {"zh": "已停车：", "en": "Stopped: "},
    "drive_busy": {"zh": "小车正在停稳，请再按一次", "en": "Busy: the car is settling, press again"},
    "drive_no_picture": {"zh": "没有画面", "en": "No picture"},
    "drive_close": {"zh": "返回", "en": "Back"},
}


def available():
    """(True, None) only in the manual-drive build."""
    try:
        import tinyrover_drive_build as B
    except ImportError:
        return False, "manual_drive_off"
    return (True, None) if B.MANUAL_DRIVE is True and B.MODEL_DRIVE is False else (False, "manual_drive_off")


def cell_at(x, y):
    """The GRID action under (x, y), or None."""
    col, row = (x - PAD_X) // CELL, (y - PAD_Y) // CELL
    if 0 <= col < 3 and 0 <= row < 3 and x >= PAD_X and y >= PAD_Y:
        return GRID[row][col]
    return None


class DrivePanel:
    def __init__(self, home, *, talk_busy=None, preview=None, console=None, mono=time.monotonic, start=True,
                 read_input=None, touch_map=None):
        self.home, self.mono = home, mono
        self.enabled, self.why_off = available()
        self.preview = preview
        self.picture = None
        self.picture_at = None
        self.controller = None
        self.inputs = None
        self.stopped = threading.Event()
        self.thread = None
        self.reader = None
        self.shown = None
        if not self.enabled:
            return
        if console is None:
            import tinyrover_service as T
            console = Console(T.store(Path(home)))
        self.controller = Controller(console, talk_busy=talk_busy, mono=mono)
        self.inputs = Inputs(self.controller)
        self.feeder = None
        if start:
            # No hold while the page is frozen or the picture is not live and fresh (Codex 12-24): both leases are
            # checked by the sender before every hold. A cold open with no preview starts the live worker itself,
            # through the read-only Observe reader (its Starter gates), as the 小车 page does.
            self.controller.lease("ui", UI_LEASE)
            self.controller.lease("preview", PREVIEW_LEASE, fresh=False)
            if self.preview is None:
                self.preview = self.cold_preview(home)
            self.thread = threading.Thread(target=self.controller.run, args=(self.stopped,), name="tinyrover-drive",
                                           daemon=True)
            self.thread.start()
        # Home reports a tap only once the finger is lifted, so the panel reads the Deck's own touchscreen and
        # controller itself while it is open (read_input=False: the caller feeds handle_input instead).
        if (start if read_input is None else read_input) and hasattr(os, "getuid"):
            self.reader = InputThread(self, touch_map)
            self.reader.start()

    def cold_preview(self, home):
        try:
            import tinyrover_observe
            self.feeder = tinyrover_observe.ObservePanel(home, log=lambda text: print(
                text.replace("OBSERVE", "DRIVE_PREVIEW"), flush=True))
            self.feeder.show()
        except Exception:       # noqa: BLE001 - no live picture: the preview lease never renews, nothing moves
            self.feeder = None
            return None
        feeder = self.feeder
        return lambda: feeder.live or {"missing": True}

    def poll(self, now):
        if self.enabled:
            self.controller.renew("ui")
        if self.enabled and self.controller.talk_busy() and self.controller.want is not None:
            self.inputs.clear("talk")
        if self.preview is not None and (self.picture_at is None or now - self.picture_at >= 0.1):
            self.picture_at = now
            try:
                self.picture = self.preview()
            except Exception:       # noqa: BLE001 - a preview fault shows "no picture", never stops Home
                self.picture = None
            if self.enabled and preview_live(self.picture):
                self.controller.renew("preview")
        key = (self.enabled and (self.controller.holding(), self.controller.last_stop),
               self.picture and (self.picture.get("meta") or {}).get("seq"))
        changed, self.shown = key != self.shown, key
        return changed

    def controls(self):
        cells = tuple(((PAD_X + c * CELL, PAD_Y + r * CELL, CELL - 8, CELL - 8), ("drive", GRID[r][c]))
                      for r in range(3) for c in range(3)) if self.enabled else ()
        return ((CLOSE, ("drive", "close")), *cells)

    def handle_input(self, event):
        kind = event.get("type")
        if kind == "cancel" or kind == "talk" or kind == "blur" or kind == "touch_cancel":
            if self.enabled:
                self.inputs.clear(_word(event.get("why") or {"touch_cancel": "cancel"}.get(kind, kind)))
            return True
        if not self.enabled:
            return kind in ("touch_down", "touch_move", "touch_up", "key", "abs")
        if kind == "key":
            return self.inputs.key(int(event["code"]), int(event["value"]))
        if kind == "abs":
            return self.inputs.hat(int(event["code"]), int(event["value"]))
        if kind == "touch_down":
            action = cell_at(event["x"], event["y"])
            if action is None:
                return False
            self.inputs.touch_down(action)
            return True
        if kind == "touch_move":
            if self.inputs.touch is None:
                return False
            self.inputs.touch_move(cell_at(event["x"], event["y"]))
            return True
        if kind == "touch_up":
            if self.inputs.touch is None:
                return False
            self.inputs.touch_up()
            return True
        return False

    def close(self, reason="exit"):
        if self.enabled and self.feeder is not None:
            try:
                self.feeder.leave()
            except Exception:       # noqa: BLE001
                pass
        if self.enabled and not self.stopped.is_set():
            self.inputs.clear(reason)
            if self.reader is not None:
                self.reader.stop()
            self.inputs.clear(reason)
            self.stopped.set()
            self.controller.wake.set()
            if self.thread is not None:
                self.thread.join(1.0)

    # ---- drawing

    def draw(self, put, fill, say, width_of, c):
        text = lambda key: _say(say, key)
        put(80, 240, text("drive_title"), 16, c["muted"], 80)
        put(CLOSE[0] + 16, CLOSE[1] + 12, text("drive_close"), 16, c["ink"], 20)
        if not self.enabled:
            put(80, 284, text("drive_off"), 28, c["red"], 40)
            return
        self.draw_picture(put, fill, text, c)
        holding = self.controller.holding()
        for r in range(3):
            for col in range(3):
                action = GRID[r][col]
                box = (PAD_X + col * CELL, PAD_Y + r * CELL, CELL - 8, CELL - 8)
                fill(*box, c["green"] if action == holding else c["red"] if action == "STOP" else c["soft"])
                put(box[0] + 36, box[1] + 40, action, 28, c["ink"], 6)
        if holding:
            line = text("drive_moving") + " " + holding
        elif self.controller.last_stop and self.controller.last_stop[0] == "busy":
            line = text("drive_busy")
        elif self.controller.last_stop:
            line = text("drive_stopped") + self.controller.last_stop[0]
        else:
            line = text("drive_ready")
        put(80, 668, line, 28, c["green"] if holding else c["ink"], 60)
        put(80, 712, text("drive_hint"), 16, c["muted"], 80)

    def draw_picture(self, put, fill, text, c):
        live = self.picture or {}
        meta, pixels = live.get("meta") or {}, live.get("pixels")
        w, h = meta.get("w") or 160, meta.get("h") or 120
        if not pixels or live.get("age") is None or live["age"] >= 2:
            fill(PIC[0], PIC[1], w * SCALE, h * SCALE, c["soft"])
            put(PIC[0] + 20, PIC[1] + 20, text("drive_no_picture"), 16, c["muted"], 40)
            return
        import learn_panel
        for x, y, n, v in learn_panel.picture_runs(pixels, w, h, 8):
            fill(PIC[0] + x * SCALE, PIC[1] + y * SCALE, n * SCALE, SCALE, bytes((v, v, v, 0)))


def _say(say, key):
    try:
        got = say(key)
    except Exception:       # noqa: BLE001
        got = key
    return STRINGS.get(key, {}).get("en", key) if got == key or not got else got


def preview_live(picture):
    """True only for a live, fresh picture: the worker says live, its record is young and so was the frame."""
    if not isinstance(picture, dict) or picture.get("missing") or picture.get("loading"):
        return False
    meta = picture.get("meta") or {}
    age = picture.get("age")
    frame_ms = meta.get("frame_age_ms")
    return (meta.get("status") == "live" and not meta.get("ended") and isinstance(age, (int, float))
            and 0 <= age < PREVIEW_AGE and isinstance(frame_ms, (int, float)) and frame_ms < PREVIEW_FRAME_MS)


def default_preview():
    """tinyrover_live's frame record (the Learn page's live worker must run; the caller starts it)."""
    import tinyrover_live
    if not hasattr(os, "getuid"):       # not a Linux Deck (tests on Windows): no live record to read
        return None
    folder = tinyrover_live.live_dir()

    def read():
        tinyrover_live.touch(folder)
        return tinyrover_live.read(folder)
    return read


def open(home, *, talk_busy=None, preview=None, console=None, mono=time.monotonic, read_input=None,  # noqa: A001
         touch_map=None):
    """A DrivePanel; its sender runs only in the manual-drive build."""
    try:
        import home_theme
        home_theme.STRINGS.update(STRINGS)
    except ImportError:
        pass
    return DrivePanel(home, talk_busy=talk_busy, preview=preview, console=console, mono=mono,
                      read_input=read_input, touch_map=touch_map)


def _safe_preview():
    try:
        return default_preview()
    except ImportError:
        return None
