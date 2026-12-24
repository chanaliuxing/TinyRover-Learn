# TinyRover watcher restarts on 2026-12-23: cause, fix, VM receipt

Status: found from the existing Deck journal captures and reproduced in the Linux test VM on 2026-12-24. Nothing ran
on the Deck: no install, no signing, no station or Deck restart, no motion, `--no-remote-drive` unchanged.

Redaction: only log lines. The Deck boot id is `<BOOT12>` (one boot, `e5041844…`, for every 12/23 line below, and
`48016bd4…` for 12/22–12/23 04:00Z). IP addresses are `<ip>`. No frames, keys, tokens or personal data. The raw
captures stay in the lead's private release record.

## 1. What the Deck showed

`DECKAI_TINYROVER_WATCHER` lines with `gate=retry_later`, each with the `DECKAI_TINYROVER_KEEP` lines just before it.
`logged=` is Home's UTC time. KEEP lines carry no `logged=`; their time is the capture poll (±30 s).

| watcher failed (logged) | before it | after it | class |
|---|---|---|---|
| 12/23 08:21:33Z `unit=failed` | KEEP `deleted=bench:10` ~08:20, new pid 3958 08:20:33Z | new pid 5304 at 08:25:34Z (300 s after 08:20:33) | Keep, consistent |
| 12/23 08:59:02Z `unit=failed` | KEEP `deleted=bench:26`, new pid 14815 08:58:01Z, KEEP `deleted=none` | not in the capture | Keep, consistent |
| 12/23 15:23:30Z `unit=failed` | KEEP `deleted=bench:14` ~15:22, new pid 158856 15:22:30Z, KEEP `deleted=none` ~15:22:53 | new pid 160791 15:27:30Z (`started` +300 s) | **restart 1**, Keep, consistent |
| 12/23 15:57:43Z `unit=failed` | KEEP `deleted=bench:10` ~15:56, new pid 171922 15:56:43Z, KEEP `deleted=none` ~15:57:29 | new pid 173848 16:01:43Z (`started` +300 s) | **restart 2**, Keep, consistent |
| 12/23 23:11:44Z `unit=failed` | KEEP `deleted=bench:60`, new pid 333376 23:10:44Z, KEEP `deleted=none` | not in the capture | Keep, consistent |
| 12/24 01:00:38Z `unit=failed` | KEEP `deleted=bench:12` ~00:59:23, new pid 374966 00:59:38Z, KEEP `deleted=none` ~01:00:26 | not in the capture | Keep, consistent |
| 12/22 23:17Z, 23:22Z `failed`; 23:26Z, 23:31Z, 23:36Z `inactive` | a chain of KEEP passes about one a minute, each `deleted=bench:4..113`, while the bench was trimmed from 2.5 GB | a new pid every 300 s | Keep, consistent |
| 12/23 03:04Z, 03:35Z, 04:14Z, 18:23Z | KEEP `deleted=bench:24`/`48`/`4` or `deleted=none` a minute before | — | Keep, consistent |
| 12/23 09:44Z `inactive`, 12:15Z `failed` | KEEP `deleted=none`; at 12:13–12:14Z two starts 60 s apart | — | unproven (12:14Z start was not after 300 s: a Talk pause?) |

The two restarts named open in `tinyrover-deck-evidence.md` section 5 are rows **restart 1** and **restart 2**. Each
has the same five steps: a deleting KEEP pass, a new watcher pid within ~30 s, a second KEEP pass with `deleted=none`
about a minute later, `unit=failed gate=retry_later` right after it, and a new pid exactly 300 s after the previous
start. The Deck lines do not carry an exit code, so this is **consistent, not proven**, on the Deck itself; the VM run
below reproduces the same lines from the same code.

`unit=failed gate=talk_active` lines (for example 12/23 10:29Z, 14:52Z, 22:50Z) are the Talk gate stopping the watcher
on purpose; they are the same 143 exit (section 2) and are not restarts.

## 2. Code path (DeckAI `ed4d474`, TinyRover `fec654b`)

1. `tinyrover_keep.py:468` a pass that deletes calls `quiet_watcher`, which stops the watcher
   (`tinyrover_keep.py:437`, `systemctl --user stop deckai-tinyrover-watch.service`).
2. The watcher is `donkey_queue.py watch` (fec654b `host/donkey_queue.py:304-309` catches SIGTERM,
   `:366-367` returns `128 + 15 = 143` on purpose). `watch_command` (`tinyrover_station.py:151`) sets no
   `SuccessExitStatus`, so systemd records `Result=exit-code ExecMainStatus=143` and the unit shows `failed`.
   A stop in the first second, before the handler is installed, dies by the signal itself: systemd counts that as a
   success, hence the `unit=inactive` lines.
3. A pass removes at most `MAX_FILES = 20000` files (`tinyrover_keep.py:50`). Ten bench rounds of about 19 MB of 2.5 kB
   pictures are ~76 000 files, so the pass stops at the budget, `more` is true (`:496`) and the next pass is due in
   `SOON = 60` s (`:47`, `:256`). The cleaning hold (`L.CLEANING`) was cleared at the end of every pass.
4. Home's sync, every 30 s, sees the watcher down, the hold gone and its last start older than `WATCH_RETRY = 300` s
   (`tinyrover_station.py:64`, `:781`): it starts a new watcher (the new pid).
5. The next pass, ~60 s later, finds the part-emptied round in `captures/.trash` (`deleted=none`), stops the new
   watcher again (failed, 143), and now the last start is only ~60 s old: the sync prints `gate=retry_later`
   (`:791`) and starts it again 300 s after the previous start.

So the "restarts" are planned stops by Keep, shown as failures, and stretched into a flap by a hold that did not span a
cleanup of several passes. No crash was involved in any row.

A real failure of the watcher before its exec (`tinyrover_service.py:1020-1030`) prints `op=watch state=FAILED reason=<type>`
or `state=BLOCKED reason=<gate>` and exits 4 or 3; a crash in `donkey_queue.py` leaves its traceback in the watcher
unit's own journal and exits 1. Neither appears in the Deck captures.

## 3. VM reproduction (Linux test VM, systemd 257, real fec654b `donkey_queue.py`)

### 3a. The unit alone, with `watch_command`'s properties

| case | unit | after |
|---|---|---|
| planned stop after 8 s (`need_demonstrations` printed), base unit | `systemctl --user stop` | `Result=exit-code ExecMainCode=1 ExecMainStatus=143 ActiveState=failed` |
| stop 0.2 s after start, base unit | `systemctl --user stop` | `Result=success ActiveState=inactive` (unit unloaded) |
| planned stop after 8 s, `+SuccessExitStatus=143` | `systemctl --user stop` | `Result=success ActiveState=inactive` (unit unloaded) |
| crash: `--db` is a directory, `+SuccessExitStatus=143` | exits by itself | `Result=exit-code ExecMainStatus=1 ActiveState=failed`; journal `Traceback …` `sqlite3.OperationalError: unable to open database file` |

### 3b. The whole sequence: real `tinyrover_station.sync` and `tinyrover_keep.Keeper`, real systemd

Units renamed `tr3-*`; the station is a `sleep` unit (so its line says `remote_drive=UNKNOWN`: a harness artefact, no
station ran); 8 closed bench rounds; `MAX_FILES` 14 so a pass deletes two rounds, as 20 000 files do on the Deck;
`WATCH_RETRY` scaled to 30 s and passes 12 s apart; the harness boot id is `<VM>`. Base = DeckAI `ed4d474`
(its `deckai-linux/` is identical in `19f73cf`):

```
[ 38.1s] KEEP pass=ok bench=5/0MB … deleted=bench:3 stuck=0 left=0
[ 38.2s] pass 1 more=True hold=None   Result=exit-code ExecMainStatus=143 ActiveState=failed
[ 38.8s] WATCHER boot=<VM> unit=active pid=185351 … net=private              <- new pid
[ 51.6s] KEEP pass=ok bench=3/0MB … deleted=bench:2
[ 51.6s] pass 2 more=True hold=None   Result=exit-code ExecMainStatus=143 ActiveState=failed
[ 51.7s] WATCHER boot=<VM> unit=failed pid=0 started=0 net=private gate=retry_later
[ 76.6s] WATCHER boot=<VM> unit=active pid=185689 …                           <- new pid after the wait
[ 77.1s] KEEP pass=ok bench=1/0MB … deleted=none
[ 77.3s] WATCHER boot=<VM> unit=inactive pid=0 started=0 net=private gate=retry_later   <- stopped at 0.5 s
[120.9s] WATCHER boot=<VM> unit=active pid=186359 …
```

Fixed (this change), same script:

```
[ 38.8s] pass 1 more=True hold=cleaning   Result=success ActiveState=inactive
[ 39.0s] WATCHER_END boot=<VM> pid=186484 result=clean status=na by=keep up_s=39 next=cleaning
[ 39.0s] WATCHER boot=<VM> unit=inactive pid=0 started=0 net=private gate=cleaning
[ 51.3s] pass 2 more=True hold=cleaning   (watcher stays down, gate=cleaning)
[ 63.7s] pass 3 more=True hold=cleaning   (watcher stays down, gate=cleaning)
[ 75.9s] KEEP pass=ok bench=1/0MB … deleted=none
[ 76.0s] pass 4 more=False hold=None
[ 76.3s] WATCHER boot=<VM> unit=active pid=188664 …      <- one start, no retry wait, no failed line
```

Crash, fixed: `WATCHER_END boot=<VM> pid=190602 result=exit-code status=1 by=none up_s=8 next=retry_in_21s`,
then `unit=failed … gate=retry_later`, and the traceback in the unit's journal.

## 4. The fix

- `tinyrover_station.watch_command`: `-p SuccessExitStatus=143`. A stop by Home, Keep, a label or Talk ends as a
  success; any other non-zero exit (1 for a traceback, 3/4 from `run_op`, a signal such as SIGKILL) still fails the unit.
- `tinyrover_keep.Keeper.round`: the cleaning hold stays set from a pass that deleted and stopped at the budget until
  the last pass of that cleanup; it is cleared by a pass with nothing left, a Busy pass, a pass without a store and any
  failed pass (`step`). The watcher is stopped once per cleanup and starts again right after it.
- Diagnostic, one line per watcher end that Home saw, printed by Home's sync before it restarts or waits:
  `DECKAI_TINYROVER_WATCHER_END boot=… pid=<the ended pid> result=<clean|exit-code|signal|…> status=<n|na>
  by=<keep|label|talk|gate:<reason>|none> up_s=<n> next=<restarted|retry_in_<n>s|<gate>>`.
  `result` and `status` are systemd's for a failed unit; a unit that ended as a success is unloaded by systemd and
  reads `clean status=na`. `by` names the planned stop (Keep, the labelling page, Talk, a Home gate); `none` means the
  watcher ended by itself.

How the three cases read now:

| case | END line | WATCHER line |
|---|---|---|
| (a) planned stop | `result=clean status=na by=keep` (or `label`, `talk`, `gate:<reason>`) | `unit=inactive … gate=cleaning` while Keep works, then `active` |
| (b) the 300 s wait | the END line before it says `next=retry_in_<n>s` | `unit=failed|inactive … gate=retry_later` |
| (c) a crash | `result=exit-code status=1 by=none` (or `signal status=9`) | `unit=failed … gate=retry_later`; traceback in the unit's journal |

## 5. Tests (Linux test VM, Python 3.13, one process per module, `PYTHONPATH` = repository, `deckai-linux`, `avatar`)

`test_tinyrover_keep` 31 OK, `test_tinyrover_station` 41 OK, `test_tinyrover_learn` 25 OK, `test_tinyrover_restart`
37 OK, `test_tinyrover_service` 38 OK (1 skipped). New: `Work.test_a_cleanup_over_several_passes_stops_the_watcher_once`
(fails on the old keep: `None != 'cleaning'`), `Work.test_a_pass_that_fails_or_is_busy_never_holds_the_watcher_off`,
and `WatcherEnd` (planned stop by Keep, the old 143 failure, a crash with status 1 and a SIGKILL, a gate stop and the
cleaning hold), plus `SuccessExitStatus=143` in the watcher argv test.

## 6. What the next Deck run must capture

With this change installed: every `DECKAI_TINYROVER_WATCHER_END` line with the `DECKAI_TINYROVER_KEEP` and
`DECKAI_TINYROVER_WATCHER` lines around it. A planned stop must read `result=clean … by=keep` and the next WATCHER line
`gate=cleaning`, then `active`, with no `unit=failed`. Any `by=none` line is a real end and its `result`/`status` name
it. Without it (the live build): right after a `unit=failed gate=retry_later` line,
`systemctl --user show deckai-tinyrover-watch.service -p Result,ExecMainCode,ExecMainStatus` would read
`exit-code 1 143` for a planned stop.

## 7. Limits

- The Deck exit codes for the two 12/23 restarts were never logged: the attribution is by timing and line shape.
- A planned stop of a watcher that was started less than 300 s before still waits for the rest of the 300 s (shown as
  `next=retry_in_<n>s by=keep`); it is not a failure any more and is not changed here.
- A watcher stopped directly by an older Home or by hand reads `by=none`.
