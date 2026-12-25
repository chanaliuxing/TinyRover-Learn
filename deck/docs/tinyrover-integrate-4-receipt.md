# TinyRover integrate-4: receipt (review integrate-3 B1/F2 fixed, managed VM rehearsal)

Fix agent, 2026-12-25 (UTC). Builder VM only, test key only. No Deck operation of any kind (no
one-wifi-release-v2.py, no logs op, no probe), no production signing, no deployment, no CoreS3, no motion. Redacted:
no keys, tokens, IP addresses, boot IDs, frames or images. Answers `docs/tinyrover-integrate-3-review.md` (FAIL).

## Branches

- `fix/rover-b1-f2` off `tinyrover/deck-side` 3e77f53: f9ae718 (the fix), 286866d (test fixtures), 112d4bf (VM
  rehearsal helper `tools/tinyrover_rehearsal_vm.py`), plus this receipt. `tinyrover/deck-side` is fast-forwarded to it.
- `release/rover-manual-2` = 771946e (the installed release's source) merged `--no-ff` with `fix/rover-b1-f2`. One
  conflict, `deckai-linux/build_tinyrover_overlay.py`, resolved as in `release/rover-manual-1` (dc5488c): the fix branch's
  copy equals 29b1392's. `git diff 771946e..release/rover-manual-2` names no Talk, installer or trust file (no avatar/,
  talk_*, muse_route, resident_asr, voice_*, consumer_voice, ssh_release, managed_release, app_release, signature
  code). `test_sensevoice_assets.py` (the 小车 test) only matches the voice_ pattern by name and equals dc5488c's.

## B1: Stage A ran from the base Home archive

Root cause: pinned Home 435d's own `home_standby.tinyrover_loop` passes `Path(sys.argv[0])`, which home_mouth16.run sets
to the base archive. The overlay's `tinyrover_service.sync` then read the pins and patch from the base archive (the
base has no `tinyrover/manual-drive.patch`: KeyError, `blocked:keyerror` each round), would have computed the base's
snapshot, and launched its units as `<base> --tinyrover provision|acceptance`, which the overlay's main refused.

Fix (TinyRover code only):

- `tinyrover_service.own_launcher` (tinyrover_service.py:146): the archive this module was loaded from (the overlay),
  else the given launcher. `sync` uses it before anything else (tinyrover_service.py:844), and so do the station's
  `sync` (tinyrover_station.py:753) and `reveal` (tinyrover_station.py:232).
- `tinyrover_overlay.main` now runs `--tinyrover provision|acceptance` too (tinyrover_overlay.py:616), with the same
  four-argument shape and release check as `watch`/`shadow`.

## F2: after a rollback the station ran the manual snapshot

Root cause: the station took its snapshot from `state/env.json`, which the last provision wrote. The manual build's
provision rewrote it, so the prior release, whose key was still accepted, started the manual-patched snapshot; the
reviewer had to hand-edit env.json back.

Fix:

- The station runs the snapshot its own key accepted: `tinyrover_service.current` / `pinned_env`
  (tinyrover_service.py:807-835), used by the station's `sync` (tinyrover_station.py:788) and `run_watch`
  (tinyrover_station.py:873-876). env.json is no longer the source of the station's snapshot.
- The manual build keeps its own Stage A state: `state_file` (tinyrover_service.py:171) names `manual-env.json`,
  `manual-sync.json` and `manual-last.json` when MANUAL_DRIVE is on, so the prior release's env.json, sync.json and
  last.json are never written by it. All readers (learn, live, ready, restart, shadow_order) use `state_file`.
- The manual build marks its watcher `watch_version() = "2-manual"` (tinyrover_station.py:55): any other build,
  including the older code a rollback brings back (which compares with the bare 2), renews it once.

## Stage A evidence on the SSD only

- `EVIDENCE = "logs"` (tinyrover_service.py:62): acceptance.json and acceptance.log go to the SSD store's logs/, not
  `$HOME/tinyrover-deck-evidence`.
- `ssd_env` (tinyrover_service.py:526): HOME, TMPDIR and pip's scratch for provision and acceptance are the store's
  tmp/, with PIP_NO_CACHE_DIR=1 and PYTHONDONTWRITEBYTECODE=1. Without the SSD store, Stage A is blocked with its
  status and nothing is written on the SD (no fallback).

## Parked Talk worker

- `stage_gate` (tinyrover_service.py:250) is `gate_reason(parked_ok=True)`: provision, acceptance and their
  per-check gate run beside a parked worker and never create talk-release. An active Talk session still returns
  talk_active and stops Stage A. The STATUS line adds `talk=parked` only when a parked worker is there.
- Open item (unchanged here, see below): Observe's live start uses `runtime_gate` with parked_ok=False.

## Tests (builder VM, on release/rover-manual-2, testvenv with aiohttp/numpy/pillow)

service 47 (1 skip), station 45, restart 37, live 17 (3 skips), live_model 16, body 9, probe 7, still 12,
shadow_diag 9 (6 skips), rover_ble 9, learn 25, observe 23, pipeline 24, ready 14, shadow_order 11 (8 skips), keep 31,
overlay 36, drive_failsafe 12, drive_capture 18, drive_panel 25, learn_panel 27, sensevoice_assets 11; in a private
network namespace with hosts built from fec654b by the Deck's applier: drive_end_to_end_vm 19 (0 skips),
drive_e2e 57 (0 skips, with TINYROVER_DRIVE_INTAKE=tinyrover_drive_capture:intake). 0 failures.

New tests: `test_tinyrover_service.ReviewFixes` (10: B1 base→overlay pins/patch/unit argv, B1 fallback outside an
archive, F2 manual state files leave env/sync/last bytes unchanged, acceptance evidence + HOME/TMPDIR in the store,
provision pip HOME/TMPDIR in the store, no SSD → blocked and nothing on the SD, Stage A beside a parked worker with no
talk-release, an active session still stops it, provision/acceptance/advance use stage_gate),
`test_tinyrover_station.ReviewF2` (3: the key's snapshot whatever env.json says, the 2-manual watcher renew, the manual
argv is the default plus `--manual-hold` only), `test_tinyrover_overlay.test_the_tinyrover_units_run_from_the_overlay`.

Safety gates kept, each with tests:

- `--no-remote-drive` always: station `test_station_argv_has_no_remote_drive_and_the_exact_bind`,
  `ReviewF2.test_manual_argv_keeps_no_remote_drive_and_adds_only_manual_hold`, drive_e2e
  `test_default_argv_is_the_decks_and_refuses_every_moving_input`.
- MANUAL_DRIVE only with `--manual-drive`, MODEL_DRIVE False: drive_capture
  `test_overlay_builder_sets_the_flag_only_with_manual_drive`, drive_panel `test_default_build_is_off_and_never_sends`,
  `test_no_model_module_reaches_the_drive_or_bench`, drive_end_to_end_vm `test_model_and_pulse_inputs_stay_refused`,
  `test_model_output_never_reaches_the_command_path`, `test_default_build_refuses_every_hold`.
- The station's `--manual-hold` refusals: drive_end_to_end_vm (manual host argv), drive_e2e
  `test_bench_hold_is_refused_outside_the_bench_split`, `test_replay_and_late_holds_are_refused`.
- Fail-safe leases and STOP: drive_failsafe (12, e.g. `test_revoked_lease_never_comes_back`,
  `test_frozen_ui_loop_stops`), drive_panel `test_stop_triggers`, `test_sender_exit_sends_stop`, drive_end_to_end_vm
  `test_dropped_link_stops`, `test_silent_uplink_stops_within_the_bound_and_needs_a_new_press`.
- Observer sends zero commands: observe `test_zero_commands_from_open_to_close`, drive_e2e
  `test_observer_long_session_sends_exactly_zero_commands`, and the rehearsal below (0 motion at the fake car).
- AC, heat and space: service `Gates.test_every_existing_guard_is_applied` (external_power_required,
  thermal_hot_hold, not_enough_space, talk_active, safe_mode), `test_a_gate_reason_stops_the_running_tests_and_is_reported`,
  station `test_runtime_gates_stop_both_units_and_start_nothing`, `test_watcher_waits_for_power_while_the_station_runs`.

## Managed rehearsal (builder VM, test key, loopback fake CoreS3, no hand step)

Packages built in the VM: prior = 771946e with the installed release's flags (test key; members byte-identical to the
installed bundle except the worker signature), manual = release/rover-manual-2 with the same flags plus
`--manual-drive` (103 members, MANUAL_DRIVE True, MODEL_DRIVE False, manual-drive.patch present). Driver:
`rehearse.sh prior pristine run` (rig-local) with `tools/tinyrover_rehearsal_vm.py`. Every install went through the
VM's managed installer endpoint (PASS each time). The fake CoreS3 (`tinyrover_fake_s3.py`) ran on the station's
bind; the VM is on AC; Talk DND was off so a parked worker was present throughout.

Start: prior release, station up without manual_hold, watcher version 2, parked Talk worker, store with only the
default snapshot (`pristine` removed what an exploratory pass of the manual build had left).

| Phase | Seconds | Result |
|---|---|---|
| Managed install of the manual build | 20 | installer PASS |
| Snapshot switch: station stopped (acceptance_missing for the new key) | 61 | after the install |
| Wait for Stage A (base Home's 300 s loop) | 58.3 | `SYNC started:provision gate=ok talk=parked` |
| Provision (from the overlay archive, env reused) | 10.6 | `op=provision state=OK` |
| Provision → acceptance (next 300 s ticks) | 589.6 | `SYNC passed:provision`, `started:acceptance` |
| Acceptance (netns) | 174.7 | PASS: infer9, two_rounds, restart_reuse, stall_recovery |
| Acceptance → station start | 12.8 | STATION `manual_hold=on remote_drive=off` |
| Station + watcher + 3 fresh STOP frames of the new pid | 3 | watcher `2-manual` |
| **Manual install → station back (total)** | **869** | |
| Observe in Home (real page, by touch), 60 s live | 96 | `OBSERVE close frames=328`, car: HB + 1 STOP, motion 0 |
| Managed rollback install of the prior release | 17 | installer PASS |
| Station (no manual_hold) + watcher + 3 fresh STOP frames | 66 | watcher renewed to 2 |
| **Rollback → station back (total)** | **83** | no Stage A: prior Home logs only `SYNC done` |

Checks, all PASS: stage_a_acceptance, b1_no_keyerror (no `blocked:keyerror`), station_manual, no SD write by the rover
path, parked Talk untouched, Observe zero commands, rollback unmodified, rollback needs no Stage A, car never moved.
(The first evaluation of "rollback needs no Stage A" also counted the manual Home's last tick, `passed:acceptance`,
logged before the installer stopped it; scoped to the prior Home's pid it is `SYNC done` only.)

SD-write proof: fanotify (FAN_MARK_MOUNT, FAN_MODIFY|FAN_CLOSE_WRITE) on the SD stand-in /home/deckai and on / for
the whole 871.8 s from just before the manual install to the station's return. 44 writes in all, none by a
deckai-tinyrover-* unit and none to a rover path; writers were Home's install lock, Talk's shader cache, the LAN API
and Muse state, model-fetch state, the installer session and wireplumber. `$HOME/tinyrover-deck-evidence` unchanged.
The new evidence is `logs/acceptance.json` and `logs/acceptance.log` in the SSD store.

Parked Talk: talk-parked stayed fresh through Stage A; no `talk-release` file and no `DECKAI_TALK_WARM ... why=rover`;
the worker kept its warm cycle (`state=kept why=home-start`).

Rollback state: snapshot `fec654b0c8af-7da315fe9f2b` before and after, the same station argv hash, no manual_hold,
env.json, sync.json, last.json and the prior acceptance record byte for byte unchanged, `$HOME` evidence unchanged.
Rewritten by the prior release's own sync as usual: station.json, watch.json, station-evidence.json, keep.json,
ui-token. Left inert on the SSD by the manual build (the prior code never reads them): src/fec654b0c8af-0811e2d21f9c,
manual-env.json, manual-sync.json, manual-last.json, acceptance-<manual key>.json.

Re-install of the manual build with its record already present (exploratory pass): station back in 82 s.

## Open items

- Manual install downtime is ~14.5 min, set by the base Home's 300 s Stage A cadence (two idle ticks between provision
  and acceptance). Not changed: the cadence is in pinned Home 435d.
- Observe's live start gates with `runtime_gate` (parked_ok=False), so opening Observe asks a parked Talk worker to
  go; it re-warms afterwards. Left as is (Observe is an explicit owner action); a candidate for a later change.
- The manual build's inert files stay on the SSD after a rollback until a cleanup removes them.

VM leftovers removed; the VM is back on its original release.
