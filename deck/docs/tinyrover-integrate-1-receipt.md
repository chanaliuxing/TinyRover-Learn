# TinyRover integrate-1: receipt (Observe entries + fake-CoreS3 e2e)

Integration agent, 2026-12-24. Builder VM and loopback only: no Deck, no CoreS3, no install, no production signing,
no firmware, no Talk code. Redacted: no keys, IP addresses, boot ids, frames or images.

## What was merged

Base `tinyrover/deck-side` e253dcfa2609d395ef85f2b5a5a6f8bbacb64ac7, branch `tinyrover/integrate-1`, both with
`--no-ff`, no conflicts:

| Merge | Branch | SHA | Content |
|---|---|---|---|
| 5e950f8 | tinyrover/observe-entries | 089a87585e6b87ee87ecb8cc952088863c44d7cd | 小车 page (Drive / Observe / Learn), read-only Observe, home_screen keep_awake, live refusal line (includes tinyrover/live-refusal-line d0cc7e5) |
| 8e52b02 | tinyrover/fake-s3-e2e | 6191beb3343463a282bab469ce776fb741a067ad | fake CoreS3 (25ab6d7 protocol), e2e harness, e2e tests, e2e receipt |

Then one commit: this receipt, and `tools/sync_tinyrover_repo.py` inventory widened so the mirror carries
`tinyrover_fake_s3.py` (a digit in the name) and the two receipts. `tinyrover/manual-drive` is **not** merged.

Changed files against e253dcf (14, plus this commit's two): build_tinyrover_overlay.py and home_standby.py (member
lists: tinyrover_menu, tinyrover_observe), home_screen.py (keep_awake / let_sleep), models_panel.py (小车 entry),
test_learn_panel.py, tinyrover_live.py and its test, tinyrover_menu.py, tinyrover_observe.py and its test,
tinyrover_fake_s3.py, tinyrover_e2e_harness.py, test_tinyrover_drive_e2e.py, docs/tinyrover-drive-e2e-receipt.md.
No Talk, ASR or worker code. The diff names only loopback and a documentation-range address; no secrets.

## Tests (builder VM, tests run on merge 8e52b02)

| Module | Ran | Result |
|---|---|---|
| test_tinyrover_observe | 23 | OK |
| test_learn_panel | 27 | OK |
| test_tinyrover_live | 17 | OK (pinned host, 125 s real worker run with a 12 s drop) |
| test_home_screen | 46 | OK |
| test_ui_tokens | 12 | OK |
| test_tinyrover_overlay | 36 | OK |
| test_tinyrover_shadow_order | 11 | OK (pinned host, `unshare -rn`) |
| test_tinyrover_station | 42 | OK |
| test_tinyrover_drive_e2e | 57 | OK: 35 pass, 22 skip (`unshare -rn`, test venv, 120 s observer, 12 s hold) |

Pinned host: fec654b `host/` + `tinyrover/deck-native.patch`, LF line ends.

### The 22 e2e skips (all wait on tinyrover/manual-drive or an adapter for it)

- `UiDrive` (12): touch hold 10 s + release, D-pad 8 directions with diagonals, every stop trigger and no auto
  resume, stale frame, camera stall, dropped link and uplink stall, range/IMU stale or missing, sensor fault mid-hold,
  no stale queued presses, entries reachable with an unfinished recording, Observe live/synced/zero commands, Observe
  error on link drop. Wait on: `TINYROVER_UI_ADAPTER` or an importable `tinyrover_drive_panel`.
- `UiDefaultBuildRefuses` (1): Drive UI in the default build moves nothing. Same wait.
- `DriveIntake` (8): labels equal the oracle, applied command incl. STOP, stale excluded (2), blocked excluded, frame
  before the press excluded, frame before STOP not labelled STOP, old hand-push clips byte-identical. Wait on:
  `TINYROVER_DRIVE_INTAKE=module:function(run_dir) -> {seq: label}`.
- `DriveBridgePackaged` (1): the Deck input down/up bridge and its imports are overlay members. Waits on a
  `*drive*.py` module.

## Overlay healthcheck

A test-key stage-b overlay built from 8e52b02 (70 members, tinyrover_menu and tinyrover_observe included, no voice
worker) passed the pinned Home 435d `--healthcheck` as the deckai user: rc 0. VM leftovers removed afterwards.
