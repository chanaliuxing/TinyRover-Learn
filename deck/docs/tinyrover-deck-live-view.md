# TinyRover live camera view on the Deck: build and test receipt

Status: built and tested in isolation (Windows dev checkout and the Linux test VM) on 2026-12-24. **Not installed on the
Deck.** No signing, no package, no Deck or station restart, no flashing, no calibration, no motion command. Owner task
1 relayed by Codex: the Deck shows the CoreS3 camera view locally and continuously, with the Donkey model's judgement
over its nine actions for each frame.

Redaction: no frames, no IP addresses, no keys or tokens. Every picture in the tests is synthetic (a solid colour with
moving bars, or a byte pattern); no real camera frame was used or stored. Host paths are written `<vm>`.

## 1. What was built

| Piece | File | What it does |
|---|---|---|
| Worker | `deckai-linux/tinyrover_live.py` (run with the TinyRover env's python) | Reads the station's loopback console only, through `tinyrover_shadow_diag`'s guarded console (GET `/`, `/state`, `/image`; any other method or path raises before it is sent). Judges each new, hash-verified, fresh frame with the diagnostic weights (`diagnostic weights - not a real-car model`, untrained, seeded, weights sha `6e976488e1d2`). Keeps one 160x120 grey thumbnail in `/run/user/<uid>/tinyrover-live/frame.bin` (mode 0600, rewritten in place by rename, removed from the record at the end). No JPEG is written, nothing goes on the network. It keeps running through a dropped stream and ends when the page stops watching (20 s), after its seconds (max 3600) or when its unit stops (Talk stops every `deckai-tinyrover-*` unit). |
| Starter | `tinyrover_live.Starter` (Home side, stdlib) | Starts the worker as the transient unit `deckai-tinyrover-live.service`, through the shadow diagnostic's own gates (`ShadowDiag.reason`: Talk idle, heat, space, `drive=false`, the station's `--no-remote-drive`, camera live) and unit options. Refuses while a shadow diagnostic runs. |
| Page | `deckai-linux/learn_panel.py` | Teach the rover → 影子结果 → **实时画面**. Draws the picture (480x360) with `fill()` runs only, so it works with the pinned Home's renderer, and beside it for that frame: 判断 (the filtered decision, Chinese), the raw top-1 and its confidence, 帧号 (frame seq), the frame count, the session, the picture check, 【实时】/【画面过期】/【离线】, the drop and recovery counts and 【诊断权重 / 非实车模型】 with the weights sha. Reads at most five pictures a second, restarts a gone worker at most every 10 s. |
| Package | `deckai-linux/build_tinyrover_overlay.py` | Every stage-b package now carries `tinyrover_live.py` as a module and as `shadow-diag/tinyrover_live.py`. |

STOP filter (`tinyrover_live.stop_filter`): the decision shown is 停止 unless the frame is live, the raw top-1 is at
least `donkey_replay.CONFIDENCE` (0.80) sure and the pinned `policy.allowed` passes that move on the frame's own sensors
(IMU, tilt, impact, front/rear ToF, sonar). The reason is shown: low confidence, sensor block, sensor reading
incomplete, stale picture, stream cut. A record older than 5 s never shows a move.

Label mapping: STOP 停止, F 前进, B 后退, L 左转, R 右转, FL 前进左转, FR 前进右转, BL 后退左转, BR 后退右转 (the same
table as the shadow diagnostic and its Learn page results, checked against the pinned `policy.ACTIONS`).

## 2. Tests

Code under test: the commit named in section 4. Pinned host: TinyRover-Learn `fec654b` host/ with DeckAI's
`tinyrover/deck-native.patch` applied, in `<vm>`; numpy, pillow and tensorflow 2.20 from the VM's test venv.

| Test | Where | Result |
|---|---|---|
| `test_tinyrover_live` (14: label mapping, STOP filter with a stub and with the pinned `policy.allowed`, record format, a 130 s run on a sped-up clock with a 15 s console cut then 5 s of expired frames, the end when nobody watches, the page in four languages, marks, worker restart, redraw only on a new frame, picture runs bounded) | Windows (no numpy: 3 skipped) and VM | PASS |
| `test_learn_panel` (27, one updated for the new 实时画面 button) | Windows and VM | PASS |
| `test_tinyrover_shadow_diag`, `test_tinyrover_shadow_order`, `test_tinyrover_overlay` | VM | see section 3 |
| Real run, 125 s (`TINYROVER_LIVE_SECONDS=125`) | VM | PASS (section 3) |

Sped-up 130 s run (fake clock, in-process console, synthetic frames at 10/s): `seconds=130`, more than 1000
predictions, `stalls=1 recoveries=1`, longest stall 20 s; the reader saw `live` before the cut, `offline` during it,
`stale` on the expired frames and `live` again after; 停止 was shown in every non-live sample and for every low-confidence
or sensor-blocked frame; B (rear no echo) never passed the filter; frame numbers only went up; the last picture stayed
on screen, dimmed, through the drop; events `started, stream_stalled, stream_recovered, summary`; the record kept no
picture at the end.

## 3. The real 125 s run in the VM

The real worker as a subprocess (the CLI, the diagnostic weights on tensorflow), a fake HTTP station with synthetic
JPEG frames at 10/s, and the real page code reading the record every 0.2 s and drawing it on each change. At 40 s the
station's port was closed for 12 s, then opened again on the same port. The VM was shared with other jobs (load about
6 on 3 vCPUs), so its rates are lower than the Deck's.

```
seconds=125.1 ended=seconds predictions=488 stalls=2 recoveries=2 longest_stall_s=12.33
by_raw_top1 F:481 FL:7   by_filter low_conf:488   (every frame shown as 停止: the untrained weights are never 0.80 sure)
requests GET /:197 GET /state:1142 GET /image:570   action_commands_sent=0   station saw no other method or path
events started, stream_stalled, stream_recovered, stream_stalled, stream_recovered, summary
page: first live at 12.1 s (the model loads first; marked offline/restarting until then)
      before the cut live+stale, 90.4% live; during the cut offline only; after it live+stale, 98.6% live
      598 reads, 427 draws, mean draw 25.6 ms, slowest 147.8 ms; at most 4000 picture fills a draw
model diagnostic weights - not a real-car model, sha 6e976488e1d2
```

The second stall is the 12 s cut. The first is a gap of just over 1 s in judged frames while the shared VM's CPU was
busy, before the cut; the page showed 【画面过期】 for it and recovered by itself. GET `/` is fetched again after each
failed request during the cut (the console token is refreshed), hence 197.

## 4. Commits and gaps

DeckAI `tinyrover/deck-side` and TinyRover-Learn `deck/deckai-side`: the commits are given in the task report.

Gaps, not done here:
- **Not on the Deck yet.** It needs a signed stage-b overlay with this commit (a Home restart). Deck rates (the shadow
  diagnostic judged about 9.5 frames a second), the draw cost on the Deck's CPU and the real picture are unmeasured.
- **Grey picture.** The pinned Home gives a panel only `fill()`, so the picture is a 160x120 grey thumbnail drawn as runs
  of one grey (coarser grey levels when a busy picture would need more than 4000 fills). Colour or a full-size picture
  needs a blit in a new Home.
- **Camera rotation.** The thumbnail is turned 180 degrees only when the station's `/state` says `camera_rotation=180`,
  which the pinned station reports only during a capture. A `Rover-` car outside a capture shows its raw orientation.
- **Diagnostic weights only.** Untrained weights are never 0.80 sure, so every live frame shows 停止 (low confidence).
  A trained candidate's weights are not wired into the live view. (Since done: the live view now judges with the
  approved model when there is one, see [tinyrover-live-approved-model.md](tinyrover-live-approved-model.md).)
- While the view is open its unit counts as a running TinyRover unit, so Stage A provision or acceptance waits.
