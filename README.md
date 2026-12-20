# TinyRover Learn

An offline research project for small-model adaptation, crash-safe training,
and action-conditioned evaluation. It contains no physical motion interface,
model releases, device credentials, recordings, or model weights.

| Stage | Verified locally |
| --- | --- |
| [P3.1: pretrained LoRA](pretrained_worker/README-P3.1.md) | A fixed BERT-Tiny text base with a trainable low-rank pooler adapter, compared against a frozen model, equal-budget control and fixed rule. |
| [P3.2: recovery](P3.2-RECOVERY.md) | Real QEMU interruption before commit and recovery to one final training receipt and one artifact set. Retrying may repeat computation. |
| [P7.1: storage recovery](P7-STORAGE-RECOVERY.md) | Separates trainer output ENOSPC, SQLite capacity failure and COMMIT contention; preserves the old version and resumes without duplicate receipts. |
| [P7.2: storage supervision](P7.2-STORAGE-SUPERVISOR.md) | Checks explicit scratch and ledger volumes, waits with bounded retries, and resumes a pending offline job when storage recovers. |
| [P7.3: trainer recovery](P7.3-TRAINER-RECOVERY.md) | Rejects corrupted pinned files without training and resumes after repair or a bounded child-process interruption. |
| [P7.4: trainer lifecycle](P7.4-TRAINER-LIFECYCLE.md) | Limits each trainer run and clears the child process when the supervisor stops; a fresh invocation safely resumes the pending job. |
| [P7.5: systemd recovery](P7.5-SYSTEMD-RECOVERY.md) | Opt-in offline trainer with one supervised job per boot, bounded lifecycle and persistent recovery. |
| [P4.1: complete episodes](P4.1-EPISODES.md) | 432 paired software rollouts over 48 held-out layouts; candidates rejected for unsafe advances, old-route regression or worse performance than a structured rule. |

These are designed fixtures, not evidence of vision performance, physical
safety, or deployment readiness. An experimental adapter is not a release.
The latest aggregate result and receipt examples are in [evidence](evidence/).
Raw local traces, VM/host logs, rejected adapter binaries, and third-party
model weights are intentionally omitted from the public repository.

## Run the current experiment

Use Python 3.12 or 3.13 on Linux.

```sh
python -m pip install -r pretrained_worker/requirements.txt
python pretrained_worker/fetch_base.py pretrained_worker/base
export PYTHONPATH=pretrained_worker TINY_BASE=pretrained_worker/base OPENBLAS_NUM_THREADS=1
python -m unittest -v test_p4_episode test_pretrained_queue test_training_cycle test_roverloop test_replay_queue pretrained_worker.test_pretrained
python p4_eval.py pretrained_worker/base fresh-evaluation
```

See [the toy training loop](TRAINING.md) for the earlier standalone release
exercise. Camera utilities are offline diagnostics and require
`requirements-camera.txt`. The prerecorded-photo check fetches its separately
pinned upstream dataset; the photographs are not redistributed here.
