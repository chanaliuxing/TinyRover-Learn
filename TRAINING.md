# TinyRover offline training loop

`training_cycle.py` exercises the software pipeline downstream of sensing:
independently labelled manifests → durable queue → same-budget replay-only control and
new-data candidate → quarantined evaluation → offline pointer/receipt → rollback.
It imports no camera, motor, network, model, or ML dependency.

```sh
python3 -m unittest -v test_training_cycle test_roverloop test_replay_queue
python3 training_cycle.py ./fresh-training.sqlite
```

The fixture holds a three-weight base frozen. A real SGD update fits both factors of a
rank-one correction; this is a toy binary model, not a pretrained VLM adapter.
The replay-only and candidate branches start at the same version and use exactly 250
identical-size updates. Only each batch's extra slots differ. Labels are generated
from simulator state independently of predictions. Holdouts have different
example IDs, sessions, layouts, and feature vectors; evaluation examples cannot be
reused in later training or gates. These are deterministic fixture splits, not
independent external scenes or independently controlled evaluator personnel.
Only the optimizer input excludes gate rows: training and evaluation still run in
the same trusted Python process. Production would require enforced isolation and
trusted dataset provenance; a string field does not authenticate a label.

The explicit fixture-aware sum rule also reaches 16/16 on each held-out group. The
adapter beats the replay-only control but not this simple rule. The two local
pointer promotions exercise the pipeline, not a recommendation to deploy a learned
replacement or evidence of real-world generalization. A third trial with deliberately
reversed new labels is rejected. The first and second accepted revisions retain their
old groups in the fixtures. Explicit rollback returns to the first revision.

The durable queue makes a submitted trial eligible again after a precommit crash;
a completed receipt is not replayed into a new release, including after rollback.
This reference worker is meant to be run serially. The current runner profiles
only fixed offline batches, not autonomous physical collection, release or continual
deployment. The fixture is small and retrospective metrics are not safety guarantees.

`evidence/training/` contains exact local tool outputs. Neither these fixtures nor
QEMU, when run, are physical hardware or Steam Deck latency acceptance.

### QEMU acceptance (isolated scratch VM)

With unpacked Debian trixie x86-64 QEMU, kernel, BusyBox and e2fsprogs packages at
`DEB_ROOT` and system Python 3.13 available, run:

```sh
export ROVER_TRAINING_ONLY=1 ROVER_QEMU_TIMEOUT=300
/usr/bin/python3 qemu-build.py "$DEB_ROOT" "$FRESH_OUTPUT"
/usr/bin/python3 qemu-run.py "$DEB_ROOT" "$FRESH_OUTPUT"
```

This uses a new 64 MiB image and no virtual NIC. The first guest queues cycle A
and asks the host to terminate QEMU while the transaction is uncommitted.
The second guest asserts the queue survived, no release committed early, and
exactly one retry succeeds before proceeding through cycle B, rejection and
rollback. Compare the receipt digests in the local evidence and guest serial
log. This is kernel/QEMU/SQLite fault evidence for the training software;
it is not a physical storage power-loss certification.
