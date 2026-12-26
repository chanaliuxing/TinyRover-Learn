# TinyRover web console (integrate-5) · independent offline review

Reviewed DeckAI `e15894a` (tip of tinyrover/deck-side) and its mirror TinyRover-Learn `4e35060`. Offline only: no Deck,
SD, CoreS3, serial, deployment, flashing or reboot; no release tool in any mode; no real rover command. Tests ran on the
reviewer's Windows Python (the builder VM was not started). Fix: `8578b1c`.

## Results

| Check | Result | Evidence |
|---|---|---|
| 1. Packaging | PASS | Offline `build_tinyrover_overlay.package` with a throwaway key and a fixture Home: stage-b 498,742 B, manual-drive 504,875 B, limit 1,572,864 B (1.5 MiB). Both carry `tinyrover_web.py`, `tinyrover_web_data.py`, `tinyrover_web_ui.py`, byte-equal to the commit; `MANUAL_DRIVE = False` in the default package, `True` only with `--manual-drive`. Import closure is in the overlay or the Home. Mirror: all 87 deck/ blobs equal DeckAI's except the mirror's README/.gitattributes and the redacted local paths in docs/tinyrover-deck-standalone.md (intended). No code drift. |
| 2. Loss-of-link stop | PASS (unit level), e2e not rerun | Web side: 150 ms lease (`tinyrover_web.py` LEASE) and a 15 ms watchdog send release + STOP; the station ends a gesture after 150 ms without a hold (manual-drive.patch HOLD_GAP_NS) and the CoreS3 after 200 ms (Gate.h). Deck-CoreS3 side: a new session or arm changes the binding and ends the hold, the station refuses holds for another session/arm and sends REL only for the accepted gesture in its own session and arm (manual-drive.patch end_hold). Stale requests: tickets live at most 250 ms, gestures are fenced per client, and the station drops holds older than 100 ms. The default build sends nothing; the station always has `--no-remote-drive`; model output can only ever send STOP (manual-drive.patch send). New tests cover these. `test_tinyrover_web_e2e` (station + fake CoreS3) was skipped: no aiohttp on this machine. |
| 3. Same frame | PASS | The model view is used only when the record's seq/session match its own thumbnail, seq is at most the station frame's, the judged weights match, and the age is under 240 ms (`tinyrover_web_data.judgement`). Otherwise the verified station JPEG for the same `X-Frame`/sha256 is shown and the prediction is cleared. The UI takes picture and prediction from one response. Fixed: age_ms is now reported when the answer leaves, not when the cached snapshot was read. |
| 4. SSD-only deploy | Not feasible yet | See below. |

## Fixes (`8578b1c`)

- `deckai-linux/tinyrover_web.py` route: a `/state` poll that waited for the lock while another poll stored a newer
  snapshot returned 409. The driver's page then dropped its picture and released a valid hold. It now answers with the
  newest snapshot (never an older one).
- `deckai-linux/tinyrover_web.py` view: `age_ms` is the frame's age at answer time.
- `deckai-linux/test_tinyrover_web.py`: five regression tests: lost browser stops within the lease and cannot resume;
  a CoreS3 reconnect ends the hold and fences the old ticket, gesture and session; the default build sends nothing;
  an overtaken poll keeps the driver; frame age at answer time. The two fixed ones fail on `e15894a`.

## Tests

- test_tinyrover_web 12 (was 7), test_tinyrover_web_data 6, test_tinyrover_web_e2e 3 skipped (needs aiohttp, numpy
  and Pillow). With test_tinyrover_observe, drive_panel, drive_failsafe, live, learn_panel and station: 171 run, OK,
  10 skipped.
- test_tinyrover_overlay 36: build tests pass. 10 errors are Windows-only (`os.O_NOFOLLOW`, `fcntl`, Talk paths), the
  same on `e15894a`. 9 skipped.
- Still to rerun on the Linux VM: test_tinyrover_web_e2e with the manual host, and the overlay suite.

## SSD-only deploy (analysis only)

The rover's own runtime writes go to the SSD store `/var/lib/deckai/tinyrover` (model_storage.TINYROVER_MOUNT) or to
RAM. That covers captures, drive rounds, intake, training db, logs, state, keys, ui-token, and the station HOME/TMPDIR
(tinyrover_station.station_command). The web console writes only its ephemeral cert, in /dev/shm
(tinyrover_web.certificate). The live view uses /run/user (tinyrover_live.live_dir).

These runtime writes still reach the SD:

- `lan_api.Thermal` (called from tinyrover_service.gate_reason) touches `~/.local/state/deckai/thermal-hold` when the
  Deck is over the limit (lan_api.py HOLD and Thermal).
- The journal: `Storage=persistent` (nano_profile.py).
- BlueZ bond records when pairing (rover_ble, indirectly through bluetoothd).

Upstream station/queue code is pinned and patched, not in this repo. It runs with cwd/HOME/TMPDIR on the SSD.

The current install path writes to the SD:

- `ssh_release.endpoint_main`: `~/.deckai-remote` (upload, receipts, lock, active.json).
- `~/.deckai-managed`: managed.json, controller lock, `cache/versions/<release>` staging and copy, state.json.
- The overlay's other `--serve` parts: worker copy, `~/.config/deckai` talk settings and pointer, prune.

So an SSD-only deploy is not possible now. It depends on:

- the separate SD-free install path (SSD boot index), so that staging, the release cache and managed state live on the
  SSD;
- moving the thermal hold and the journal off the SD (or to volatile storage).

Neither is TinyRover code; neither was changed here.
