"""Compare recovery decisions, manifests and artifact names across host and VM."""
import json,sys
from pathlib import Path
from pretrained_queue import canonical,digest
one,two=map(lambda p:Path(p).read_text().splitlines(),sys.argv[1:3])
local=json.loads(Path(sys.argv[3]).read_text())
got=json.loads(next(x.split('=',1)[1] for x in two if x.startswith('P32_RESULTS=')))
assert next(x.split('=',1)[1] for x in two if x.startswith('TRAINING_RECEIPT_SHA='))==digest(canonical(got).encode())
assert next(x.split('=',1)[1] for x in one if x.startswith('BOOT_A='))!=next(x.split('=',1)[1] for x in two if x.startswith('BOOT_B='))
assert any('HOST: QEMU process killed before guest transaction commit' in x for x in one)
assert 'TRAINING_VM_PASS' in two and 'VM_SHUTDOWN_CLEAN' in two
assert len(got['artifacts'])==len(local['artifacts'])==5
assert got['artifacts'].keys()==local['artifacts'].keys()
assert got['artifacts']['manifest.json']==local['artifacts']['manifest.json']
assert {k:v for k,v in got.items() if k!='artifacts'}=={k:v for k,v in local.items() if k!='artifacts'}
print('Host and VM agree on manifest, final decisions and artifact inventory. Each environment independently verified its own artifact hashes.')
