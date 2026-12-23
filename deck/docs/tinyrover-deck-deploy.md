# TinyRover on the Deck: deploy and acceptance of the rover fixes (signed overlay + one shadow diagnostic)

Status: offline preparation only. Nothing in this document has been run on the Deck. Every install, signing step and
order needs the authorisations marked **[OWNER]** below.

Scope: the Deck-side TinyRover fixes on `tinyrover/deck-side` (look-back paging in `learn_panel.py` and
`tinyrover_shadow_order.Follow`, the whole STILL / STILL_TOF / STILL_BAD lines) reach the Deck inside the next signed
stage-b overlay (batch 9, which merges `tinyrover/deck-side`). The same package may carry one signed order,
`--shadow-diag NONCE BOOT12`, so that one still read (30 s) and one diagnostic shadow run (120 s) start by themselves
after the install, with no owner tap.

Labels: **[code]** verified from code (file:line on `tinyrover/deck-side` at 004544e), **[logs]** verified from Deck
journal or install records, **[inferred]** reasoned, not observed. Hashes of manifests, apps and boots are left out on
purpose; the lead keeps the full values in the private release record (`<local deploy dir>`).

## 1. What is live on the Deck now

| Item | Value | How it was checked |
|---|---|---|
| Release | batch 8b stage-b overlay, the lead's recorded manifest | read-only `probe` 2026-12-22: status PROBE, health HEALTHY, `current` = `live.version` = the recorded 8b manifest [logs] |
| App / size | the recorded 8b app.pyz, 5,809,385 B | `live-install/intent.json` [logs] |
| Source | `d3da021` | `live-install/intent.json` source [logs] |
| Voice worker | built from `24fde57`, carried in the overlay (`worker/`) | lead's record; `DECKAI_MUSE_WORKER ready` after install [logs] |
| Base Home | pinned Home `435d0b6` (`base-home.json`), run from its own unchanged archive | `tinyrover_overlay.py:1-5`, `home_recovery.pinned_home` [code] |
| Install result | ACCEPTED: PASS, fresh invocation, same boot | `live-install/observation.json`, `first-response.json`, `after.json` [logs] |
| Boot | unchanged since the 8b install (probe boot = install boot) | probe vs `intent.json` boot [logs] |
| Orders in 8b | none: 8b carries `talk.json` only, no `tinyrover-shadow-diag.json`, no `tinyrover-restart.json` | zip listing of the signed 8b app.pyz [logs] |
| Earlier signed shadow run | batch 6 carried one `--shadow-diag` order and it ran on this same boot (STILL, then SHADOW `actions_sent=0`, `by_action=STOP:1088`) | batch 6 after-install journal [logs] |

Consequence: the batch 6 nonce is used for ever (its claim file is on the SSD); the next order needs a new nonce.

## 2. The overlay update mechanism

The "overlay" is a small signed app.pyz (`tinyrover_overlay.py` as `__main__`) installed by the normal managed
release controller over the signed Wi-Fi forced command. It is not a separate SSD channel.

- **Where the package is stored: the microSD, not the SSD.** [code] The endpoint uses `Path.home()/.deckai-managed`
  (`ssh_release.py:597-602`); the controller's cache is `~/.deckai-managed/cache/versions/<manifest sha256>/`
  (`managed_release.py:127`, `app_release.py:99,138-161`). The deckai home is on the SD's second partition
  (`model_storage.py:444`; `release_prune.py:1-6` "so the SD filled up"; the batch 6 approval in
  `tinyrover_shadow_order.py:3` speaks of "the one SD write that the batch install makes anyway").
- **What one install writes, all on the SD** [code]:
  - `~/.deckai-remote/upload-*` (temp, removed at the end; `ssh_release.py:604`), `active.json` (intent) and
    `receipts/<job>.json` (`ssh_release.py:380-403, 497-505`);
  - `~/.deckai-managed/cache/versions/.stage-*` → `versions/<manifest>/{manifest.json,manifest.sig,app.pyz}`
    (`app_release.py:149-161`), `cache/state.json`, `managed.json` (`managed_release.py:177-191`);
  - after settling only: the carried voice worker into `versions/<worker>/` and the pointer
    `~/.config/deckai/consumer-worker` (`tinyrover_overlay.py:203-235`), `~/.config/deckai/talk.json` only when its
    content changes (`tinyrover_overlay.py:269-278`), and `release_prune` deleting superseded releases
    (`tinyrover_overlay.py:338-355`).
  - Nothing of the rover order is written to the SD: its claim, scripts and logs go to the SSD store (section 4).
- **Which process restarts.** Only the Home user unit `deckai-app.service` (`managed_release.py:19, 92-93`):
  `systemctl --user restart deckai-app.service`, once in `trial` (`managed_release.py:177-191`). A second restart
  happens only when the live check fails (`restore`, `managed_release.py:163-176`). [code]
- **How long.** The new process must answer the health-socket challenge twice, with the same PID and invocation, within
  `LIVE_READY_SECONDS = 110` (`managed_release.py:22, 103-118`). The 8b install took 126.7 s from upload start to the
  PASS reply, upload included [logs]; the screen-dark part is the restart plus Home's start, a few seconds to tens of
  seconds [inferred, not measured separately].
- **Trial, settle, live check, rollback** [code]:
  1. `deploy` refuses during safe mode, a pending model change, or an unsettled intent (`managed_release.py:197-208`).
  2. `cache.activate` copies and verifies the bundle, then runs the new app's `--healthcheck` (preflight) before any
     restart (`app_release.py:137-142, 144-165`). A preflight failure restarts nothing.
  3. `trial` writes `pending={target, phase: trial, boot}`, restarts the unit, and checks it live with a fresh
     invocation (`managed_release.py:177-191`). `launch` runs the pending target only on the same boot
     (`managed_release.py:280-306`), so a reboot mid-trial returns to the old release.
  4. Live check passed: `managed.json` = `{current: new, previous: old, pending: null}` — this is "settled"
     (`tinyrover_overlay.py:181-184`, `tinyrover_shadow_order.py:124-126`).
  5. Live check failed: `restore` restarts the previous release and returns `ROLLED_BACK` (one more Home restart).
  6. The host side (`one-wifi-release-v2.py`) accepts only PASS + `current` = new on a fresh same-boot probe with a new
     invocation; else UNCONFIRMED / INDETERMINATE.

## 3. The station and watcher during an overlay install

- **The install itself does not restart the station or the watcher.** [code + logs] Both are transient user units made
  with `systemd-run --user --unit deckai-tinyrover-{station,watch}.service` (`tinyrover_station.py:133-160`), i.e.
  their own units and cgroups, not part of `deckai-app.service` (whose `KillMode=control-group` covers only its own
  cgroup; `deckai-linux/systemd/deckai-app.service`). The new Home's sync leaves an active station alone when its
  command line is unchanged (`tinyrover_station.py:745-747`) and never compares the watcher's command
  (`tinyrover_station.py:779-790`). The station's command does not name the release; it is unchanged from `d3da021`
  to `004544e` (`git diff d3da021 004544e -- deckai-linux/tinyrover_station.py` is empty). Logs of the 8b install: the
  first STATION line after the restart shows the pre-install PID and start time, the WATCHER line likewise.
- **But Home's start does stop the station once, indirectly** [logs + code]. Since 8b, Home parks a warm Talk session
  at start (`DECKAI_TALK_WARM state=kept why=home-start`). Talk starting calls `yield_to_talk`, which stops every
  `deckai-tinyrover-*` unit (`tinyrover_service.py:961-975`). The next sync sees `talk_active`, asks Home to release
  the parked worker (`tinyrover_service.py:203-215`), and starts a fresh station. Observed after the 8b install:
  `STATION ... unit=inactive ... gate=talk_active`, `DECKAI_TALK_WARM state=released why=rover`, then a new station
  PID about 30 s later. So "station not restarted" is true of the installer, not of the whole Home start.
- `--restart-station` (member `tinyrover-restart.json`) is the only order that restarts the station on purpose
  (`tinyrover_overlay.py:111-116`, `tinyrover_restart.py:1-21`). Do not add it for this deploy.
- A restore overlay stops both units (`tinyrover_overlay.py:374-381, 442-443`); a stage-b overlay never does.

## 4. The auto-trigger: `--shadow-diag NONCE BOOT12`

Builder: `build_tinyrover_overlay.py:150-156` adds the member `tinyrover-shadow-diag.json` =
`{"nonce": 8-32 lowercase hex, "boot": 12 hex}` (checked by `tinyrover_restart.check_order`,
`tinyrover_restart.py:49-54`). Every stage-b package already carries `tinyrover_shadow_order.py` and
`shadow-diag/{tinyrover_shadow_diag,tinyrover_still}.py` (`build_tinyrover_overlay.py:51-52, 121-123`); without the
member nothing runs until a tap. The thread starts at `--serve` (`tinyrover_overlay.py:397-404, 444-446`).

Gates, in order (`tinyrover_shadow_order.py:190-239`) [code]:

| Step | Check | On failure (final word, journal line) |
|---|---|---|
| 0 | member valid, at most 256 B | `DECKAI_TINYROVER_DIAG REFUSED:invalid_order` |
| 1 | settled: `managed.json` current = this release, pending null, polled every 10 s for up to 600 s | `REFUSED:not_settled` |
| 2 | `boot_id()[:12]` = the order's boot | `REFUSED:wrong_boot` |
| 3 | claim `<store>/state/stage-b/shadow-diag-<nonce>.json`, `O_CREAT|O_EXCL|O_NOFOLLOW`, 0600, fsynced | file exists: `DONE_BEFORE`, silent |
| 4 | up to 600 s, every 10 s: station runtime gate (safe mode, Talk idle, real-temperature limit, space; `tinyrover_station.py:94-96`), `state/station.json` argv has `--no-remote-drive`, the console token exists, `GET /state` answers, `drive` is `false`, `camera` is `live` (`tinyrover_shadow_order.py:149-176`) | `GAVE_UP:<reason> waited=600` |
| 5 | no other run (tapped) holds the lock | `GAVE_UP:running` |
| 6 | still unit 30 s, then the gates again | `GAVE_UP:<reason> after=still` |
| 7 | shadow unit 120 s | PASS (no DIAG line) |
| any | exception | `DECKAI_TINYROVER_DIAG nonce=<8> FAILED:<ExceptionName>` |

- **Retry or final?** Final. Once claimed (step 3), any GAVE_UP or FAILED is written into the receipt and the same
  nonce never runs again: a later Home start on the same boot ends at `DONE_BEFORE`, on another boot at
  `REFUSED:wrong_boot`. Before the claim (steps 0-2) nothing is written; the refusal repeats at every Home start
  with the same package [code]. Rover off or camera not live for 10 min → `GAVE_UP:camera_<state>` or
  `console_unavailable` / `remote_drive_unproven`, final. A new try needs a new package with a new nonce, or the
  owner's tap on the Learn page (`ShadowDiag.rerun`, same gates, no receipt).
- **What it writes, all in the SSD store** (`<store>` = `model_storage.tinyrover_store`, the bound SSD folder seen as
  `/var/lib/deckai/tinyrover`; `tinyrover_service.py:246-251`) [code]: the claim/receipt (state: claimed → still →
  shadow → PASS or GAVE_UP/FAILED, `tinyrover_shadow_order.py:128-147, 268-287`); the two scripts in
  `<store>/tmp/diag-<nonce>/` (0600); `<store>/logs/still-diag-<nonce>.jsonl` and `shadow-diag-<nonce>.jsonl`. Home's
  journal gets short ASCII lines only, no frames. Nothing on the SD.
- **It sends no actions** [code]. Both scripts allow only `GET /`, `/state`, `/image` and raise before sending
  anything else (`tinyrover_shadow_diag.py:9, 65`); `action_commands_sent` counts every non-GET request
  (`tinyrover_shadow_diag.py:147`, `tinyrover_still.py:71`) and the scripts exit 3 if it is not 0
  (`tinyrover_shadow_diag.py:209`, `tinyrover_still.py:113`). The station runs with `--no-remote-drive`
  (`tinyrover_station.py:143`), and the gate refuses unless the station's own argv proves it and `/state` says
  `drive=false`. The model is untrained diagnostic weights, labelled so. Rover motor power stays off by the owner rule.
- **Units**: `systemd-run --user --wait` as `deckai-tinyrover-diag.service`, `RuntimeMaxSec` 90 s / 360 s,
  `CPUQuota=200%`, `MemoryMax=3G`, `Nice=5`, `NoNewPrivileges` (`tinyrover_shadow_order.py:178-188, 269-283`). The
  prefix means a Talk start stops it like the station (`tinyrover_shadow_order.py:38`).
- **Side effect on Talk** [code + logs]: while the warm Talk worker is parked, each gate poll asks Home to release it
  (`talk_parked`, `tinyrover_service.py:204-215`). Expect `DECKAI_TALK_WARM state=released why=rover`; the owner's
  next tap after that starts Talk cold.

## 5. One install with batch 9

Batch 9 (Talk, Muse, UI and screen) merges `tinyrover/deck-side`, so the rover fixes are in it without a package of
their own. Adding `--shadow-diag NONCE BOOT12` to the batch 9 build adds one ≤256 B member and nothing else: same
single Home restart, same single SD write, no extra restart [code: `build_tinyrover_overlay.py:150-156`].

Compatibility with other order members in the same package:

| Member | Branch | Same package as `--shadow-diag`? |
|---|---|---|
| `--talk-setting`, `--worker`, `--mouth-bank`, `--sd-models` | merged | yes, no interaction [code] |
| `--restart-station` | merged | avoid: restarts the station 60 s after start; the diag would usually just wait, but it adds a restart nobody needs [code] |
| `--reboot-order` (`power_order`) | `feat/home-screen` (unmerged) | **no.** It reboots as soon as the release is settled (`power_order.py` steps 1-4). The diag dies with the boot; on the new boot its order is `REFUSED:wrong_boot` (BOOT12 of the new boot cannot be known at build time), and the reboot restarts the station anyway [code] |
| `--talk-probe` (`talk_probe`) | `feat/deck-talk-probe` / `feat/remote-talk-probe` (unmerged) | **not safely.** Both start right after settling. The probe opens Talk for ten turns (up to `IDLE_WAIT` 300 s to start, `TURN_WAIT` 90 s a turn). Talk starting stops every `deckai-tinyrover-*` unit, the diag unit included, and keeps the station gate at `talk_active`. The result depends on timing: `GAVE_UP:talk_active` (final), or a still/shadow unit cut short (a cut log ends in `FAILED:KeyError` or a misleading summary). The diag's gate polls also ask Home to release the parked warm worker, which the probe expects to find [code + inferred] |

Recommendation [inferred]: with `--reboot-order` in batch 9, leave `--shadow-diag` out and run it later (in the next
package, or by one tap). With `--talk-probe` in batch 9, either leave `--shadow-diag` out, or make the diag wait until
the probe has finished. That needs a small code change in `tinyrover_shadow_order.steps`: before the claim, wait for
the probe's final line or claim file. It does not exist today. Without either order, `--shadow-diag` rides batch 9
with no conflict.

## 6. What rollback means for the rover

- **Automatic rollback during the trial**: the diag waits for settled before it checks the boot or claims anything
  (`tinyrover_shadow_order.py:213-226`). A failed live check restores the old release, and the restart kills the new
  process and its thread before the claim, so the diag never ran and left nothing behind [code]. Station: not
  restarted by the installer. The old Home's start parks warm Talk again and so stops and restarts it once (section 3)
  [logs, inferred for the rollback case].
- **Manual rollback to 8b after settling**: the controller has no remote rollback op (`ssh_release.py:23` OPS =
  deploy, status, reconcile), so it is a new `deploy` of the 8b bundle with the batch 9 release as prior. **[OWNER]**
  [code]. 8b is still in the cache: release_prune keeps the current, previous and pending releases
  (`release_prune.py:8-16`). The deploy re-copies it to a `.stage-*` temp folder and writes the state and receipt
  files (SD), and restarts Home once. 8b carries no order, so nothing re-runs. Claim files, receipts and the diag logs
  stay on the SSD: nothing deletes them (`tinyrover_keep.py` handles recordings, not `logs/` or `state/stage-b/`). The
  station stays up through the deploy; Home's warm-Talk start stops and restarts it once [code + logs].
- **A rollback cannot undo a run**: the diag changes nothing on the rover or in training state. It only reads and
  writes its own logs. There is nothing to revert.
- **Retention** [code + inferred]: `<store>/logs/*-diag-<nonce>.jsonl` (roughly a few hundred KB per run) and
  `<store>/tmp/diag-<nonce>/` are not in any automatic deletion class of the approved retention policy, so they are
  kept ("anything unidentified is kept"). The Learn page reads only the newest log's tail (`tinyrover_shadow_order.py:305-370`).

## 7. The lead's offline steps (none run yet)

1. Wait until batch 9's commit contains `tinyrover/deck-side` ≥ `004544e`, then use a clean checkout of exactly that
   commit (`build_tinyrover_overlay.py:103-104` refuses a dirty tree).
2. BOOT12: run a read-only probe (`py one-wifi-release-v2.py x x x 0 x --probe-only` from `<local deploy dir>`). BOOT12
   is the first 12 hex characters of `boot`, and equals `boot=` of the newest `DECKAI_TINYROVER_STATION` line. If the
   Deck reboots before the install, rebuild with the new BOOT12, or the order ends at `REFUSED:wrong_boot`.
3. NONCE: fresh, 16 lowercase hex, never used before (not batch 6's):
   `py -c "import secrets; print(secrets.token_hex(8))"`.
4. Build in the VM with the test key, as for batches 6 to 8b. Add one argument to the batch 9 build command:

       python3 deckai-linux/build_tinyrover_overlay.py --home <pinned Home bundle> --home-release <pinned Home manifest> \
           --public-key <release.pub> --signing-key <TEST key> --mode stage-b --worker <worker bundle> \
           [batch 9's other options] --shadow-diag <NONCE> <BOOT12> --out <new dir>

   VM checks: the member list contains `tinyrover-shadow-diag.json` with exactly `{"boot","nonce"}`; a VM run reaches
   STILL / STILL_TOF / SHADOW / SHADOW_ACT with `actions_sent=0` and a receipt with `state=PASS` (the batch 6 rig did
   both).
5. **[OWNER] Signing**: the real-key signature of `manifest.json` signs the order with it. TinyRover shadow pieces
   ride a Deck install only with the owner's OK (rule of 2026-12-22). Compare the signed members with the VM build.
6. Fresh read-only probe: HEALTHY, `current` = 8b, boot unchanged.
7. **[OWNER] Install**: `one-wifi-release-v2.py <bundle> <manifest> <app> <size> <source> --execute-reviewed-once
   --output <new dir> --prior-manifest <8b manifest> --prior-bundle <8b bundle> --expect-boot <probe boot>
   --rescue-job <8b job>` (the 8b job is in `live-install/intent.json`). Automatic rollback is part of it.
8. Read the journal for about 20 minutes with `--logs-seconds 1200 --logs-out <file>` (read-only). The remote reader
   only sees the last 384 bytes, and the lines come about 12 s apart (`tinyrover_overlay.py:47-50`).

## 8. Acceptance checklist

Install (host side):
- `observation.json` status `ACCEPTED`; the after-probe `current` = the batch 9 manifest, on the same boot, with a new
  invocation.

Rover, in Home's journal, in this order. Each line may end with ` logged=HH:MM:SSZ`, so the patterns are anchored at
the start only. `<N8>` = the first 8 hex of the nonce. Signed runs use `run=<N8>` for STILL*. SHADOW's `run=` is the
script's own run ID, so match SHADOW to the order by time (the first SHADOW after this nonce's STILL_TOF).

| Line | Regex | Must hold |
|---|---|---|
| STILL | `^DECKAI_TINYROVER_STILL run=(?P<run>[0-9a-f]{8}) rows=(?P<rows>\d+) active_all_stop=(?P<stop>[01]) imu_ready=\S+ tilt=\S+ crash=\S+ session=\S+ seq=\S+-\S+` | run = `<N8>`, rows > 0, active_all_stop = 1 |
| STILL_TOF | `^DECKAI_TINYROVER_STILL_TOF run=(?P<run>[0-9a-f]{8}) front_valid=(?P<front>0\|[^ /]+/[^ /]+/[^ /]+/[^ /]+) rear_valid=(?P<rear>0\|[^ /]+/[^ /]+/[^ /]+/[^ /]+)` | run = `<N8>` (values are data; 0 = nothing valid) |
| STILL_BAD (optional) | `^DECKAI_TINYROVER_STILL_BAD run=(?P<run>[0-9a-f]{8}) front_bad=(?P<front>none\|[a-z_]+:\d+(,[a-z_]+:\d+)*) rear_bad=(?P<rear>none\|[a-z_]+:\d+(,[a-z_]+:\d+)*)` | only when a reading was not valid; words are no_echo, stale, missing |
| SHADOW | `^DECKAI_TINYROVER_SHADOW run=(?P<run>\S{0,8}) preds=(?P<preds>\d+) hash_ok=(?P<ok>\d+) mismatch=(?P<mm>\d+) stale=(?P<stale>\d+) fallbacks=(?P<fb>\d+) conf=(?P<conf>\S+) actions_sent=(?P<sent>\d+) model=diag sha=(?P<sha>[0-9a-f]{0,12})` | **sent = 0**, preds > 0, mismatch = 0 |
| SHADOW_ACT | `^DECKAI_TINYROVER_SHADOW_ACT run=(?P<run>\S{0,8}) by_action=(?P<by>\S+) raw_top1=(?P<raw>\S+)` | present right after SHADOW |
| DIAG (failure) | `^DECKAI_TINYROVER_DIAG (nonce=(?P<n>[0-9a-f]{8}) (?P<word>REFUSED:(not_settled\|wrong_boot)\|GAVE_UP:\S+\|FAILED:[A-Za-z_]+)\|REFUSED:invalid_order)` | **must not appear** for `<N8>` |

Zero-action evidence, all of it:
1. SHADOW `actions_sent=0` (counted by the client itself; any non-GET would also make the unit exit 3).
2. Every STATION line in the window says `remote_drive=off`. The gate passed only with `--no-remote-drive` in the
   station's argv and `/state` `drive=false`.
3. Later, read on the Deck: the receipt `state/stage-b/shadow-diag-<nonce>.json` says `"state": "PASS"`, and the last
   row of `still-diag-<nonce>.jsonl` has `action_commands_sent: 0`.
4. The rover's motor power stayed off (owner rule). No motion is possible, and none is expected.

Not failures: `DECKAI_TALK_WARM state=released why=rover`, and one STATION `unit=inactive ... gate=talk_active` followed
by a new station PID (section 3).

## 9. Rollback plan

| Situation | Action | Restarts |
|---|---|---|
| Live check fails during the install | nothing: the controller returns `ROLLED_BACK` and 8b runs again; the diag never ran | Home twice (trial + restore), already covered by the install approval |
| Installed, diag `GAVE_UP` / `REFUSED` / `FAILED` | no rollback: nothing changed on the rover. Fix the cause (rover on, camera live, Talk idle), then one owner tap on the Learn page, or a new nonce in the next package | none |
| Installed, batch 9 itself misbehaves (Talk, UI) | **[OWNER]** redeploy the 8b bundle with the batch 9 release as prior (section 6); 8b carries no order | Home once; the station is stopped and restarted once by the warm-Talk start |
| Station unhealthy after the install | not caused by the overlay, which never restarts it. The normal sync restarts it through its gates; `--restart-station` exists for a signed one-off | — |
