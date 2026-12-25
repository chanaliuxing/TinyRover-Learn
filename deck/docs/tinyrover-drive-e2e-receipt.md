# TinyRover Drive / Observe / Learn: end-to-end test receipt (fake CoreS3, loopback)

Independent tester, 2026-12-24. VM and loopback only: no Deck, no CoreS3, no deployment, no signing, no flashing.
Redacted: no keys, boot ids, IP addresses, frames or images. The JPEGs are synthetic grey bars made in memory.

## What runs

- `deckai-linux/tinyrover_fake_s3.py`: a loopback fake CoreS3 modelled on TinyRover-Learn
  `codex/cores3-link-recovery` 25ab6d7 (read only). Gate.h is ported line by line. Link.h's packet format and
  sender are copied: HMAC-SHA256 || body, `tag serial op seq key action ms ttl`, acks, and hello / state / frame
  headers with the JPEG after them.
- `deckai-linux/tinyrover_e2e_harness.py` runs the real pinned station: `host/station.py` at fec654b plus
  `tinyrover/deck-native.patch`, prepared from the local TinyRover-Learn clone by `git archive` + `git apply`.
  It uses `tinyrover_station.station_command`'s own argv, with two substitutions: the python, and
  `--rover-bind 127.0.0.1`. It also provides a reference Deck drive client (/bench begin, a hold every 60 ms,
  release) and a capture label oracle.
- `deckai-linux/test_tinyrover_drive_e2e.py`: the tests. In the builder VM they run inside `unshare -rn`, a private
  loopback, so the VM's own station keeps its ports. The python is the VM's test venv (aiohttp, numpy, pillow).

## Fake S3 protocol coverage

| Firmware behaviour (25ab6d7) | Modelled |
|---|---|
| WebSocket client to :8765/rover; hello v1 with epoch and session | yes |
| HMAC on every packet; tag = session; serial must grow | yes; a bad packet is counted and dropped |
| HB: beat(), LOCK -> WEB_BENCH, 300 ms link timeout | yes |
| STOP: stop(), LOCK, ++arm | yes |
| HOLD: holdWeb, WEB_BENCH only, **no range or IMU check**, gesture must grow, 200 ms hold timeout, 200 ms cool-down | yes |
| REL: releaseWeb, gesture not older, then `stale` for the same gesture | yes |
| MOVE: fireRemote, with REMOTE, the recent-frame ring, ttl and block() | yes (the Deck never uses it) |
| beginHold sets action_seq (frame) = 0 | yes |
| Header "active" / arm / id filled **when sent**, not when captured | yes |
| capture_us is the 64-bit us clock; ms / start / end / sensor at are uint32 msNow (wraps) | yes; `clock_base_us` puts the wrap inside a test |
| state packet when there is no frame for 210 ms | yes |
| Faults | camera_stall, link_stall, stale_ms, front_close, rear_no_echo, imu_stale, send_delay_ms (uplink latency), rx_delay_ms (downlink lag), drop() with reconnect as a new session |

Every command the S3 receives is recorded with a monotonic timestamp and its result. Motor output changes and the
true gate state at every capture are recorded too.

## Results (builder VM, unshare -rn, current tinyrover/deck-side e253dcf)

The whole suite ran twice back to back, with a 120 s observer session and a 12 s hold: 114 tests, OK, 44 skipped
(57 per pass: 35 pass, 22 skip). An earlier Windows loopback run is not counted, because another agent's station
shared the fixed ports.

| Area | Test(s) | Result |
|---|---|---|
| Default build refuses all motion (Deck argv, `--no-remote-drive`) | /bench begin, hold and release, all 8 directions, AUTO -> 403; zero HOLD/MOVE/REL at the S3; STOP still works | pass |
| Observer sends zero commands, default and manual builds | the real `tinyrover_live` worker for 120 s (manual build 20 s), with a "model" that always says F at 0.99; zero non-HB commands at the S3; only GETs; > 3 judgements a second; model identity in the record | pass |
| Model output never reaches commands | always-F linear model loaded; predictions logged; AUTO refused; zero MOVE, also during a human hold | pass |
| All 8 directions through the real station | one accepted HOLD and one motor segment each; release -> STOP | pass |
| Hold >= 10 s | 12 s F: one gesture, one motor segment, HOLD gaps < 200 ms, never hold_timeout | pass |
| Release -> STOP bound | 10 releases; REL applied and motor STOP < 150 ms each | pass |
| Frozen Deck | motor STOP < 260 ms after the last HOLD (S3 hold_timeout); a late hold is refused; no resume | pass |
| Dropped link | STOP < 200 ms; reconnect as a new session; the old press keeps holding -> 409; zero HOLD in the new session | pass |
| Silent uplink | STOP < 1.1 s; after recovery nothing is accepted (old-gesture holds may be relayed, S3 answers `stale`) | pass |
| Replay guard | no HOLD of a released gesture reaches the S3; a new press is a new, higher gesture | pass |
| STOP -> new arm | old-arm HOLDs `locked`/`stale`; old-arm begin -> 409 | pass |
| /bench begin sends nothing until the first hold | pass | pass |
| Lagged hold (> 300 ms) refused, not sent late | pass | pass |
| Slow downlink (120 ms) | applied in order, ends with REL and STOP | pass |
| Only the bench split | `--split train`: begin -> 409, zero HOLD | pass |
| Characterisation: firmware bench hold has no sensor check | F accepted with front_close and the IMU stale | pass (documents the gap) |
| Characterisation: the station relays holds during a camera stall | camera "stalled", motor still F | pass (documents the gap) |
| Capture labels = applied command, STOP included | oracle labels equal the S3's true state at capture, with 60 ms uplink latency | pass |
| Frame captured before the press but sent during the hold | excluded | pass |
| Frame captured before STOP but sent after it | not labelled STOP | pass |
| Stale frames (capture 400 ms old) | never samples | pass |
| Blocked windows | excluded | pass |
| Only WEB_BENCH with an accepted ack; no predictions or model cmds | hand-made rows | pass |
| 32-bit ms wrap | a hold across the wrap is labelled right (a plain comparison would drop it); every capture test repeated across the wrap | pass |
| Drive UI: touch hold >= 10 s, release bound, D-pad 8 directions with diagonals | `UiDrive` | skip: UI not merged |
| Drive UI: cancel, blur, exit, stale frame, camera stall, drop, uplink stall -> STOP, no auto resume | `UiDrive` | skip: UI not merged |
| Drive UI: refuses a hold when the range or IMU is stale or missing; a sensor fault mid-hold stops; no stale queued presses | `UiDrive` | skip: UI not merged |
| Entries reachable with an unfinished recording; Observe live at once, synced, awake, error shown, zero commands | `UiDrive` | skip: Observe/Learn entries not merged |
| Drive UI in the default build moves nothing | `UiDefaultBuildRefuses` | skip: UI not merged |
| Intake labels equal the oracle; stale excluded; stored apart from bench data; old tap clips intact | `DriveIntake` (8) | skip: intake not merged |
| Drive input down/up bridge and its imports are overlay members | `DriveBridgePackaged` | skip: no `*drive*.py` yet |

The skips name what they wait for and run as soon as it exists (next section).

## Integration points (the skipped tests run once these exist)

- `TINYROVER_UI_ADAPTER=module:factory` is the UI contract (see the `UiAdapter` docstring): open(entry),
  start_recording, touch_down / up / cancel, key_down / up, blur, exit, pump, observe_view. If
  `tinyrover_drive_panel` is importable, a built-in adapter for its published interface is used for Drive. That
  interface is in docs/tinyrover-drive-interface.md on tinyrover/manual-drive.
- `TINYROVER_DRIVE_INTAKE=module:function(run_dir) -> {seq: label}`: compared with the oracle.
- The Drive bridge packaging test finds `*drive*.py` modules by itself and checks that they and their local imports
  are overlay members.
- If `station_command` gains a `manual=` parameter, the harness uses it for the opt-in build. Until then, the
  opt-in build is the Deck argv without `--no-remote-drive`.

## Protocol points for Codex / CoreS3 to confirm

1. **WEB_BENCH has no range, IMU, tilt or impact check.** `Gate::holdWeb` never calls `block()`. A test shows the
   fake S3 accepting F with the front at 200 mm and the IMU stale. Every sensor refusal is the Deck's job. Confirm
   that this is intended, or say whether the firmware should block too.
2. **Capture alignment cannot use action_seq for bench holds.** `beginHold` sets `frame = 0`. "active", "id", "start"
   and "end" are filled at send time. The oracle therefore uses the hold's `start` and `end` (uint32 ms), the
   frame's `capture_us / 1000` (wrap-aware) and an `accepted` ack with the frame's `id`. Confirm that `capture_us`
   (the camera fb timestamp) and `msNow()` / `us()` are the same `esp_timer` clock, with no SNTP step. Link.h's
   `us() - t > 180000` check assumes that they are. `capture_us` is 64-bit, so only the ms fields wrap (about every
   49.7 days).
3. **Old gestures after a stall.** After a hold-timeout release, `webGesture` keeps the gesture, so a late HOLD of the
   same gesture is `stale` and nothing moves. When the uplink comes back within the station's 300 ms `hold.seen`
   window, the pinned station does relay those old holds. The S3 answers `stale`. A test checks that nothing is
   accepted; the relaying itself is a Deck/station point.
4. **`releaseWeb` also accepts a gesture newer than the current one** and raises `webGesture` to it. The station
   always sends its own gesture, so this is harmless today. A REL carrying a future number would make the next real
   press of that number `stale`.
5. **200 ms cool-down.** A press within 200 ms of a release gets `busy`. The next HOLD of the same gesture is
   `accepted` once the cool-down ends, so motion can start up to about 200 ms after the press. Confirm that this is
   wanted. The alternative is that the Deck waits out the cool-down.
6. **During a camera stall the pinned station keeps relaying holds.** State packets keep `last_rx` fresh (a
   characterisation test shows this). Stopping on a stale frame must happen in the Drive or station patch.
7. **Silent uplink.** The station refuses holds only after 650 ms with nothing received, and the S3 stops 200 ms
   after the last hold. That is up to about 0.85 s of motion with no camera; the asserted bound is 1.1 s. The
   manual-drive interface doc plans 100 ms hold-age and 150 ms gesture limits in the station.
8. **Re-arming after STOP is automatic.** STOP does `++arm` and LOCK, and the next HB goes back to WEB_BENCH. The Deck
   must read the new arm and must never treat WEB_BENCH as consent. Old-arm presses are refused (409); a test
   checks this.
