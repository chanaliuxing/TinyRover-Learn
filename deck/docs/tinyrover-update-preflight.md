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
