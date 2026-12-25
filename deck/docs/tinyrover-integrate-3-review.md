# TinyRover integrate-3: independent review

Reviewer agent, 2026-12-25 (UTC). Builder VM only, test key only. No Deck operation of any kind, no production key,
no CoreS3, no motion. Redacted: no keys, tokens, IP addresses, boot IDs, frames or images. Build under review:
`release/rover-manual-1` = `dc5488c880b1303cf360e1c23386c5377cc378b4` (771946e merged `--no-ff` with deck-side
29b1392). The findings below were formed before the preparer's receipt (`docs/tinyrover-integrate-3-receipt.md`,
6216e88) was read.

## Verdict

**FAIL for install: one blocker.** The merge and the drive safety code pass. A managed install of the
`--manual-drive` build cannot run Stage A again, so the station and the watcher stay down **for good**, not just
until Stage A re-runs.

## 1. Merge: PASS

- `git diff 771946e..dc5488c`: 33 files. They are TinyRover drive, observe, menu and e2e files, the
  station/service/live/pipeline hooks, `models_panel.py` (小车 entry), `home_screen.py` (keep_awake only),
  `home_standby.py` (member list only), the overlay builder, `tools/sync_tinyrover_repo.py`, tests and docs. No file
  under avatar/, muse_route, talk_*, resident_asr or voice_* changed. `test_sensevoice_assets.py` is a test.
- `build_tinyrover_overlay.py` (diff 29b1392..dc5488c): `talk_keyboard.py`, `--deck-eval`/`eval_order`, the four
  drive members, `--manual-drive` and the `MANUAL_DRIVE` rewrite are all present.
- VM builds from dc5488c: default build has 78 members, `MANUAL_DRIVE = False` and no manual-drive.patch. The
  manual build with the preparer's flags has 103 members, `MANUAL_DRIVE = True`, `MODEL_DRIVE = False` and the
  patch. talk.json and deck-eval.json match the installed bundle.

## 2. Safety invariants in the merged code: PASS

Line numbers are at dc5488c. `patch:N` is a line of `deckai-linux/tinyrover/manual-drive.patch`.

- Default build: `tinyrover_drive_build.py:7-8` (both False). `tinyrover_station.py:131-156` adds `--manual-hold`
  only when MANUAL_DRIVE is True, and `--no-remote-drive` is always in the argv. The station's `/bench` without
  `--manual-hold` answers 403 (patch:258-261), and `send` refuses HOLD (patch:101-103). The panel is off
  (`tinyrover_drive_panel.py:437-443`, `468-469`).
- MANUAL_DRIVE becomes True only through `build_tinyrover_overlay.py:176-185`, which also refuses a non-default
  source. No other assignment of MANUAL_DRIVE or MODEL_DRIVE exists in the code. A model never drives:
  patch:97-100 lets only a human or a STOP through.
- The station refuses `--manual-hold` without `--no-remote-drive`, or with `--allow-drive`, `--shadow` or
  `--teacher` (patch:285-286).
- Leases: input `tinyrover_drive_input.py:320, 351, 368` (renewed each loop, revoked at thread end), UI
  `tinyrover_drive_panel.py:480, 507`, preview `481, 516-517`. All are checked before every begin and hold
  (`205-212`). A stale lease means STOP, and `failed` makes the held keys forgotten (`370-372`).
- SYN_DROPPED: `tinyrover_drive_input.py:216-219` (pad) and `251-254, 391-394` (touch). Pad removal: `165-167,
  208-211`. Touch removal: `382-386`. Stale raw event over 150 ms: `224-226, 395-398`. Reader exception and thread
  end: `365-369`. Each one leads to blur, then `Inputs.clear`, then STOP (`tinyrover_drive_panel.py:411-414,
  530-533`). Only a fresh DOWN starts again (`133-146`, `370-374`).
- REL is sent only when the gesture was accepted and session, arm and gesture are exact (patch:178-182). A gesture
  that was never sent gets no REL and no STOP.
- A busy, stale or locked ack ends the gesture (patch:130-133). The page answers busy with a stop and never starts
  late (`tinyrover_drive_panel.py:240-245, 276-277`).
- Capture labels use strictly start < capture < end, end < capture <= end + 1 s for STOP, and drop at_end/before
  (`tinyrover_drive_capture.py:157-174`). Time is uint32 ms with wrap (`55-64`).
- Human intake is kept apart: it has its own store `state/drive/` (`67-68`), label class `human_drive`, split train,
  group drive (`229`). The pipeline adds it only in the manual build and never to eval
  (`tinyrover_pipeline.py:138-139`).
- The observer sends zero commands: `tinyrover_observe.py:31, 84-87` allow GET of `/`, `/state` and `/image` only.
  The VM run below showed 0 POSTs.
- VM unit tests at dc5488c: drive_failsafe 12, drive_capture 18, drive_panel 25, observe 23 and station 42 pass.

## 3. Install consequence: PARTLY CONFIRMED, plus a blocker the preparer missed

- **Blocker B1: Stage A can never run for the manual snapshot.** Pinned Home 435d's `home_standby.tinyrover_loop`
  runs the Stage A sync with `launcher` = the base Home archive (`home_mouth16.run` sets `sys.argv[0] = base`).
  The overlay's `tinyrover_service.load_pins` (`:150-156`) then reads `tinyrover/manual-drive.patch` from that
  archive, which has no such member. The result is `KeyError` and `DECKAI_TINYROVER_SYNC blocked:keyerror` in
  every round, and no provision or acceptance unit is ever started. The overlay's own `station_loop` uses the
  overlay archive and reports `gate=acceptance_missing`, so the station and watcher stay stopped. A second problem
  lies behind it: `unit_command` (`tinyrover_service.py:732-746`) runs the unit as `<launcher> --tinyrover
  provision|acceptance`. The overlay's `main` refuses those ops (`tinyrover_overlay.py:623-627`), and the base Home
  would compute the old snapshot. So neither archive could produce acceptance for the new key.
  Reproduced in the VM: after the managed install, `blocked:keyerror` stayed for 3 rounds over about 10 min.
  Reading the base archive directly raises the same KeyError.
- Station downtime: real, and with B1 it is permanent.
- Talk always ready: **conflict confirmed in code.** Stage A's gate uses `parked_ok=False`
  (`tinyrover_service.py:884`, and `check()` in provision and acceptance). `talk_parked` then touches
  `talk-release` (`:208-219`), and Home releases the warm worker (`consumer_voice.parked_poll`, why=rover, re-warmed
  after 300 s). After that re-warm, the next 2 s gate check during acceptance would abort Stage A with
  `talk_active`. The VM had no parked worker during the run, so this was not observed live.
- Archive download: confirmed to the SSD store's `tmp/` (`tinyrover_service.py:544-551`) and deleted after
  extraction. No SD tmp is used: the units set `TMPDIR` to the SSD scratch, and the station's HOME and TMPDIR are
  the SSD `tmp/`.
- **SD writes beyond the standard install** (deckai home on the SD):
  1. `$HOME/tinyrover-deck-evidence/acceptance.log` and `acceptance.json` are rewritten by every Stage A run
     (`tinyrover_service.py:642-683`). This is about 7 KB, and the VM showed both changed. The preparer lists these
     as SSD; they are on the SD.
  2. The acceptance tests run with `HOME=$HOME` (`pip_env`, `:478-481`), so a library home-dir cache would land on
     the SD. None was seen in the VM run, where only the two evidence files changed.
  3. Nothing else: Observe and the live view use `/run/user` (tmpfs), drive capture uses the SSD `state/drive/`,
     and the touch config is read only.

## 4. VM rehearsal (builder VM, test key, the VM's fake car, no hardware)

Results and timings:

| Step | Result | Time |
|---|---|---|
| Install of the prior build (771946e, same flags without `--manual-drive`) | PASS | 20.5 s |
| Station after the prior install | snapshot `fec654b0c8af-7da315fe9f2b`, no manual_hold | about 60 s |
| Install of the manual build (dc5488c) | PASS | 16.3 s |
| Station and watcher after the manual install | stopped (`acceptance_missing`) | about 75 s after the install |
| Stage A sync | `blocked:keyerror`, no unit ever started (B1) | about 10 min observed |
| Stage A as it would run if B1 were fixed (provision, then acceptance in a private network namespace, both by hand) | provision 8.5 s (archive fetched, extracted, venv reused); acceptance PASS | 184 s |
| Station after that acceptance | back with `manual_hold=on`, `remote_drive=off`, watcher up | 17 s after the acceptance record |
| One base-loop round with the station up | did not stop the station | about 5 min |
| Observe, out of process (60 s, 545 polls) | 0 POSTs, no new car commands, round events all `active=STOP` | 60 s |
| Rollback install (prior build) | PASS | 17.0 s |
| Station after the rollback | back without manual_hold | 74 s after the install |

Notes:

- Observe's live picture did not start in the out-of-process harness. The Starter answered `busy` with
  `no_sync_yet`, because it needs Home's in-process sync state. The page itself still sent nothing.
- **Finding F2: rollback runs the manual-patched source.** After the rollback the station argv pointed at the
  manual-patched snapshot `src/fec654b0c8af-0811e2d21f9c` (without `--manual-hold`). `runtime()` follows
  `state/env.json`, which the last provision rewrote, and `next_step` says done because the old acceptance record
  still exists. If B1 is fixed, a rollback would therefore run the station from the manual-patched tree, which was
  not what the rollback was for. The VM was put back by hand.
- VM cleanup: the VM is back on its original release, with the original snapshot only. The rehearsal snapshot,
  acceptance record, scripts, worktrees and packages are removed, as are a stray e2e station process and more
  than 100 `/tmp/trv-e2e-*` folders left by earlier runs.

## 5. Disagreements with the preparer's receipt

1. The receipt says the station returns once Stage A re-runs. It cannot: B1 blocks Stage A, so the station stays
   down. The receipt's VM preflight installed nothing, so it could not see this.
2. The receipt's storage section puts the Stage A logs on the SSD. `acceptance.log` and `acceptance.json` are in
   `$HOME/tinyrover-deck-evidence` on the SD.
3. The receipt mentions that the gate asks a parked Talk worker to release. It does not flag that this conflicts
   with the owner's rule that Talk is always ready on AC, nor that a re-warm aborts acceptance.
4. The receipt says a rollback returns to the old snapshot. The old acceptance record is used, but the station
   runs the `env.json` snapshot, which is the manual-patched one (F2).

## Must fix before any install

1. B1: let Stage A load the manual patch and run its units from the overlay archive, or carry the patch so the
   base launcher's reader is not needed. Then prove it with a managed install in the VM.
2. F2: tie the station runtime snapshot to the current key's snapshot, not to whatever `env.json` holds.
3. Stage A must not release, or be aborted by, a parked Talk worker on AC. Use `parked_ok` the way the watcher
   does, or get an explicit decision from the lead.
4. Move the Stage A evidence (`acceptance.log`, `acceptance.json`) to the SSD, or accept the SD write explicitly.
5. The owner's 12-24 approval covers one Home restart and a watcher restart, with no manual station restart. Even
   once fixed, this build restarts the station (new argv) and needs a full Stage A run on the Deck.
