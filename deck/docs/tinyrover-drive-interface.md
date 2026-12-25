# TinyRover manual drive: the Home interface of `tinyrover_drive_panel`

Owner requirements 2 and 3 (via Codex, 2026-12-24): drive the rover by hand from the Deck with a live
preview, and record what the human drove as training data. Development only: nothing here is deployed.

The Drive / Observe / Learn entries are added by another change. They import the panel lazily:

```python
import tinyrover_drive_panel as drive        # stdlib only, safe to import in every build
panel = drive.open(home, talk_busy=lambda: talk.active, preview=None)
```

## API (all calls from Home's UI thread; the sender runs in its own thread)

| Call | What it does |
|---|---|
| `drive.available()` | `(True, None)` only in the manual-drive build (`tinyrover_drive_build.MANUAL_DRIVE`), else `(False, "manual_drive_off")`. Use it to grey out the Drive entry. |
| `drive.open(home, *, talk_busy=None, preview=None, console=None, mono=time.monotonic)` | Returns a `DrivePanel`. Starts the sender thread only in the manual build. `talk_busy()` → True means Talk owns the Deck: the panel stops at once and refuses presses. `preview` is optional: a callable that returns `tinyrover_live.read(...)`-shaped dicts (`{"meta", "pixels", "age"}`); by default the panel reads `tinyrover_live.live_dir()` and touches its WATCH file (starting the live worker is the caller's job, as on the Learn page). `console` is for tests. |
| `panel.poll(now)` | True when the screen must be drawn again. Cheap; does no I/O. Call every UI tick. |
| `panel.draw(put, fill, say, width_of, c)` | Draws the page with the same callbacks `learn_panel.render` gets (`say` may return the key itself; the panel carries its own zh/en strings via `drive.STRINGS`). |
| `panel.controls()` | `((box, ("drive", name)), ...)` for Home's hit test and gamepad focus; boxes are `(x, y, w, h)` in Home's 1280x800 frame. |
| `panel.handle_input(event)` | One input event, a dict (below). Returns True when the panel used it. |
| `panel.close(reason="exit")` | Page exit: STOP is sent, the sender thread ends. Idempotent. |

### Events for `handle_input`

| `event["type"]` | Fields | Meaning |
|---|---|---|
| `"touch_down"` | `x`, `y` | A finger lands. On a direction cell it starts that direction. |
| `"touch_move"` | `x`, `y` | The finger moved. Leaving the cell it started on is a release (STOP). |
| `"touch_up"` | `x`, `y` (optional) | Finger lifted: STOP at once. |
| `"touch_cancel"` | | The touch was cancelled by the system: STOP. |
| `"key"` | `code`, `value` (raw evdev EV_KEY: 1 down, 0 up, 2 repeat) | D-pad / arrow keys, see below. |
| `"abs"` | `code`, `value` (raw evdev EV_ABS, ABS_HAT0X=16 / ABS_HAT0Y=17) | Hat D-pad. |
| `"blur"` | | Home lost focus / the window is hidden: STOP. |
| `"talk"` | | Talk takes over (wake word, mic tap): STOP; presses are refused while `talk_busy()` is true. |
| `"cancel"` | | Back / B / Escape: STOP (the caller then usually calls `close`). |

**Input bridge (`tinyrover_drive_input`, an overlay member).** Home reports a tap only once the finger is lifted
and `talk_keyboard.KeyboardReader` reports presses only, so neither can drive. In the manual-drive build the panel
therefore reads the Deck's own touchscreen (the device and axis ranges Home uses, mapped to Home's 1280x800 frame
the way `home_standby.reference_point` and `touch_transform` map a tap) and the built-in controller (`DrivePad`)
itself, on its own thread (`InputThread`), while it is open: down/move/up go straight to `handle_input`. The bridge
is stdlib only and self-contained (those Home rules are copied, not imported), so the overlay carries all of it.
A caller that already has down/up events may pass `read_input=False` and feed `handle_input`; `touch_map=` replaces
the default touch mapping. Talk's own readers are untouched (evdev allows several readers; nothing is grabbed).

The preview: the manual build's station keeps `--no-remote-drive` and `/state` keeps `drive=false`, so the Learn page's
live worker (`tinyrover_live.Starter`, gated by `tinyrover_shadow_order.ShadowDiag.reason`) starts unchanged in it;
no gate is weakened. On a host without `os.getuid` (tests on Windows) the default preview is None.

Raw evdev, for a caller that feeds events itself:
`drive.DrivePad` (from `tinyrover_drive_input`) is a small reader for the Deck's own controller that keeps releases:
`pad = drive.DrivePad(); pad.refresh(); fds = pad.fds(); for ev in pad.read(ready): panel.handle_input(ev)`.
It accepts, from the built-in controller only (input id USB 28DE:1205, as `talk_keyboard.built_in`):

- lizard mode (no Steam client): the D-pad arrives as `KEY_UP 103`, `KEY_DOWN 108`, `KEY_LEFT 105`, `KEY_RIGHT 106` on the
  hid-steam keyboard node; the right trackpad is a mouse and is ignored;
- gamepad mode: `BTN_DPAD_UP 544`, `BTN_DPAD_DOWN 545`, `BTN_DPAD_LEFT 546`, `BTN_DPAD_RIGHT 547`, or ABS_HAT0X/Y.

Diagonals are two directions held together (UP+LEFT = FL, UP+RIGHT = FR, DOWN+LEFT = BL, DOWN+RIGHT = BR).
Opposite directions together (UP+DOWN, LEFT+RIGHT) mean STOP.

## The rules the panel keeps

- Motion starts only on a *down* event (touch down on a cell, a D-pad key going down). Any *up* event STOPs at once.
- **No auto resume.** After any stop, of any cause, nothing moves until the next down event. A key still held
  after a stop does not restart the rover.
- Changing direction (adding a second key for a diagonal) releases the old gesture and starts a new one with a new
  token. The CoreS3 needs about 200 ms of cool-down between gestures: a press inside it is refused (`cooling` or
  `busy`), the page shows "busy, press again", and nothing starts later by itself (Codex 12-24 rule 5).
- STOP is sent on: release, touch cancel, blur, page exit (`close`), Talk, a stale or missing frame, a dropped
  console/link, a stalled sender (more than `STALL_S` since the last hold), a refused hold (any Deck-side safety
  check), a session or arm change.
- Fail closed (Codex 12-24 review of 50d5001). Each of these STOPs, sends no further hold, and forgets the keys
  still down, so only a fresh DOWN drives again:
  - `syn_dropped`: the kernel dropped input events (SYN_DROPPED on the pad or the touchscreen).
  - `pad_removed`, `touch_removed`: the device went away, found by a read or by the 1 s rescan.
  - `stale_input`: a raw event more than `EVENT_MAX_AGE` (150 ms) old when read, judged on its evdev time stamp
    (CLOCK_MONOTONIC through EVIOCSCLOCKID, else the wall clock). It was queued behind a stall, so it and the rest
    of its batch are dropped.
  - `input_error`, `input_exit`: the reader raised, or ended for any reason. Its `finally` revokes the lease.
  - `input_stale`: the reader's liveness lease (`INPUT_LEASE`, 250 ms) was not renewed. The reader renews it on
    every loop; a reader frozen after a DOWN stops the car within the lease.
  - `ui_stale`: Home's UI loop stopped calling `poll` for `UI_LEASE` (500 ms).
  - `preview_stale`: no live, fresh picture for `PREVIEW_LEASE` (600 ms). Live means the worker's record says
    `live`, is younger than 600 ms, and its frame was younger than 400 ms. No hold is ever sent while driving
    blind. The lease starts stale, so a press before the first live picture is refused.
  The sender checks every lease before every begin and every hold.
- Cold open: when no preview is given, the page starts the live worker itself through the read-only Observe
  reader (`tinyrover_observe.ObservePanel.show`, with its Starter gates) and stops it on `close`.
- Keep-alive: while a direction is held the sender posts one `hold` every `HOLD_EVERY` (50 ms), each carrying its own
  creation time. The station refuses a hold older than 100 ms and ends a gesture that gets no hold for 150 ms; the
  CoreS3 releases on its own after 200 ms without a hold.

## Build

`tinyrover_drive_build.MANUAL_DRIVE` is `False` in the repository. Only
`build_tinyrover_overlay.py ... --manual-drive` packs it as `True`. In the default build the panel draws an
explanation, its sender never starts, and the station keeps `--no-remote-drive` with no manual flag, so every
`/bench` request is refused (403). See docs/tinyrover-manual-drive.md for the station protocol, the capture
format and the tests.
