"""Compare observed evaluation and gate decisions; do not require cross-BLAS bitwise adapters."""
import argparse,json
from pathlib import Path
p=argparse.ArgumentParser()
p.add_argument('host_report');p.add_argument('serial_log')
a=p.parse_args()
local=json.loads(Path(a.host_report).read_text())
lines=Path(a.serial_log).read_text().splitlines()
assert any('TRAINING_VM_ACCEPTED' in l for l in lines)
vm=json.loads(next(l for l in lines if l.startswith('{"variant":')))
for r in (local,vm):
    r.pop('environment')
    for run in r['runs']:run.pop('adapter_sha256')
assert local==vm, 'guest and host disagree on protocol/decisions'
print('Host and guest match: input manifest, base files, budgets, per-seed metrics, decisions, and rejection reasons.')
