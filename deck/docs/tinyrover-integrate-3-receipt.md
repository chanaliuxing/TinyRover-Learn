# TinyRover integrate-3: receipt (manual drive on the installed release, off-device preflight)

Integration agent, 2026-12-25 (UTC). Builder VM only. No Deck operation of any kind (no logs op, no probe, no
staging, no activation), no production key, no install, no CoreS3, no firmware, no motion. Redacted: no keys,
tokens, IP addresses, boot IDs, frames or images.

## Merge

- Branch `release/rover-manual-1` = `dc5488c880b1303cf360e1c23386c5377cc378b4`: `batch9/assemble` 771946e (the
  installed release's source) merged `--no-ff` with `tinyrover/deck-side` 29b1392 (manual drive).
- One conflict, `deckai-linux/build_tinyrover_overlay.py`, resolved by keeping both sides: batch 9's
  `talk_keyboard.py` member and `--deck-eval`, deck-side's four drive members and `--manual-drive`.
- `git diff 771946e..dc5488c --stat`: 33 files, all TinyRover drive/observe/menu/e2e files, the station/service/
  live/pipeline hooks, `models_panel.py` (小车 entry), `home_screen.py` (keep_awake), `home_standby.py` and the
  overlay builder (member lists), `test_sensevoice_assets.py`, `tools/sync_tinyrover_repo.py` and docs. No Talk or
  worker file (avatar/, muse_route, talk_*, resident_asr, voice_*) differs.

## Manual build

- Flag: `build_tinyrover_overlay.py ... --manual-drive` (run_build.py passes argv through unchanged). It is the only
  place `tinyrover_drive_build.MANUAL_DRIVE` becomes True (the builder rewrites that one member and refuses a
  non-default source) and it packs `tinyrover/manual-drive.patch`. `MODEL_DRIVE = False` in every build.
- Station argv in this build: the default argv (`--no-remote-drive --split bench --group bench`) plus
  `--manual-hold`. The patched station refuses `--manual-hold` without `--no-remote-drive` or with `--allow-drive`,
  `--shadow` or `--teacher`. The STATION line gains ` manual_hold=on`.
- New station snapshot: `snapshot_id` = `fec654b0c8af-0811e2d21f9c` (default build `fec654b0c8af-7da315fe9f2b`),
  so the Stage A key changes. See "Install consequence" below.

## VM preflight (builder VM, test key)

- Overlay: stage-b, the c25 worker (`manifest 91d42652...`, source 771946e; same bytes, test-key signature; the
  builder's muse_route check against HEAD passed), the same Talk settings, `--talk-log-replay 40`, the same deck-eval
  order (asr, same nonce and boot) and `--manual-drive`. 103 members, `MANUAL_DRIVE = True`, manual-drive.patch
  present, 16 mouth-bank deltas, talk.json and deck-eval.json byte-identical to the installed bundle's.
- Size: app.pyz 6,266,710 bytes; without the worker 824,278 bytes (limit 1,572,864). Installed: 786,093.
- Pinned Home 435d `--healthcheck` as the unprivileged deckai user: rc 0.
- Tests, as builder (not root): drive_capture 18, drive_failsafe 12, drive_panel 25, observe 23, overlay 36,
  learn_panel 27, sensevoice_assets 11, talk_probe 73, deck_eval 21, avatar.test_conversation 23 (2 SDL skips),
  station 42 (station venv), and in a private network namespace with hosts built by `tinyrover_service.apply_patch`
  from fec654b: drive_e2e 57 (0 skips), drive_end_to_end_vm 19 (0 skips), live 17 (1 skip: needs the live VM run).
  404 tests, 0 failures. VM leftovers removed.

## Install consequence (found in review)

The new snapshot ID means `next_step` returns `provision` and `station_gate` returns `acceptance_missing` after an
install: the station and watcher are stopped until the service re-provisions (downloads the pinned archive from
codeload.github.com into the SSD store's tmp/, at most 16 MiB, and extracts `src/<new snapshot>/`; the venv is reused,
same env ID) and Stage A acceptance runs again for the new key. Those steps need external power, no hot gate, Talk
idle (the default gate asks a parked Talk worker to release) and SSD space (missing wheels + 3 GiB + 16 MiB above the
10 GiB SteamOS reserve). Only after a full PASS does the station start again, with `--manual-hold`. A rollback to the
default build returns to the old snapshot, whose acceptance record is still on the SSD.

## Storage

- SD (standard signed install, deckai home): `~/.deckai-remote/` (upload temp, active.json, receipts/<job>.json),
  `~/.deckai-managed/cache/versions/.stage-*` then `versions/<manifest sha>/` (app.pyz + manifest + sig, ~6.3 MB),
  the cache selection file, `~/.deckai-managed/managed.json` (trial, then current/previous), Home's journal; release
  prune after confirm deletes older cached versions. The worker is already cached (not written again).
- SSD (TinyRover store): tmp/ archive (deleted), src/<new snapshot>/, state/env.json, sync.json, the new
  acceptance record and Stage A logs, station.json, watch.json, keep.json, stage-b receipts, captures/, and
  state/drive/ (manual-drive samples, capped at 1000 MB; nothing is made by observe-only use).
- No SSD-only install route exists in this tooling; this preflight installs nothing.
