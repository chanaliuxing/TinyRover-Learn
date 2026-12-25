# TinyRover integrate-2: receipt (manual drive + fail-safe, on deck-side)

Manual-drive agent, 2026-12-24. Builder VM and loopback fake CoreS3 only: no Deck, no CoreS3, no install, no
production signing, no firmware. No Talk code. Redacted: no keys, tokens, IP addresses, frames or images.

## What is on the branch

`tinyrover/manual-drive` merges `tinyrover/deck-side` 9336d757db4b10e8699c1b3c12fe2ce7ae84ad92 (integrate-1:
Observe entries and the fake-CoreS3 e2e suite). It adds:

- `tinyrover_drive_panel.py`, `tinyrover_drive_input.py` (the Deck touch and D-pad down/up bridge, stdlib only),
  `tinyrover_drive_build.py` (the opt-in flag, False in the default build) and `tinyrover_drive_capture.py`
  (human-drive samples, `intake(run_dir) -> {seq: label}`).
- `tinyrover/manual-drive.patch`, stacked on `deck-native.patch`, for `station.py --manual-hold`. That flag needs
  `--no-remote-drive` and refuses `--allow-drive`, `--shadow` and `--teacher`. The default build is unchanged.
- Overlay and Home members: `build_tinyrover_overlay.MODULES["stage-b"]` and `home_standby.MODEL_FETCH_MEMBERS`
  carry the four drive modules.
- Mirror inventory: `models_panel.py` (the 小车 hook) and `home_screen.py` (keep_awake).
- Docs: `docs/tinyrover-drive-interface.md` and `docs/tinyrover-manual-drive.md`.

## Fail-closed rules added (Codex 12-24)

- Each of these STOPs the car, sends no further hold and needs a fresh DOWN: SYN_DROPPED, a removed pad or
  touchscreen, a raw event more than 150 ms old, a reader exception, the reader ending for any reason, a stale input
  lease (250 ms), a stale UI-loop lease (500 ms), and no live fresh preview (600 ms).
- The sender checks every lease before each begin and each hold.
- A cold Drive open starts the live worker through the read-only Observe reader.
- Busy ack: an ack of busy, stale or locked ends the gesture (`car_<result>`). The panel shows busy and needs a new
  press, so a late start is not possible.
- REL goes out only for the session, arm and gesture that were held, and only after the CoreS3 accepted a HOLD.
  STOP always goes out.
- A silent uplink stops through `telemetry_stale` (300 ms) in the station's 20 ms watch, with no replay afterwards.

## Tests (builder VM, `unshare -rn`, test venv)

- Every e2e skip of tinyrover/fake-s3-e2e 6191beb now runs: UiDrive 13, UiDefaultBuildRefuses 1, DriveIntake 8 and
  DriveBridgePackaged 1. The UI adapter used is the real 小车 page (`tinyrover_menu`). Intake is
  `tinyrover_drive_capture:intake`.
- The drive suites passed twice: 131 tests OK, 0 skips. Full TinyRover set: 530 tests ran, with 3 skips (all three need a separately pinned host).
  - The 2 `test_tinyrover_overlay.Worker` errors come only from `unshare -r`, where uid 0 hits the store's
    never-root guard. Those tests pass outside it.
  - 1 failure is older than this branch: `test_sensevoice_assets` `test_models_screen_fits_every_catalog_row`
    (12 != 11). It also fails on deck-side 9336d75: the 小车 entry added a box on the Models screen.

## Follow-up (same day): Models screen test and overlay healthchecks

- `test_sensevoice_assets.test_models_screen_fits_every_catalog_row` now asserts the 小车 entry explicitly:
  - it is the first control, `("rover", ("open", None))`, drawn in `SSD_BUTTON`'s box;
  - it overlaps no catalog row, source button or LAN control, and ends above the first row's hit band;
  - it is never drawn beside the SSD button (checked with an SSD candidate, and with retry).
  The original row and LAN assertions are unchanged. **The layout is unchanged:** the entry already fit.
- Two stage-b overlays were built in the builder VM from 0343f13, signed with the rig's TEST key over the pinned
  Home 435d (release `bcc95713a01d`):
  - Default build: 74 members, `MANUAL_DRIVE = False`, no manual-drive.patch. The pinned Home `--healthcheck`, run
    as the unprivileged deckai user (uid 1001), returned rc 0.
  - Manual build (`--manual-drive`): 75 members, `MANUAL_DRIVE = True`, manual-drive.patch included. The same
    healthcheck, same user, returned rc 0.
  - VM leftovers were removed afterwards.
- VM run as builder, not root: test_sensevoice_assets, test_tinyrover_overlay, test_tinyrover_drive_panel,
  test_tinyrover_drive_failsafe, test_tinyrover_drive_capture, test_learn_panel, test_tinyrover_observe and
  test_tinyrover_station. 194 tests, OK. The overlay Worker errors seen under `unshare -r` do not occur as a non-root
  user.
