# TinyRover manual drive and human-drive capture (Deck side)

Owner requirements 2 and 3 via Codex, 2026-12-24. Development only: built and tested in the VM against a loopback
fake CoreS3. Nothing here is deployed, signed for production or flashed. Home interface:
[tinyrover-drive-interface.md](tinyrover-drive-interface.md).

## 1. The separate opt-in build

| | Default build (every package today) | Manual-drive build |
|---|---|---|
| How it is made | `build_tinyrover_overlay.py ...` | the same plus `--manual-drive` |
| `tinyrover_drive_build.MANUAL_DRIVE` | `False` (the repository copy) | `True`: the builder rewrites this one member, refusing if the source is not the default |
| `tinyrover/manual-drive.patch` | not packed, never read | packed; `tinyrover_service.load_pins` appends it after `deck-native.patch`, so the snapshot has its own ID |
| Station argv | `... --no-remote-drive --split bench --group bench` (unchanged) | the same plus `--manual-hold` |
| `/bench` on the console | 403 (deck-native.patch, unchanged) | `manual_input`: begin / hold / release, every hold checked |
| `/input` MOVE, AUTO, directions | 403 (`--no-remote-drive`) | 403, unchanged |
| Drive page | explains that driving is off; no sender thread, no input reader | live preview, touch and D-pad hold |
| Human-drive capture and intake | off; the drive store is ignored | `state/drive/`, added to the training view |

`MODEL_DRIVE = False` in every build. The station refuses `--manual-hold` without `--no-remote-drive`, with
`--allow-drive`, `--shadow` or `--teacher`; a round outside the bench split refuses every hold. No setting, op or file turns manual drive on
at run time. `deck-native.patch` and the pins Home ships are byte-for-byte unchanged, so default overlays keep building
against the installed Home.

Shipping note: a manual-drive overlay needs the pinned Home's `deck-native.patch` (unchanged) plus its own
`manual-drive.patch`; its station snapshot is extracted fresh (a new snapshot ID).

## 2. Protocol used (CoreS3 codex/cores3-link-recovery 25ab6d7, Gate.h and Link.h)

Signed binary WebSocket frames on `ws://<deck>:8765/rover`: `HMAC-SHA256(key, body) + body`, body
`"<session> <serial> <op> <seq> <arm> <action> 120 280"`. The Deck uses only these ops for manual drive:

| Op | Firmware | Deck use |
|---|---|---|
| `HB` | every 90 ms; `beat()` moves LOCK to WEB_BENCH (new gesture count) | unchanged |
| `HOLD seq=gesture arm=arm action` | `holdWeb`: `accepted` starts the hold (`beginHold`, `id = ++number`), `holding` keeps it alive, `busy` during the 200 ms cool-down, `stale` for a gesture that is not newer, `locked` for a wrong arm; **no range or IMU check** | one HOLD per hold request from the panel, only after the Deck's checks pass |
| `REL seq=gesture arm=arm` | `releaseWeb`: ends the hold (`why=released`) | on every end of a gesture |
| `STOP` | `stop()`: release, mode LOCK, `arm++` | right after every REL, so no later hold of that gesture or arm can be accepted |

The CoreS3 itself releases a WEB_BENCH hold that gets no HOLD for 200 ms (`hold_timeout`) and stops on a link
timeout (300 ms without HB). Frames come at about 10 per second with the gate's state at send time.

### What the station adds (manual-drive.patch, `station.py --manual-hold`)

- `POST /bench?op=begin&a=<F|B|L|R|FL|FR|BL|BR>&token=<uuid4>&session&arm&t=<CLOCK_MONOTONIC ns>`: records a new
  gesture (`gesture = ++bench_gesture`) after the checks below. It sends nothing. The firmware rule is that begin
  sends nothing until the first hold.
- `op=hold&token&session&arm&t`: the checks, then one `HOLD`. `op=release&token&why`: `REL` + `STOP`.
- Checks on every begin and hold. Each failure ends the gesture with REL + STOP and answers 409 with the word:
  - `late`: the request was made 100 ms or more ago (queued behind lag). It is dropped, never replayed.
  - `link`: the session or arm differs, or there is no WebSocket or round.
  - `stalled`: there were 150 ms or more since the last hold. The heartbeat loop also ends such a gesture by itself.
  - `telemetry_stale`: the newest CoreS3 row arrived 300 ms or more ago (the CoreS3's own link timeout).
  - `not_bench`: the mode is not WEB_BENCH.
  - `frame_stale`: the newest frame is not fresh (the station's own 280 ms rule), has a gap, or arrived 400 ms or
    more ago (a stalled camera).
  - `arm_changed`: the arm moved since the last STOP. Begin waits for the new arm (read again each time; WEB_BENCH
    alone is never consent).
  - `cooling` (begin only): less than 220 ms since the last REL, inside the CoreS3's 200 ms cool-down. The press is
    refused, not delayed: the page says busy and the next press is a new gesture (Codex rule 5).
  - Sensor and IMU checks, from Gate.h `block()` on the CoreS3's own `ms` clock: `imu_stale`, `impact`, `tilt`,
    `front_no_echo`, `front_silent`, `front_close` (front < 350 mm or sonar < 350 mm, for F/FL/FR), `rear_no_echo`,
    `rear_silent`, `rear_close` (rear < 300 mm, for B/BL/BR), and the pinned `policy.allowed`.
- Between holds the station's own watch (every 20 ms) ends an open gesture at once on a stalled sender (150 ms), a
  quiet uplink (`telemetry_stale`, 300 ms), a camera stall (`frame_stale`) or a failed sensor check. The gesture's
  token is dead from then on, so nothing of it is relayed when the link or camera comes back; a fresh press is needed.
- An ack `stale`, `locked` or `busy` for our HOLD ends the gesture at once, with why `car_<result>`. Its next hold
  gets 409 `car_busy` (or `car_stale`, `car_locked`). The panel shows busy for `car_busy` and needs a new press, so
  a HOLD answered busy in the cool-down never turns into a late start.
- REL goes only to the session, arm and gesture that were held, only if at least one HOLD went out and the CoreS3
  accepted one (BenchHold keeps session, arm, gesture and `accepted`). STOP always goes out.
- A hold for a gesture that already ended gets 409 with the reason it ended, before any other check.
- Replay guards:
  - A token is used for one gesture only (the last 256 are remembered).
  - A released gesture's token gets 409 `ended`.
  - No gesture may begin on the arm the last STOP ended.
- `send()` refuses any non-STOP command whose source is not human, and any HOLD without `--manual-hold`, with
  `PermissionError`. This holds in both builds.
- Log rows for capture: `drive_hold` {serial, gesture, arm, action, source}, `drive_end` {gesture, why} and
  `drive_refused` {action, why[, gesture]}. The acks and frames are logged as before.

### Deck side (tinyrover_drive_panel)

- Holds go out every 50 ms (/state is read on a thread of its own, so a slow /state never delays one). A hold that would leave 150 ms or more after the previous one is not sent: the gesture
  stops (`stalled`).
- A press waits at most 500 ms for WEB_BENCH or the new arm, then is dropped (`not_ready`). A `cooling` or `busy`
  answer is never waited out: the page shows "busy, press again".
- `/state` is polled every 100 ms. If no good state arrives for 300 ms the gesture stops (`link`).
- The panel also stops on these words: `stale_frame`, `session`, `arm`, `talk`, `cancel`, `blur`, `exit`,
  `released`, `button`, `opposite`, `changed`, `refused:<word>`.
- No auto resume: motion starts only on a down event.
- The input bridge is in the panel, on its own thread while the page is open. It reads the touchscreen through the
  device Home uses and the built-in controller through evdev, both down and up, in lizard and gamepad modes.

Measured in the VM (loopback, fake CoreS3): release to the CoreS3 releasing took 2.8 to 4.6 ms (46 ms on the
Windows host).

## 3. CoreS3 gaps (for Codex; no firmware change made or needed for this Deck build)

1. **`why` in a frame is the gate's latest word when the row is sent, not why hold `id` ended.**
   - After REL + STOP, the next HB's `beat()` sets `why="ready"`. With no frame in between, the first STOP row of
     that `id` says `ready`. This happened in the VM run.
   - The Deck therefore treats only explicit fault words as a bad end.
   - Want: a per-hold end cause, for example `"end_why"` latched in `release()` next to `ended`, or the ended `id` and
     its cause in the REL and STOP ack.
2. **`active`, `id`, `start` and `end` describe the gate when the frame is sent**, up to about 100 ms after capture
   (Link.h 390–419).
   - The Deck labels by `capture_us` against `start` and `end` instead, and drops transition frames.
   - Want: the gate's `moving` and `number` sampled at `esp_camera_fb_get()` (for example `cap_active` and `cap_id`).
3. **WEB_BENCH `holdWeb` and `tick` apply no `block()`** (range, IMU, tilt, impact).
   - The Deck checks on every hold. A Deck that stops sending is still stopped by the 200 ms hold timeout.
   - Want, as defence in depth: `block(action)` in `holdWeb` and in `tick` while moving in WEB_BENCH, as REMOTE does.
4. **A direction change costs about 200 to 300 ms of standstill.** The STOP after each REL means LOCK, the next HB,
   a new arm, then 200 ms of cool-down (`busy`). This is accepted for the replay guarantee and is not a bug.
5. **`action_seq` is zeroed by `beginHold`.** It is never used; the hold is tied to `id` (Gate.number) and the ack's
   `rx_us`.

## 4. Human-drive capture (tinyrover_drive_capture)

Codex rules, 2026-12-24. A gesture counts only when every one of these holds:
- it is a human `drive_hold` whose HOLD the CoreS3 answered `accepted`;
- a row with that `id` shows the action in WEB_BENCH on the same arm;
- a later row with that `id` shows STOP, with `start` and `end` on the CoreS3 clock;
- the ack's `rx_us` agrees with `start` within 50 ms;
- the Deck ended it normally: released, changed, cancel, blur, exit, Talk, button or opposite;
- it has no `drive_refused` row;
- the CoreS3 row names no fault (link_timeout, disconnect, impact, ...).

How pictures are labelled, by `capture_us` in ms modulo 2**32:
- The hold's action when `start < capture < end`, with the frame's `id` and arm being the hold's.
- STOP when `end < capture <= end + 1000 ms`, the frame says STOP and still has the hold's `id`.
- Dropped as transition frames (Codex rule 1: strictly after start or end): `capture <= start` (taken before the
  press, even if delivered during the hold) and `capture == end`.
- Pictures that are not fresh, follow a gap, or show impact, tilt or a stale IMU are dropped.
- Then at most one picture every 300 ms per segment.

The store is `state/drive/<round>/`:
- `run.json`: the source round's manifest with `split=train`, `group=drive`, `label_class=human_drive` and
  `source_round`.
- `events.jsonl`: the round's frame rows only, with no cmd, ack or label rows.
- `labels.json`: `{seq: action}`.
- The labelled `<seq>.jpg` as hard links.
- `drive.json`: `{schema, label_class, source, labels, labels_sha, actions, dropped{why: n}}`.
- `DONE` last.

The store has its own 1000 MB cap. Above it nothing new is made and a `DECKAI_TINYROVER_DRIVE full=` line is
written.

Intake: in the manual build only, `tinyrover_pipeline.intake` first runs `collect` over the sealed rounds (DONE or
DISCONNECTED) that contain `drive_hold` rows. `survey` then adds each verified store round as a training round named
`drive-<round>`, after the tapped clips, with the same rule that each picture is used once. Drive rounds never go to
evaluation. Bench rounds stay non-training. The tapped-direction clips, `state/record.json` and Keep's classes are
unchanged.

The trainer change (`train.py` in manual-drive.patch): a manifest with `label_class == "human_drive"` is labelled
only by its `labels.json`. Its frame rows are WEB_BENCH holds, so the bench-motion guard is skipped for it alone.
All other checks stay: the hazard window and `allowed`.

## 5. Tests

The independent suite (tinyrover/fake-s3-e2e 6191beb, merged): `test_tinyrover_drive_e2e.py` with
`tinyrover_fake_s3.py` and `tinyrover_e2e_harness.py`. All of its classes run on this branch: the harness builds the
manual host with `manual-drive.patch` stacked (or `TINYROVER_MANUAL_HOST`), its reference Deck client sends `t` and
re-reads the arm, the built-in UI adapter drives the real 小车 page (`tinyrover_menu` with the real Learn, Observe and
Drive pages), and `TINYROVER_DRIVE_INTAKE=tinyrover_drive_capture:intake`. Tests that characterised the pinned
station alone now assert the manual build's fix: a press on a car reporting front_close and a stale IMU is refused,
a camera stall stops the gesture with nothing relayed afterwards, a frozen Deck is stopped by the station at 150 ms
(before the CoreS3's 200 ms), and the intake's labels are checked as a subset of the oracle's (it keeps confirmed
holds only, drops same-ms frames and thins to one picture per 300 ms). The two late-header tests use a 100 ms
uplink delay instead of 150 ms: at 150 ms the station's own 280 ms freshness rule marks many frames not fresh and
the press is refused, as Codex rule 2 asks.


- `test_tinyrover_drive_panel.py` (24 tests): directions and diagonals, opposites, touch, hat, keep-alive cadence,
  release once, no auto resume with a key still held, every stop trigger, a late hold never sent, the begin window,
  refusals, Talk, exit STOP, the touchscreen hold tracker, the default build never sending, and no model path
  (AST and source checks, station argv in both builds).
- `test_tinyrover_drive_capture.py` (18 tests): capture-time labels, ms wrap inside a hold, the late-picture
  regression at press and at STOP, confirmed human holds only, blocked or odd endings excluded, good endings, unusable
  pictures, a later hold not lending pictures, `action_seq` unused, the store, collect, cap, pipeline survey and
  intake only in the manual build, the pins and snapshot, and the builder flag.
- `test_tinyrover_drive_failsafe.py` (12 tests, Codex 12-24): SYN_DROPPED mid-hold, a stale queued event (mono
  and wall stamps), a stale touch event, a pad removed mid-hold (rescan and read), a reader frozen after DOWN
  stopping within the lease, a revoked lease never coming back, a frozen UI loop, no hold without a live preview, the
  live-picture rule, a reader exception and a normal reader exit both failing closed, and a cold Drive open starting
  the live worker and driving only once the picture is live.
- `test_tinyrover_drive_end_to_end_vm.py` (19 tests): also a busy ack ending the gesture with no late start, no REL on
  a new CoreS3 session, a silent uplink (link up, nothing back) stopping within 450 ms with no replay, and no REL for
  a gesture never held. The rest: the real station built with the Deck's own strict applier
  (`TINYROVER_SOURCE`), a fake CoreS3 with Gate.h WEB_BENCH rules whose ms clock wraps during the run, and the real
  Controller. It covers continuous hold and release latency, the four diagonals, touch, slide-off, cancel, blur,
  Talk, exit, stale frame, front_close mid-hold, refusals (rear_no_echo, front_close, imu_stale, tilt), stalled
  sender, dropped link, replay, late hold, AUTO and pulses refused, the default build refusing every `/bench`, the
  model guard in both builds, and capture end to end.

VM run: `unshare -rn` (its own loopback, because the VM already runs a station on 8787).

```
TINYROVER_SOURCE=<fec654b tree> TINYROVER_PYTHON=<venv with aiohttp numpy pillow> \
  python -m unittest test_tinyrover_drive_panel test_tinyrover_drive_capture test_tinyrover_drive_failsafe \
    test_tinyrover_drive_end_to_end_vm test_tinyrover_drive_e2e
```
