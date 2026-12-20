# P7: storage and commit recovery (offline)

The queue returns a retryable infrastructure error instead of producing a model
decision when its storage is exhausted. It writes diagnostics to stderr, not
to the affected database. The caller must avoid a tight retry loop and wait
for storage to be free. A retry may recompute an adapter; it will not append a
second accepted receipt. The worker launch shim does not change the pinned
trainer or the manifest of previously queued jobs.

The acceptance uses the pinned BERT-Tiny **text** trainer and disposable stores:

- The SQLite page ceiling returns `SQLITE_FULL` while inserting artifacts. This
  is a real database capacity error, **not** a full host disk or a COMMIT-time
  disk error. The same queue connection retries after lifting the ceiling.
- With rollback journaling, a separate reader forces real `SQLITE_BUSY` at
  COMMIT after the artifact and receipt statements ran. The failed transaction
  rolls back; the same connection can retry. This checks COMMIT cleanup, not a
  storage-error reproduction at COMMIT. The pre-fix parent reproduces the
  returned BUSY, leaves a live transaction, and fails its next BEGIN.
- A one-page guest tmpfs returns OS `ENOSPC` during trainer output, separately
  from the persistent database. The worker exits 75, stdout remains empty, and
  stderr identifies retryable trainer storage. The next VM boot uses the same
  ext4 ledger and a normal temp directory and finishes exactly once.

A fresh connection verifies that the old active pointer and old receipt hash
are unchanged and the candidate has no artifacts or receipt after each
failure. On recovery, five artifact bodies match their recorded digests, the job
has one final receipt, and another work request returns no pending job. These
are separate from the previously validated abrupt pre-commit power cut.

## Reproduce

Use the Debian package root expected by `qemu-build.py`, a fresh output
directory, and NumPy/SciPy compatible with the guest Python. First obtain the
pinned base weights with `pretrained_worker/fetch_base.py` (not tracked here).
Boot with networking disabled; no physical disk is attached.

```sh
ROVER_P7_ONLY=1 /usr/bin/python3 qemu-build.py "$DEBIAN_ROOT" "$OUT" "$PYTHON_DEPS"
ROVER_P7_ONLY=1 ROVER_QEMU_TIMEOUT=240 /usr/bin/python3 qemu-run.py "$DEBIAN_ROOT" "$OUT"
```

The runner checks guest script and model hashes at boot, distinct boot IDs,
clean shutdowns, and the three exact failure identities. Host-local serial logs
remain outside the repo. This is not a model quality promotion, Steam Deck or
rover test, full P7 acceptance, or an automatic retry scheduler. Scheduling
under storage/thermal/power limits and proving recovery without repeated work
requests are separate gates.
