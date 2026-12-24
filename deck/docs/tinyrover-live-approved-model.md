# TinyRover live view on the approved model: build and test receipt

Status: built and tested in isolation (Windows dev checkout and the Linux test VM) on 2026-12-24. **Not installed on the
Deck.** No signing, no package install, no Deck or station restart, no flashing, no calibration, no motion command;
the station's `--no-remote-drive` is unchanged. Owner task relayed by Codex after its review of the mirror at 36c9f68:
the live view (from 75c5c14) judges with the Donkey model a person approved and the Deck verified, and with nothing
else.

Redaction: no frames, no IP addresses, no keys or tokens, no real models. Every picture is synthetic (generated JPEG
bars); every model is an untrained, seeded Donkey network or a stub. Host paths are written `<vm>`; job ids are
shortened to letters A-E.

## 1. Design

| Piece | Where | What it does |
|---|---|---|
| The pointer | queue database `state/training.sqlite`, table `visual_shadow_reviews` | The newest row is the approved job (`approve`, or `rollback` to an earlier approval). `job` NULL = no approved model. Written only by the pinned queue (`approve-shadow` / `rollback-shadow`), which tinyrover_learn's two taps call. Single source of truth: nothing new is stored. |
| Home's confirmation | `tinyrover_live.approved()` / `publish()` -> `/run/user/<uid>/tinyrover-live/approved.json` (0600, atomic) | Written by the Learn page about every second while the live view is open, and by `Starter` before it starts the worker. It names the same review (seq, job) and says whether it may be loaded: shadow evidence present in the review, model sha in the queue, bundle staged and the Deck's own check (`tinyrover_pipeline.verdict`) passing **now**. The worker cannot run that check itself (it needs Home's modules), so it waits for this. |
| The worker's choice | `tinyrover_live.Models` | Every second: reads the newest review (read only) and the pointer. Approved weights only when they name the same review and job and the pointer says ok. Then the staged bundle is copied whole into a private folder (regular files, 64 MiB cap), checked with the **pinned** `donkey_shadow.verify_bundle` (each file's sha256 against the receipt), its model sha compared with the queue's, and loaded **from that copy** (`keras.models.load_model(..., safe_mode=True)`); it must answer 9 finite probabilities summing to 1 on a 160x120 RGB input. The copy is removed after the load. Anything else is the diagnostic weights (loaded once at start) with the reason. Rejected weights are tried again at most every 30 s. |
| No mixed state | `Worker.step` / `Worker.switched` | The weights are taken once at the start of each poll, so a change while a frame is judged applies to the next frame. Each judgement carries the weights it was made with (`judged_sha256`). On a switch the old judgement is dropped (shown as STOP, stale, until the next frame) and the record is rewritten at once; a `model_switched` event is logged. |
| The page | `learn_panel.LearnPanel.live_model` | Approved: 【已批准模型】任务 `<job>` · 权重 `<sha>`, and 标签版本 `<data sha>`（`<n>` 个标签）· 第 `<seq>` 次审核 · 批准/回滚. None: 【诊断权重 / 无已批准模型】权重 `<sha>`. Rejected: the diagnostic mark plus a red line 已批准模型未加载：`<reason>` · 改用诊断权重 (reasons: 权重校验不符, 权重无法读取, 权重形状不对, 权重文件缺失, 本机核对未通过, 没有影子记录, 等待核对, 候选包无效). Four languages. |
| Label version | `verify_bundle`'s `data_sha256` | The sha256 of the manifest's label records the model was trained on, with their count. |
| Package | `build_tinyrover_overlay.py` | `tinyrover_live.py` is now carried once, as a module; `Starter` copies the worker from it. The second copy under `shadow-diag/` took the stage-b overlay past its 400 KiB limit (416088 bytes with this change, 406383 without the copy; the base was 407026). |

Reasons the worker uses (`tinyrover_live.REJECTED`): `no_approved`, `waiting_check` (the pointer does not yet name the
newest review: up to about a second after each tap), `no_shadow_evidence`, `deck_check_failed`, `bundle_missing`,
`sha_mismatch` (partial or swapped file), `unreadable` (bad receipt/manifest, not a Keras file), `wrong_shape`,
`bundle_invalid`, `no_store`.

Unchanged: the STOP filter (live, at least 0.80 sure, `policy.allowed` on the frame's sensors), the guarded console
(GET `/`, `/state`, `/image` only), `--no-remote-drive`, the unit gates and limits. Approving and rolling back are
still the owner's two taps; this change only reads their result.

## 2. Tests

Pinned host: TinyRover-Learn `fec654b` host/ with `deck-native.patch`, in `<vm>`; tensorflow 2.20, numpy, pillow from
the VM's test venv. Code under test: the commits named in section 4.

| Test | Where | Result |
|---|---|---|
| `test_tinyrover_live_model` (16, sped-up clock, synthetic bundles in the pinned layout, the pinned `verify_bundle` in the VM, a stub loader) | Windows and VM | PASS |
| `test_tinyrover_live_model_vm` (1: the real worker on tensorflow, real `.keras` files, the pinned `VisualQueue.approve_shadow` / `rollback_shadow`, a fake HTTP station, the page reading and drawing) | VM | PASS |
| `test_tinyrover_live` (14), `test_learn_panel` (27) | Windows and VM | PASS |
| `test_tinyrover_overlay` (30), `test_tinyrover_shadow_order` (11), `test_tinyrover_shadow_diag` (9), `test_tinyrover_learn` (25), `test_tinyrover_pipeline` (24), `test_tinyrover_station` (41), `test_tinyrover_keep` (31), `test_tinyrover_restart` (37), `test_tinyrover_ready` (14) | VM, full repository checkout | PASS |

What the unit tests cover:

| Requirement | Test |
|---|---|
| Before approval: diagnostic, marked 无已批准模型 | `BeforeApproval`: no queue database yet; two staged, `improved` candidates with no review: never handed to the loader |
| After approval: the approved weights, with job, sha and label version | `ApproveAndRollBack.test_switches_on_approve_and_back_on_roll_back` (job, model sha, label count, data sha, review seq, operation; its confident judgement passes the filter), `test_the_page_shows_job_weights_and_label_version` (zh/en/fr/es) |
| Roll back: to the previous approval, then to diagnostic | same test: A -> B -> roll back to A (review 3, `rollback`) -> roll back to none; each switch within 3.5 s of the tap |
| Corrupt or partial weights | `Rejects`: a cut `donkey.keras` and a swapped one (`sha_mismatch`, never loaded), not a Keras file (`unreadable`), wrong shape, cut receipt (`unreadable`), bundle removed (`bundle_missing`), Deck check fails (`deck_check_failed`), review without shadow evidence, no page to confirm (`waiting_check`); a fixed file is taken on the next try. The worker keeps judging throughout, no private copy is left behind, the page shows the reason |
| Pointer change while a frame is judged | `SwitchWhileJudging`: approve B and publish from inside the model call; that frame stays A's, B's judgements start after the switch, no record ever pairs a judgement with other weights |
| Home's pointer | `Pointer`: reasons, the approved job's model sha, not rewritten when unchanged |

## 3. The real VM run (tensorflow, 150 s)

The real worker as a subprocess (`--store`), five candidates exported in the queue's layout: A and B (untrained seeded
Donkey networks), C (not a Keras archive), D (a 5-output model), E (a good model whose `donkey.keras` is cut to 4096
bytes right after its approval). The pinned queue recorded each approve (with a synthetic shadow log that its
`review_evidence` accepts) and roll back. The page published the pointer every second and read and drew the record
every 0.2 s. The VM was shared with other jobs.

```
first live 11.6 s (tensorflow loads first)   seconds=150 predictions=702 switches=12 action_commands_sent=0
requests GET /:1 GET /state:1588 GET /image:794   station saw no other method or path
step            wanted                       switched after  held until the next step
unapproved      diagnostic no_approved       0.22 s          yes
approve A       approved A                   1.92 s          yes
roll back       diagnostic no_approved       1.20 s          yes
approve A       approved A                   1.66 s          yes
approve B       approved B                   1.68 s          yes
roll back       approved A                   1.59 s          yes
approve C       diagnostic unreadable        1.86 s          yes
approve D       diagnostic wrong_shape       0.95 s          yes
approve E, cut  diagnostic sha_mismatch      1.68 s          yes
approve B       approved B                   0.95 s          yes
every live record: judged_sha256 == model_sha256; approved: 【已批准模型】 and 标签版本 shown; none: 无已批准模型 shown;
rejected: 已批准模型未加载 shown; no private model copy left
```

`switches=12`: the ten steps' changes plus two short `waiting_check` stages between a tap and the next pointer.

## 4. Commits and gaps

DeckAI `tinyrover/deck-side` and TinyRover-Learn `deck/deckai-side`: the commits are given in the task report.

Gaps, not done here:
- **Not on the Deck.** It needs a signed stage-b overlay with these commits (a Home restart). Load time of a real
  approved model on the Deck and its frame rate are unmeasured.
- **The Deck's own check is re-run by Home, not the worker.** If the owner later deletes a place an approved model was
  trained on, `verdict` turns to `not_human` and the live view falls back to diagnostic (`deck_check_failed`) until a
  new approval. This is on purpose but may surprise.
- **About a second of 等待核对 after each tap** while the page's pointer catches up with the queue; shown as diagnostic.
- **The live view only switches while the page is open** (the worker ends 20 s after the page stops watching, as
  before). A roll back from another place is picked up by the worker directly from the queue.
- `tinyrover_pipeline.verdict` was stubbed (ok / not ok) in these tests; its own tests are `test_tinyrover_pipeline`.
- Untrained weights are never 0.80 sure, so the real run showed 停止 (low confidence) for every frame on both A and B;
  a confident approved model's judgement passing the filter is covered by the unit tests only.
