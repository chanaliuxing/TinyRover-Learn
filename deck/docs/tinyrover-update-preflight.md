# TinyRover-only update (c2d72cf) for the live Deck release: preflight receipt

Status: preflight only, 2026-12-24, in the Linux builder VM with the VM TEST signing key. No production signing, no
Deck install, no reboot, no calibration, no flashing, no motion command. `--no-remote-drive` is unchanged everywhere
(the station's argv is not touched by this update).

Redaction: commits, file names, hashes, sizes, test counts and log lines only. No keys, tokens, frames, voice data or
models. Host paths are written `<vm>`. The stored frames used in section 5 stayed in the VM and were deleted after the run.

## 1. What was missing on the live release

Live Deck: pinned Home `435d0b6` (release `bcc95713a01d`) plus the signed stage-b overlay built from DeckAI `5dc3480`
(worker manifest `2d51d9af92d3`). Live overlay members do **not** include `tinyrover_live.py` or `tinyrover_pipeline.py`.

`git merge-base 5dc3480 1a35e1f` = `004544e` (the rover merge already in batch 9). Missing from `5dc3480`: all ten
commits `004544e..1a35e1f` (TinyRover-Learn `deck/deckai-side` `c2d72cf`):

| Area | Files |
|---|---|
| Live camera view on the approved model | `tinyrover_live.py` (new), `learn_panel.py`, `test_tinyrover_live.py`, `test_tinyrover_live_model.py`, `test_tinyrover_live_model_vm.py` |
| Training pipeline (human-only intake view, dedup, Deck check, automatic shadow run) | `tinyrover_pipeline.py` (new), `tinyrover_learn.py`, `tinyrover_station.py`, `test_tinyrover_pipeline.py`, `tools/tinyrover_pipeline_vm.py` |
| Watcher END lines, planned stop = success (`SuccessExitStatus=143`) | `tinyrover_station.py`, `tinyrover_keep.py`, tests |
| Overlay members | `build_tinyrover_overlay.py` (`MODULES` += `tinyrover_pipeline.py`, `tinyrover_live.py`) |
| Docs, sync tool | `docs/tinyrover-*.md`, `tools/sync_tinyrover_repo.py`, `tools/tinyrover_record_loop.py` |

Unchanged: `rover_ble.py`, `tinyrover/lock.json`, `tinyrover/source.json` (pinned `fec654b`), `tinyrover/deck-native.patch`,
`shadow-diag/` scripts.

## 2. Candidate branch `rover/update-c2d72cf` (base `5dc3480`)

| Commit | What |
|---|---|
| `dc9cfce` | merge `1a35e1f`. Conflicts: `home_standby.py` (kept batch 9's packed shadow modules, added `tinyrover_pipeline.py`), `tinyrover_station.py` + test (kept `CPUWeight=1 IOWeight=1`, added `SuccessExitStatus=143`). `OVERLAY_LIMIT` stays batch 9's 1.5 MiB. |
| `f8137b5` | **fix**: a watcher started by the older release kept its old argv (`--data captures/`) until its next natural stop. `watch.json` now records `WATCH_VERSION = 2`; a running watcher without it is stopped once (`by=update`) and started again in the same sync. The station is not touched. |
| `8f98667` | Live button `LIVE_OPEN` in batch 9's 48 px row; the live-view tests count only the picture's runs (home_theme draws shapes as BGRX runs too). |
| `deeb3e6`, `b51103f` | **fix**: in Home's stage-b overlay `import tinyrover_live` failed (`ModuleNotFoundError: tinyrover_shadow_diag`, carried only under `shadow-diag/`), so the live view would stay on "loading". It now falls back to the archive's `shadow-diag/`. The full Home packs `tinyrover_live.py` and `tinyrover_shadow_diag.py`. New test: import from the overlay layout. |
| `38fdea3` | the renewal prints `DECKAI_TINYROVER_WATCHER_END ... by=update` also on Home's first sync. |

Talk, keys, Home screen and voice files: no change. In the packed overlay (below) every member except the four
TinyRover modules is byte-identical to the live `5dc3480` package.

## 3. Packed overlay (VM, test key)

Built as the live package (`--mode stage-b --worker <2d51d9af92d3 folder> --mouth-bank` and the same nine
`--talk-setting` values), without the live build's one-shot talk probe and log replay orders.

| | candidate (`38fdea3`) | prior (`5dc3480`, same flags) |
|---|---|---|
| app.pyz bytes | 6,180,208 | 6,157,452 |
| bytes besides the worker (limit 1,572,864) | 752,613 | 729,857 |
| members | 89 | 87 |

Diff against the live package: added `tinyrover_live.py`, `tinyrover_pipeline.py`; changed `learn_panel.py`,
`tinyrover_keep.py`, `tinyrover_learn.py`, `tinyrover_station.py` (and `worker/manifest.sig`, test key only); 82 members
byte-identical; dropped only the live build's one-shot `talk_probe*`, `probe_mic.py`, `talk-probe.json`,
`talk-log-replay.json`. Every `.py` member equals the commit's blob. `tinyrover/source.json` names `fec654b`.
Worker `app.pyz` sha256 `8e068045…98c5` = the live worker. No image, key, token, model or audio member; no private
key or JPEG bytes in any member.

## 4. Tests (VM, pinned host `fec654b` + patch, test venv with TensorFlow)

All pass on `38fdea3`: `test_tinyrover_` body 9, keep 31, learn 25, live 15 (1 skip: the long real run, run separately),
live_model 16, overlay 36, pipeline 24, probe 7, ready 14, restart 37, service 38, shadow_diag 9, shadow_order 11,
station 42, still 12; `test_rover_ble` 9, `test_learn_panel` 27; shared with Talk/Home: `test_home_standby` 15,
`test_home_screen` 46, `test_ui_tokens` 12, `test_muse_setup` 23, `test_sd_model_cleanup` 19, `test_sensevoice_assets` 11.
`tools/tinyrover_pipeline_vm.py`: **PASS 32/32** (two trained rounds, kills at each stage, approve / roll back,
worse candidate not promoted).

Release flow in the VM (`ssh_release` deploy endpoint, test key), station pid unchanged throughout:

```
install candidate  PASS  station pid=733974  watcher started (version=2)  TALK_SETTINGS (unchanged values)
install prior      PASS  (rollback) station pid=733974 watcher pid kept
install candidate  PASS  watch.json without version (as the live release writes it):
  DECKAI_TINYROVER_WATCHER_END pid=749135 result=clean status=na by=update up_s=405 next=restarted
  DECKAI_TINYROVER_STATION unit=active pid=733974 ... remote_drive=off
  DECKAI_TINYROVER_WATCHER unit=active pid=761781 net=private     watcher argv --data <store>/state/intake/data
```

One deploy sent about 90 s after the previous Home start was refused before any change (`UNKNOWN`, intent cleared by
`reconcile`, state unchanged); the same deploy passed once Home had settled. On the Deck: deploy only when settled.

## 5. Pipeline to a verdict with the approved model and the live view (VM, no drive)

The pipeline store above ended with job `2c6589277f40` approved (review 6, `approve`, Deck check `pass`). The real
worker (`tinyrover_live.py --store`, TensorFlow) judged **stored frames** from the VM evidence store (one recorded round,
6082 frames with their own sensor rows, a read-only copy inside the VM), served by a loopback console (GET only); the
Learn page published the pointer with the real `tinyrover_pipeline.verdict` and drew every record.

```
first live 7.5 s   90 s   predictions=786   distinct frames judged on the page=425   switches=0
model on every judged frame: approved 2c6589277f40 (weights 0ccdcced2262)
raw top-1 L (左转) 14.4%  -> shown STOP (低于 80.0% 置信)   picture runs drawn=403
page: 【实时】 判断：停止 · 【已批准模型】任务 2c6589277f40 · 权重 0ccdcced2262 · 标签版本 5bf69f53220f（295 个标签）· 第 6 次审核 · 批准
requests GET /:1 GET /state:1667 GET /image:791   other methods/paths: none   action_commands_sent=0
```

The stored round is the VM's synthetic rover (one static picture), so the verdict is STOP by the filter; a confident
L/R needs real frames on the Deck.

## 6. Install effects on the Deck (expected)

- microSD (installer only): `~/.deckai-managed/cache/versions/<manifest sha>/` (app.pyz ~6.18 MB + manifest + sig),
  managed state and the release receipt. The worker `2d51d9af92d3` is already there (not written again). `talk.json`
  is not rewritten (same values). Release prune may remove versions no longer named.
- SSD store: `state/watch.json` (+ `version`), `state/intake/` (view of tapped rounds: hard links plus small
  events/labels copies), `tmp/live/` (two scripts, ~60 KB, when the live view opens). `/run/user/<uid>/tinyrover-live/` is RAM.
- Restarts: Home once (installer). Watcher once (`by=update`, ~60 s after Home starts). Station: none.

## 7. Deck receipt: the 52f0f5ee install (2026-12-24)

Real Deck, one signed install of the overlay packed from `fb4d6e322678bd243f705952cf6c7d5c8af63e07` (branch
`rover/update-c2d72cf`), installed once as the owner allowed. No reboot, no explicit station restart, no motion
command, no flashing; `--no-remote-drive` unchanged. Redaction as above, plus: the Deck boot id is `<BOOT12>` (one
boot throughout), LAN and rover addresses are `10.0.0.x`, link epochs and installer job/invocation ids are left out.
Source: text-only journal tails read remotely (last 384 bytes per poll, about every 12 s), so lines can be missed;
"not seen" below means not in those tails, not absent on the Deck.

### 7.1 Install (host side)

| Item | Value |
|---|---|
| Upload start / first response | 23:37:14Z / 23:38:29Z (74.7 s) |
| Installer result | `ACCEPTED PASS` (`source_status` PASS) |
| Release before | `30bfe2d19b41f5c5addb7275eae79cd692fa32ef3b9453cd17cb7d8c08925ee9`, health HEALTHY |
| Release after | `52f0f5ee81f7be52e6fe63ac1a3c5b733afc94ff30a64a940ba32882d7239824`, health HEALTHY, same boot, new Home pid and invocation |

### 7.2 Journal lines after the install (Home started about 23:38:3xZ)

```
DECKAI_TALK_SETTINGS fast_clips=1 filler_cue=True first_steps=2 mouth_tail_ms=120 ref_seconds=2.5 short_reference=True speech_speed=0.72 steps=3 tts_threads=3 logged=23:38:46Z
DECKAI_MUSE_WORKER ready logged=23:38:46Z
DECKAI_RELEASE_PRUNE kept=7 removed=1 freed_mib=7 free_mib=1758 logged=23:38:47Z
DECKAI_TINYROVER_WATCHER_END boot=<BOOT12> pid=1217863 result=exit-code status=143 by=update up_s=729 next=restarted logged=23:39:36Z
DECKAI_TINYROVER_STATION boot=<BOOT12> unit=active pid=1137504 started=1798152922 bind=10.0.0.x:8765 remote_drive=off logged=23:39:36Z
DECKAI_TINYROVER_WATCHER boot=<BOOT12> unit=active pid=1247310 started=1798155576 net=private logged=23:39:36Z
DECKAI_TINYROVER_FRAME n=1 session=1877693533 seq=4 sha256=5ddd2f85703b91fd bytes=2555 active=STOP match=ok first_frame_ms=25081 logged=23:39:36Z
DECKAI_TINYROVER_FRAME n=2 session=1877693533 seq=6 sha256=0293696fcbc668cb bytes=2588 active=STOP match=ok logged=23:39:36Z
DECKAI_TINYROVER_FRAME n=3 session=1877693533 seq=9 sha256=c3b5ded36d6dbf35 bytes=2607 active=STOP match=ok logged=23:39:36Z
DECKAI_TINYROVER_SESSION pid=1137504 session=691340697 seq=5679 active=STOP fresh=fresh logged=23:39:36Z
DECKAI_TINYROVER_RECEIPT boot=<BOOT12> pid=1137504 at=2026-12-24T22:55:48Z session=1877693533 accepted=3 frames=4:5ddd2f85,6:0293696f,9:c3b5ded3 active=STOP match=ok logged=23:39:36Z
DECKAI_ROVER_PAIR_READY wifi=stored bluetooth=on logged=23:39:36Z
DECKAI_TINYROVER_READY 1/6 dist front_ok=100% min=0.1m med=0.1m rear_ok=0% min=na med=na bad=no_echo logged=23:43:36Z
DECKAI_TINYROVER_READY 2/6 frames read=593 fps=10.0 fresh=100% windows=542 pass_move=100% pass_stop=100% seen=99% logged=23:43:48Z
DECKAI_TINYROVER_READY 3/6 link drops=3 in_min=48 per_h=3.7 imu_ok=100% imu_drop=0% tilt=0% impact=0% logged=23:44:00Z
DECKAI_TINYROVER_READY 4/6 picture mean=127/255 contrast=38 kb=2.7 view=ok logged=23:44:12Z
DECKAI_TINYROVER_READY 5/6 disk used~0.4GB per_day~4.4GB pictures~76k runs=20/20 free=49GB logged=23:44:24Z
DECKAI_TINYROVER_KEEP pass=ok bench=20/448MB repeat=0/0MB shadow=0/0MB accepted=0/0MB unknown=0/0MB models=0/0MB deleted=none stuck=0 left=0
DECKAI_TINYROVER_READY 6/6 verdict good=STOP,L,R blocked=F,FL,FR:front_close;B,BL,BR:rear_no_echo run=bench_not_trained logged=23:44:36Z
DECKAI_TINYROVER_STATION boot=<BOOT12> unit=inactive pid=0 started=0 bind=none:8765 remote_drive=off gate=talk_active logged=23:48:08Z
```

The station line's `started=1798152922` is 22:55:22Z, before the install: the same station process (pid 1137504) ran
across it. The three FRAME lines and the RECEIPT are the station's own first-frames record from 22:55:48Z, re-printed
at Home's start; the fresh-picture evidence after the install is READY 2/6 (593 frames read at 10.0 fps, 100 % fresh,
every STOP window passed).

### 7.3 Acceptance

| Check | Result | Evidence |
|---|---|---|
| Release health | PASS | installer `ACCEPTED PASS`, current `52f0f5ee…`, previous `30bfe2d1…`, HEALTHY, same boot; TALK_SETTINGS values unchanged; MUSE_WORKER ready |
| Station not restarted by the install | PASS | STATION pid 1137504, started 22:55:22Z, active at 23:39:36Z; SESSION and RECEIPT from the same pid |
| `remote_drive=off` | PASS | every STATION line, including the 23:48:08Z one |
| Watcher renewed | PASS | WATCHER_END pid 1217863 `by=update next=restarted`, new WATCHER pid 1247310 active, started 23:39:36Z |
| Watcher END `result=exit-code status=143` | expected, not a failure | the old watcher was started by the earlier release, whose unit had no `SuccessExitStatus=143`, so its planned SIGTERM stop left the unit failed with 143. The new watcher's unit carries `SuccessExitStatus=143`: its planned stops read `result=clean status=na` (as in the VM in section 4) |
| Fresh STOP pictures | PASS | READY 2/6 `fps=10.0 fresh=100% pass_stop=100%`; SESSION `seq=5679 active=STOP fresh=fresh`. A second SESSION seq read was not seen (it prints once per Home start) |
| No Traceback | PASS (in the tails) | none in any tail |
| Overlay line (`DECKAI_TINYROVER_OVERLAY`) | unknown / not seen in lossy tails | printed once at Home's start |
| Intake / pipeline (`DECKAI_TINYROVER_INTAKE`, `_PIPELINE`, `_VERDICT`) | unknown / not seen in lossy tails | INTAKE is printed by the watcher unit (its own journal, not Home's) and only when the view changes; PIPELINE and VERDICT only when a trained candidate exists |
| Live view (`DECKAI_TINYROVER_LIVE`) | pending owner look | printed only when the Learn page's live view is opened |

### 7.4 Talk pause of the station

| Time | What |
|---|---|
| 23:48:08Z | STATION `unit=inactive pid=0 ... gate=talk_active`: the owner was in a Talk turn (DECKAI_TALK recording, thinking, speaking; DECKAI_TALK_STEP1 turn=6 logged 23:49:14Z) |
| after | station back: unknown, not seen in the tails up to about 23:50Z |

By design (`tinyrover_station.sync_gate`, `parked_ok=True`): a warm, parked Talk worker does not stop the station. An
open Talk session does, and so do the first `ROVER_HOLD_SECONDS` (120 s) after it parks again
(`consumer_voice.park`). The next 30 s sync after that starts the station again as a new process (new pid, new FRAME
lines). Section 8 of [tinyrover-deck-deploy.md](tinyrover-deck-deploy.md) lists one `gate=talk_active` line followed
by a new station pid as not a failure.

### 7.5 Recovery after the Talk pause

Same redaction. Times are the journal's `logged=` stamps, except the port check, which was taken from the LAN side.

| Time | What |
|---|---|
| 23:48:08Z | STATION `unit=inactive pid=0 ... remote_drive=off gate=talk_active` (Talk session open) |
| to about 23:57Z | Talk turns go on (DECKAI_TALK_STEP1 turns 70 to 73, the last logged 23:56:50Z); the station stays gated |
| 23:59:34Z | port 8765 answers again (seen from the LAN) |
| 23:59:54Z | new station process, pid 1289537: three frames accepted, receipt written |
| 00:03:04Z | `DECKAI_TALK_WARM state=expired` → `rewarm` → `kept why=home-start`: the warm window ended and the AC rule warmed Talk again, parked; no station gate line followed in the tail |
| 00:04:3xZ | `DECKAI_TINYROVER_KEEP pass=ok bench=22/477MB ... stuck=0 left=0` |

```
DECKAI_TINYROVER_FRAME n=1 session=2493440747 seq=10735 sha256=0edf5ae7ce8c2c7a bytes=2793 active=STOP match=ok first_frame_ms=14283 logged=23:59:54Z
DECKAI_TINYROVER_FRAME n=2 session=2493440747 seq=10738 sha256=c3b28c816303da6a bytes=2799 active=STOP match=ok logged=23:59:54Z
DECKAI_TINYROVER_FRAME n=3 session=2493440747 seq=10742 sha256=2e2e78fd5e96b105 bytes=2799 active=STOP match=ok logged=23:59:54Z
DECKAI_TINYROVER_REJECT pid=1289537 counts=no_frame:13 logged=23:59:54Z
DECKAI_TINYROVER_RECEIPT boot=<BOOT12> pid=1289537 at=2026-12-24T23:59:54Z session=2493440747 accepted=3 frames=10735:0edf5ae7,10738:c3b28c81,10742:2e2e78fd active=STOP match=ok logged=23:59:54Z
```

| Check | Result | Note |
|---|---|---|
| New station pid (1289537, was 1137504) | expected: recovery from the Talk gate, not a restart by the install | the install left 1137504 running (7.2); the gate stopped it at 23:48:08Z and the sync started a fresh process once Talk was parked again past `ROVER_HOLD_SECONDS` |
| Fresh STOP pictures | PASS for this process | three accepted frames, each fully checked (`frame_check`: same session and epoch, fresh, STOP, image seq = state seq, unchanged state, sha256, valid JPEG, seq increasing): 10735 → 10738 → 10742 in rover session 2493440747. The earlier 5679 was another rover session (691340697); seq restarts per session, so the two numbers are not compared |
| `REJECT counts=no_frame:13` | normal startup | `/state` polls (one a second) before the rover's first frame reached the new station: about 13 s, matching `first_frame_ms=14283`. No frame was rejected by a check |
| `remote_drive=off` | not printed in this tail | the station argv is unchanged (`--no-remote-drive`); the next STATION line will show it |
| Watcher after the recovery | not seen in this tail | the watcher was stopped with the station by the gate; next WATCHER line expected |
| Continuous seq increase | not seen in this tail | next READY 2/6 expected |
| Traceback | none in the tail | |

### 7.6 The station's first quarter hour: retention pass and frame check

Same redaction. Second tail, about 00:10Z to 00:16Z.

```
DECKAI_TINYROVER_KEEP pass=ok bench=22/477MB repeat=0/0MB shadow=0/0MB accepted=0/0MB unknown=0/0MB models=0/0MB deleted=none stuck=0 left=0
DECKAI_TINYROVER_KEEP pass=ok bench=19/388MB repeat=0/0MB shadow=0/0MB accepted=0/0MB unknown=0/0MB models=0/0MB deleted=bench:4 stuck=0 left=0
DECKAI_TINYROVER_WATCHER_END boot=<BOOT12> pid=1289546 result=clean status=na by=keep up_s=932 next=cleaning logged=00:15:12Z
DECKAI_TINYROVER_WATCHER boot=<BOOT12> unit=inactive pid=0 started=0 net=private gate=cleaning logged=00:15:12Z
DECKAI_TINYROVER_KEEP pass=ok bench=19/392MB repeat=0/0MB shadow=0/0MB accepted=0/0MB unknown=0/0MB models=0/0MB deleted=none stuck=0 left=0
DECKAI_TINYROVER_READY 1/6 dist front_ok=100% min=0.1m med=0.1m rear_ok=0% min=na med=na bad=no_echo logged=00:15:48Z
DECKAI_TINYROVER_READY 2/6 frames read=578 fps=9.9 fresh=98% windows=502 pass_move=98% pass_stop=99% seen=97% logged=00:16:00Z
```

| Check | Result | Note |
|---|---|---|
| Watcher after the recovery | PASS | pid 1289546 started with the new station: 00:15:12Z minus `up_s=932` is 23:59:40Z |
| Watcher END `result=clean status=na by=keep` | expected | `tinyrover_keep.quiet_watcher` stopped it before deleting (`stop_watcher(..., "keep")`); the unit started by this release has `SuccessExitStatus=143`, so the planned stop reads `clean` (compare 7.3) |
| Watcher `gate=cleaning` | expected, short | the keep pass sets `tinyrover_learn.CLEANING` while it deletes, and `tinyrover_learn.hold` keeps the watcher off meanwhile. The pass clears it when it ends (always on an error too). The next 30 s sync then starts the watcher again without the 300 s retry wait (its last start is more than 300 s old). The restart line itself was not in this tail |
| Retention pass | PASS | idle bench pictures over their 500 MB cap go down to 80 % (400 MB): four bench rounds deleted, 477 MB to 388 MB, `stuck=0 left=0`; the next pass deleted nothing (392 MB) |
| Fresh STOP pictures | PASS | READY 2/6: 578 frames at 9.9 fps, 98 % fresh, 99 % of STOP windows passed. READY sets no limit on these; the two points below 7.2's 100 % fit the deletion pass and the watcher stop in the same minute. READY 6/6 not seen in this tail |
| READY 1/6 rear `no_echo` | unchanged | as in 7.2 (rear sensor gives no echo on the bench) |

Correction to 7.3: `DECKAI_TINYROVER_INTAKE` is printed by Home, not the watcher unit. `tinyrover_learn.hold` calls
`tinyrover_pipeline.intake` in Home's sync before the watcher may start, and the line comes once per Home start and
again when the view changes. The watcher did start, so the intake pass ran. Its line was still not in the tails.

### 7.7 Owner opens the Deck: no live view (about 01:00Z to 01:11Z, 2026-12-25)

Same redaction. Read-only journal tail, three lossy pollers (384-byte window). The times are when the poll was taken
(when a line has `logged=`, that time is given instead). No device change, install, restart or motion.

```
DECKAI_TINYROVER_REJECT pid=1433473 counts=no_frame:1 logged=00:58:50Z
DECKAI_TINYROVER_RECEIPT boot=<BOOT12> pid=1433473 at=2026-12-25T00:58:50Z session=3239777851 accepted=3 frames=45811:fda3ef6e,45814:a7fb8b5b,45817:3598d045 active=STOP match=ok logged=00:58:50Z
DECKAI_MODEL_SSD reason=ok select=ssd_in_use mount=mounted labels=DECKAI_EFI,DECKAI_ROOT,efi,esp,home,rootfs,var-A,var-B blocks=mmcblk0,nvme0n1
DECKAI_SCREEN off why=idle wake_ms=39 mode=bl+fbblank logged=01:04:24Z
DECKAI_HOME_FOREGROUND leased-unconfirmed
DECKAI_TALK_WARM state=rewarm why=ac
DECKAI_TALK_WORKER id=2d51d9af92d3 start=warm
DECKAI_TALK_WARM state=kept why=home-start
DECKAI_TALK_MIC_OPEN ms=32 mode=kept logged=01:05:29Z
DECKAI_TALK_CUE hum=cached ms=9 logged=01:05:33Z
DECKAI_TINYROVER_KEEP pass=ok bench=21/429MB repeat=0/0MB shadow=0/0MB accepted=0/0MB unknown=0/0MB models=0/0MB deleted=none stuck=0 left=0
```

The path to the live view, read from the shipped code: Home 435d's own Settings page, then the overlay `fb4d6e3`.
The overlay carries `models_panel.py` and `learn_panel.py`:

| Step | zh | en | Hidden when |
|---|---|---|---|
| Settings, left column | 设置 → 关于本机 | Settings → About | never |
| Card | 模型 | Models | never |
| Top right of the Models page | 教小车 | Teach rover | `tinyrover_station.pairing_ready()` is false (Stage A full PASS and the key file, set by the station sync); or the Models page shows an SSD button instead |
| On the Teach page | 影子结果 | Shadow results | a recorder command is busy, a place is open for recording, or the clip list is open |
| On the shadow results | 实时画面 | Live camera | a recorder command is busy |

The earlier wording "Settings → Models" left out the 关于本机 / About step. Do-not-disturb, the approved model and
a running Talk do not hide any button. Starter is the first point where Talk, heat, space, the camera and drive
proof come in. It runs only once 实时画面 has been tapped.

| Check | Result | Note |
|---|---|---|
| Release | 52f0f5ee (install receipt 7.1) | no OVERLAY or version-path line in these tails |
| Station | running, pid 1433473 (new since 7.6) | fresh receipt in rover session 3239777851: three accepted frames, STOP, `match=ok`. `no_frame:1` is the normal startup poll. The receipt lines (`logged=00:58:50Z`) are printed once per Home process, so Home started again at about 00:58:50Z. The boot did not change |
| S3 frames, READY 2/6 | not in these tails | only the receipt above |
| Live view | not started | no `DECKAI_TINYROVER_LIVE` line at all |
| Where Home was | Settings → About → Models, with the Teach page closed | `DECKAI_MODEL_SSD` is printed only by `models_panel.poll`, at most once a minute. Home calls that only while the Models tab is on screen, and it returns at once while the Teach page is open. The line came back about once a minute from 01:00Z to 01:04Z |
| Screen | dark at 01:04:24Z, `why=idle` | no input for `IDLE_AC` 300 s on AC (120 s on battery). The last touch was then at about 00:59:24Z, or at about 01:02:24Z on battery |
| Talk | parked again, `rewarm why=ac`, at about 01:05Z | no `released why=rover`: nothing asked Talk to give way to the live worker |
| Predictions, model | none | no live worker ran, so there is no approved or diagnostic judgement to report |
| Watcher | no WATCHER or WATCHER_END line in these tails | the last one seen is 7.6's `gate=cleaning` (00:15:12Z) |
| Gates | none printed | no talk_active, cleaning, DND or thermal line |
| Retention | `KEEP pass=ok`, 429 MB bench, nothing deleted | |
| Traceback or error | none | |

Why the owner saw no live view: in this window the live view was never opened. Home stayed on the Models page and
did not open Teach rover. A refusal would not be visible here either, because the live Starter printed nothing
when it refused (talk, link, gate, busy...). That one line is added on `tinyrover/live-refusal-line`, not installed.

The Codex question, checked against `fb4d6e3`'s own `consumer_voice`:
- `runtime_gate` (no `parked_ok`) asks a parked Talk to go (`talk-release`) and refuses the first start with "talk".
- Talk then logs `released why=rover` and plans its rewarm `REWARM_ROVER_GAP` = 300 s later.
- The page tries again every 10 s, so Talk does not come back before the next try.
- A warm start never stops the rover's units (`launch(yield_rover=not warm)`).

Open point, not a fix: the live view and the 2-minute 试看 are both watch-only. They still go dark after 300 s on
AC and 120 s on battery with no touch (`home_screen` counts only input and Talk).
