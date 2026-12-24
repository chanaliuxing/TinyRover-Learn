# TinyRover training pipeline: VM test receipt (two synthetic rounds)

Status: run on the builder VM on 2026-12-24 with `tools/tinyrover_pipeline_vm.py`, before any Deck install. Design:
[tinyrover-deck-standalone.md](tinyrover-deck-standalone.md) section 23.

Scope: software only, an isolated test store. Synthetic stripe pictures (the upstream software loop's), rounds written
in the station's sealed layout, `state/record.json` as tinyrover_learn writes it for taps. No station, CoreS3, motor,
unit, network, signing or package. Nothing ran on the Deck.

Redaction: step lines and job id prefixes only. The store, logs and pictures stayed on the VM and were deleted after the
run. No keys, tokens, frames or personal data.

## Setup

| Item | Value |
|---|---|
| Python | the pinned TinyRover venv: TensorFlow 2.20.0, Keras 3.16.0, numpy 2.2.6, Pillow 11.3.0 |
| Host tree | pinned `fec654b` + `deck-native.patch` (the queue, `donkey_replay`, `donkey_shadow` unchanged) |
| Round 1 | four places of the first pass: `train-a`, `train-b` (2 takes per direction), `heldout-old`, `heldout-new` (3 takes); 9 directions each |
| Round 2 | the second pass: `train-2a`, `train-2b` (12 takes per direction), plus the cases to refuse (below) |
| Worse case | round 1's store copied before round 2, then a second pass with wrong taps (every direction tapped as another) |

## Result: 32 of 32 steps passed

```
r1.waits_while_recording ok=1 recording=recording undo=recording_undo
r1.intake_killed ok=1 rc=-9 half=1 half_visible=0
r1.intake_resumed ok=1 rounds=18/18 labels=36/54 files=810
r1.intake ok=1 rounds=18/18
r1.train_killed ok=1 job=6e4579cb5f53
r1.train_resumed ok=1 job=6e4579cb5f53 decision=improved seconds=49 leftovers=1
r1.check ok=1 queue=improved deck=pass scores=apriltag_rule:3/27|3/27,donkey_cnn:20/27|21/27,softmax:3/27|3/27
r1.no_replacement ok=1 models=0
r1.waits_for_a_person ok=1
r1.shadow_killed ok=1 state=unclean approve=busy
r1.shadow_clean ok=1 predictions=38 p95_ms=107.2 review=none
r1.approve_killed_then_done ok=1 after_kills=none,6e4579cb5f53 review=6e4579cb5f53
r1.rollback ok=1 review=none
r1.approve_again ok=1 review=6e4579cb5f53
r2.waits_while_recording ok=1 recording=recording undo=recording_undo
r2.intake_killed ok=1 rc=-9 half=1 half_visible=0
r2.intake_resumed ok=1 rounds=36/18 labels=241/54 files=1698
r2.intake_refused ok=1 refused={"duplicate":1,"labels_changed":1,"not_human":1,"unlabelled":1} duplicate_labels=3
r2.train_killed ok=1 job=c03b51476d2b
r2.train_resumed ok=1 job=c03b51476d2b decision=improved seconds=71 leftovers=2
r2.mixed_old_and_new ok=1 groups=train-2a,train-2b,train-a,train-b
r2.check ok=1 queue=improved deck=pass scores=apriltag_rule:3/27|3/27,donkey_cnn:21/27|21/27,prior_donkey:20/27|21/27,softmax:3/27|3/27
DECKAI_TINYROVER_PIPELINE shadow=auto job=c03b51476d2b
r2.shadow_by_itself ok=1 asked=shadow review=6e4579cb5f53
r2.no_replacement ok=1 models=0
r2.shadow_killed ok=1 state=unclean approve=busy
r2.shadow_clean ok=1 predictions=38 p95_ms=160.3 review=6e4579cb5f53
r2.approve_killed_then_done ok=1 after_kills=6e4579cb5f53,6e4579cb5f53 review=c03b51476d2b
r2.rollback ok=1 review=6e4579cb5f53
r2.approve_again ok=1 review=c03b51476d2b
worse.train_killed ok=1 job=f4ecd53c06fc
worse.train_resumed ok=1 job=f4ecd53c06fc decision=no_improvement seconds=88 leftovers=2
worse.not_promoted ok=1 queue=no_improvement deck=queue_no_improvement scores=...,donkey_cnn:3/27|3/27,prior_donkey:20/27|21/27,... review=6e4579cb5f53
PIPELINE result=PASS steps=32
```

`scores` = right answers `new route | old route` out of 27, per model.

## What each requirement was tested by

| Requirement | Evidence |
|---|---|
| New human-labelled data is found by itself | `r*.intake_resumed`: the view has every tapped round; the watcher, started on it, made one new job per round |
| Old and new data trained mixed | `r2.mixed_old_and_new`: the round 2 job's training records come from all four training places; LoRA on round 1's candidate (`lora_folded`, reference = round 1 job) |
| New data compared against old routes | `r2.check`: the old route (21/27) is not below the previous candidate (21/27) or the rules; the new route is better (21 vs 20) |
| Candidate compared against the rules and the old model | `r1.check`, `r2.check`: the queue's verdict and the Deck's own check, separately; `prior_donkey` is a baseline in round 2 |
| Better candidate: shadow only, waiting for a person | `r1.waits_for_a_person`, `r2.shadow_by_itself` (the only thing asked is `shadow`; review still round 1's job), `r*.no_replacement` |
| Worse candidate: no promotion | `worse.not_promoted`: `no_improvement`, the Deck's check fails, nothing staged, no Try it or Approve, review unchanged |
| Approve and roll back | `r*.approve_*`, `r*.rollback`: round 2's roll back returns to round 1's approved job |
| Never an automatic replacement | review changes only on the approve/roll back commands; `models/` stays empty and no drive approval file exists |
| Only human labels count | `r2.intake_refused`: `not_human` (labels.json no tap gave), `unlabelled`, `labels_changed` (a tapped clip's labels edited on disk); unit tests also cover station LABEL events and human `cmd` rows |
| Deduplication | `r2.intake_refused`: a re-recorded copy of a round 1 round is `duplicate` (2 labels), and an exam picture inside a new training round loses only that label (1); the queue's holdout-overlap refusal never fired |
| Resume after an interruption | SIGKILL at every stage: intake in a round (`intake_killed`, then `intake_resumed` equals a clean build byte for byte), the watcher's process group while training (`train_killed`, then the same job finishes once), the shadow client before its summary (`shadow_killed`: unclean, Approve refused), the approve command twice (`approve_killed_then_done`: review is always the old or the new job, never half) |
| Training only when idle, on AC power, with a temperature guard | unchanged `tinyrover_station.watch_gate` (power, Talk, real-temperature hard limit, space) and unit limits; `test_tinyrover_pipeline.Hold.test_training_keeps_the_power_talk_and_heat_gates` |

## Unit tests (Linux test VM, pinned venv, `PYTHONPATH` = repository root, one process per module)

On the rebased tree (`tinyrover/deck-side` with ③'s watcher change):

| Module | Tests | Result |
|---|---|---|
| `test_tinyrover_pipeline` | 24 | OK |
| `test_tinyrover_learn` | 25 | OK |
| `test_tinyrover_station` | 41 | OK |
| `test_tinyrover_keep` | 31 | OK |
| `test_tinyrover_overlay` | 30 | OK |
| `test_learn_panel` | 27 | OK |
| `test_tinyrover_shadow_order` | 11 | OK (8 skipped: no viewer on the pinned host) |
| `test_tinyrover_restart` | 37 | OK |
| `test_tinyrover_shadow_diag` | 9 | OK (6 skipped) |
| `test_tinyrover_ready` | 14 | OK |

## Limits and open items

- **Synthetic only.** Stripe pictures prove the pipeline, not driving. The real Deck run needs the owner's taps.
- **The shadow run by itself** was tested by calling `tick` with the page's Learner (it asked only `shadow`); its unit
  start (systemd-run, relay, station FINISH) is the existing tap path, tested by `test_tinyrover_learn` and
  `tools/tinyrover_record_loop.py`, not again here.
- **Scratch after SIGKILL.** A killed trainer leaves its `state/donkey-candidate-*` scratch folder (`leftovers=`): the
  pinned queue's temporary folder. A normal stop (SIGTERM, Talk, a gate) cleans it. Not swept here, because the
  intake cannot tell a live trainer's folder from a dead one.
- **`tools/tinyrover_datachain_vm.py`** posts labels without a record, so its training steps now see an empty view.
- Not installed on the Deck: no package, no signing (task rule).
