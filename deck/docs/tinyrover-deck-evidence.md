# TinyRover C/D on the Deck: evidence of the one signed install with a shadow diagnostic

Status: run once on the real Deck on 2026-12-23, with the owner's authorisation relayed by Codex: exactly one signed
install, at most one Home restart and a brief station interruption, and rollback only if the health check failed. Not
allowed, and none of them happened: a talk probe, a reboot order, other features or permission changes, a Deck reboot,
an explicit station restart, flashing the CoreS3, motion or control commands. The station kept `--no-remote-drive`.

Procedure: [tinyrover-deck-deploy.md](tinyrover-deck-deploy.md) sections 7 and 8. VM rehearsal:
[tinyrover-vm-acceptance.md](tinyrover-vm-acceptance.md).

Redaction: only log lines and hashes. No frames, keys, tokens or personal data. IP addresses are written `<ip>`. The
Deck boot id is written `<BOOT12>`: it was the same boot in every line and in both probes. Nonces are shortened to the 8
hex characters that the journal shows. Rover session numbers are kept; they are random counters with no meaning
outside the rover. Job and invocation ids are left out. The lead keeps the raw files in the private release record.

## 1. What was installed

| Item | Value |
|---|---|
| Source | DeckAI `802981d28d14190416e78d78701735790874dbf9` (batch9/assemble). It contains the C code `ae562ee` and the D code `bb81268`, so no code changed. `tinyrover/deck-side` `ed4d474` adds documentation only |
| Package manifest SHA-256 | `dea8436ddec965b85e6084b7211548c5f053fbfb142457a202e188bf6d23242b` |
| app.pyz SHA-256 / size | `d03862251aff8bd0e4e8bb4054dec372f36d06ddcde0e758a612c800da898a9a` / 5,860,248 B |
| Prior (live) manifest | `3daaa1b61252ec8a7cf932afc72abf0c94c5c8fc3291bf4c36fde81c108fdd7a` (the batch 9r overlay, same source `802981d`) |
| Base Home | `bcc95713a01d1d92f1782a3e50b4f0da112792b4d1f56c02ffebfe21c666d91d` (pinned 435d Home, unchanged) |
| Order | `tinyrover-shadow-diag.json` = `{"boot": <BOOT12>, "nonce": 763a0823…}` (16 hex, fresh) |
| Members compared with the live package | removed: `talk-probe.json`, `talk_probe.py`, `probe_mic.py`, `talk_probe/00.wav`–`09.wav`, `talk_probe/guard.sh` (the finished talk probe); added: `tinyrover-shadow-diag.json`; every other member byte-identical, including `worker/*`, `talk.json`, the mouth bank and `base-home.json`. Absent: `talk-probe.json`, `power-reboot.json`, `tinyrover-restart.json`, `sd-models.json` |

Package tests on `802981d` before the install (Linux test VM, one process per module, TinyRover host modules from the
pinned `fec654b` tree, pillow/numpy/tensorflow from the pinned wheels): `test_tinyrover_shadow_order` 11,
`test_tinyrover_shadow_diag` 9 (1 skipped: the pinned host has no viewer, and the package serves none),
`test_tinyrover_still` 12, `test_tinyrover_overlay` 33, `test_tinyrover_restart` 37, `test_tinyrover_station` 37,
`test_tinyrover_ready` 14. All 153 tests passed, 0 failed.

## 2. Install (host side)

| Check | Value | Result |
|---|---|---|
| Probe before | status PROBE, health HEALTHY, `current` = `3daaa1b6…`, Home pid 151594 | PASS |
| Install reply | `observation.json`: status `ACCEPTED`, source_status `PASS`, `current` = `dea8436d…`; first reply 63.6 s after the upload started (15:49:01Z → 15:50:05Z) | PASS |
| Probe after | HEALTHY, `current` = `live.version` = `dea8436d…`, same boot, new invocation, Home pid 169280 | PASS |
| Restarts | one Home restart (trial); no rollback, no Deck reboot | PASS |

## 3. Journal lines after the install

Lines read with the read-only remote log reader, which shows only the last 384 bytes of Home's journal every poll, for
about 20 minutes (15:50Z to 16:10Z). Lines that scrolled past between two polls are not in the record (see section 5).
`logged=` is Home's own UTC time.

```
DECKAI_TINYROVER_STILL run=763a0823 rows=264 active_all_stop=1 imu_ready=264 tilt=0 crash=0 session=3074737027 seq=97678-97976 logged=15:50:52Z
DECKAI_TINYROVER_STILL_TOF run=763a0823 front_valid=264/72/80/70 rear_valid=0 logged=15:50:52Z
DECKAI_TINYROVER_STILL_BAD run=763a0823 front_bad=none rear_bad=no_echo:264 logged=15:50:52Z
DECKAI_TINYROVER_STATION boot=<BOOT12> unit=active pid=155045 started=1798038748 bind=<ip>:8765 remote_drive=off logged=15:51:12Z
DECKAI_TINYROVER_WATCHER boot=<BOOT12> unit=active pid=160791 started=1798039650 net=private logged=15:51:12Z
DECKAI_TINYROVER_SESSION pid=155045 session=3074737027 seq=98171 active=STOP fresh=fresh logged=15:51:12Z
DECKAI_TINYROVER_RECEIPT boot=<BOOT12> pid=155045 at=2026-12-23T15:12:32Z session=1867582965 accepted=3 frames=75159:9882fc9c,75163:f47e026a,75165:06421b3b active=STOP match=ok logged=15:51:12Z
DECKAI_ROVER_PAIR_READY wifi=stored bluetooth=on logged=15:51:12Z
DECKAI_TINYROVER_SHADOW run=eaa4f290 preds=1142 hash_ok=1154 mismatch=0 stale=13 fallbacks=1142 conf=0.1189/0.119/0.119 actions_sent=0 model=diag sha=6e976488e1d2 logged=15:53:38Z
DECKAI_TINYROVER_SHADOW_ACT run=eaa4f290 by_action=STOP:1142 raw_top1=F:1142 logged=15:53:38Z
DECKAI_TINYROVER_READY 1/6 dist front_ok=100% min=0.1m med=0.1m rear_ok=0% min=na med=na bad=no_echo logged=15:55:12Z
DECKAI_TINYROVER_READY 2/6 frames read=583 fps=9.9 fresh=100% windows=487 pass_move=100% pass_stop=100% seen=98% logged=15:55:24Z
DECKAI_TINYROVER_READY 3/6 (only the tail was read: "…=0% tilt=0% impact=0%") logged=15:55:36Z
DECKAI_TINYROVER_KEEP pass=ok bench=21/395MB repeat=0/0MB shadow=0/0MB accepted=0/0MB unknown=0/0MB models=0/0MB deleted=bench:10 stuck=0 left=0
DECKAI_TINYROVER_READY 4/6 picture mean=154/255 contrast=27 kb=2.5 view=ok logged=15:55:48Z
DECKAI_TINYROVER_READY 5/6 disk used~0.5GB per_day~3.1GB pictures~87k runs=31/31 free=49GB logged=15:56:00Z
DECKAI_TINYROVER_READY 6/6 verdict good=STOP,L,R blocked=F,FL,FR:front_close;B,BL,BR:rear_no_echo run=bench_not_trained logged=15:56:12Z
DECKAI_TINYROVER_WATCHER boot=<BOOT12> unit=active pid=171922 started=1798041403 net=private logged=15:56:43Z
DECKAI_TINYROVER_WATCHER boot=<BOOT12> unit=failed pid=0 started=0 net=private gate=retry_later logged=15:57:43Z
DECKAI_TINYROVER_WATCHER boot=<BOOT12> unit=active pid=173848 started=1798041703 net=private logged=16:01:43Z
DECKAI_TINYROVER_KEEP pass=ok bench=22/434MB repeat=0/0MB shadow=0/0MB accepted=0/0MB unknown=0/0MB models=0/0MB deleted=none stuck=0 left=0
```

Other lines in the window: `DECKAI_TALK_WARM state=kept why=home-start` at the new Home's start, later
`state=expired`, `state=rewarm` and `state=kept` again (the normal warm-session cycle), `DECKAI_TALK_PRELOAD`,
`DECKAI_MUSE_WORKER ready` and `DECKAI_RELEASE_PRUNE … removed=1`. The SHADOW line's `run=` is the script's own run id:
it is matched to this order by time, as the first SHADOW after the STILL lines of `763a0823`.

Every `DECKAI_TINYROVER_*` line is at most 180 characters before ` logged=`. The limit is 190.

## 4. Acceptance against the deploy doc's section 8

| # | Criterion | Evidence | Result |
|---|---|---|---|
| 1 | Install ACCEPTED, same boot, new invocation, HEALTHY | section 2 | PASS |
| 2 | Package = the live overlay minus the talk probe plus the shadow order only | section 1 member comparison | PASS |
| 3 | Station not restarted by the install, `remote_drive=off` | STATION pid 155045, `started=1798038748` (15:12:28Z), 36 min before the upload; `remote_drive=off`, no `gate=`; no `DECKAI_ROVER_RESTART` or `DECKAI_TINYROVER_OP` line | PASS |
| 4 | Rover connected, live STOP frames after the install | SESSION `session=3074737027 active=STOP fresh=fresh`, the same session as the STILL rows; READY 2/6 `fps=9.9 fresh=100% pass_stop=100%`; RECEIPT re-printed `accepted=3 active=STOP match=ok`. No new LINK or FRAME line: the same station process had already printed its quota before the install | PASS |
| 5 | STILL: `run` = nonce, rows > 0, `active_all_stop=1` | `run=763a0823 rows=264 active_all_stop=1 imu_ready=264 tilt=0 crash=0` | PASS |
| 6 | STILL_TOF present; STILL_BAD only for invalid readings | front valid in all 264 rows; rear valid in none, `rear_bad=no_echo:264` (count = rows). The rear sensor gave no echo in every row | PASS (data: rear sensor no echo) |
| 7 | SHADOW: `actions_sent=0`, preds > 0, `mismatch=0` | `preds=1142 mismatch=0 actions_sent=0 model=diag sha=6e976488e1d2`, 166 s after STILL (30 s still read, then 120 s shadow run) | PASS |
| 8 | SHADOW_ACT right after SHADOW | `by_action=STOP:1142 raw_top1=F:1142` | PASS |
| 9 | No `DECKAI_TINYROVER_DIAG` line for the nonce (no REFUSED, GAVE_UP or FAILED) | none in the window | PASS |
| 10 | Zero actions | `actions_sent=0`; every STATION line `remote_drive=off`; the gate ran only with `--no-remote-drive` in the station's argv and `drive=false`; rover motor power off under the owner rule | PASS |
| 11 | Nothing outside the authorisation | no `DECKAI_TALK_PROBE*` line, no reboot (same boot to the end), no station restart, no permission change | PASS |
| 12 | Storage and resources | KEEP `pass=ok stuck=0`; READY `free=49GB`; no `thermal_*`, `not_enough_space` or `safe_mode` gate on any line | PASS |
| 13 | Line length | max 180 of 190 characters | PASS |

Readiness verdict (not an acceptance criterion): `good=STOP,L,R`, with forward moves blocked by `front_close` (the front
reading was about 0.1 m, so the rover is standing close to something) and backward moves blocked by `rear_no_echo`.

## 5. Open items and limits

- **Watcher flapping (open, not fixed here).** The watcher went `unit=failed pid=0 gate=retry_later` and came back with
  a new pid twice: 15:56:43Z (pid 171922) and failed 15:57:43Z, then active 16:01:43Z (pid 173848). It already changed
  pid before the install (pid 160791 started 15:27:30Z). This does not touch the station or the diagnostic. The cause
  still has to be found.
- **Rear distance sensor.** No echo in any of the 264 still rows and `rear_ok=0%` in READY. Backward moves stay blocked
  until it reads.
- **Reader limit.** The remote reader sees only a 384-byte tail. The `DECKAI_TINYROVER_OVERLAY` start line, any
  `DECKAI_TALK_WARM state=released why=rover` line and most of READY 3/6 were not read. The pre-install captures held
  only WATCHER, KEEP and Talk lines, so the station, link and frame state before the install comes from the same
  station process's lines (STATION `started=` 15:12:28Z, RECEIPT at 15:12:32Z).
- **Not read on the Deck.** The receipt `state/stage-b/shadow-diag-<nonce>.json` and the last row of
  `still-diag-<nonce>.jsonl` stay on the SSD store. Reading them needs a later read-only op; the SHADOW line already
  carries `actions_sent=0`.
- **Nonce used.** `763a0823…` is claimed on the SSD. A new run needs a new nonce in a new package, or the owner's tap on
  the Learn page.
