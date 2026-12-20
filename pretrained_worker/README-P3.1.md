# TinyRover P3.1 · Pretrained LoRA training gate

This slice tests a real pretrained open-source model in the offline training path, not camera quality. It uses Google's Apache-2.0 BERT-Tiny, a small English **text** model, with its official frozen weights. It is not a vision model or a motor policy. Base weights are not bundled. `fetch_base.py` downloads the pinned revision and verifies file hashes. The constrained tokenizer is only for our ASCII whole-word synthetic fixture and is not a general WordPiece implementation. NumPy implements the two encoder blocks and pooler; the frozen readout is fitted only on old data. The rank-four `B @ A` adapter modifies the pretrained pooler inside the forward pass. The training updates only its 1,024 parameters.

```sh
python -m pip install numpy==2.3.5 scipy==1.16.3
python fetch_base.py
OPENBLAS_NUM_THREADS=1 python -m unittest -v
OPENBLAS_NUM_THREADS=1 python run_pretrained.py base new-trial
```

`evidence/manifest.json` records 80 synthetic, designed text episodes in five distinct groups. Training features/labels exclude whole held-out layouts; duplicate text, session, and scene checks run before training. Tests use separate scene groups but share a small synthetic generator; this is not a blind external deployment test. The fixture-aware fixed rule uses the two known vocabulary pairs, never the held-out labels. It is deliberately a challenging comparator for this simple, keyword-solvable task.

Each old-data control and each candidate uses the same 32-record unique budget, starting model and seed-derived schedule of 100 minibatch updates of 16 examples. The candidate replaces half the old reservoir with independently simulated labelled novel descriptions. Three seeds are repeated trials on **the same** held-out scenes, not 48 independent scenes. The new-data acceptance gate rejects ties with the fixed rule, any observed false GO, old regression, and lack of improvement over equal-budget and frozen baselines. All three trained adapters were rejected for tying the fixed rule. Included .npz files are rejected research artifacts with the same frozen readout included for reproducibility, **not deployable releases**.

The previous durable queue, forced interruption and rollback were verified separately in TinyRover-Training-Loop.zip using a toy model. This trainer is offline and deliberately does not alter that queue, a release pointer, or hardware. Next integrate this trainer as a replaceable worker behind the durable queue, then run multiple independent, action-conditioned simulated episodes where a simple parser does not already solve the task.
