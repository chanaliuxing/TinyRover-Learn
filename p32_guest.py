from pathlib import Path
import json,os,sys,time
from pretrained_queue import Queue, digest, canonical
p=Path(sys.argv[1]);base=Path(sys.argv[2]);q=Queue(p/'offline.sqlite')
ident=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
control=p/'initial.boot'
if not control.exists():
    q.submit('reference')
    with control.open('w') as f:f.write(ident);f.flush();os.fsync(f.fileno())
    os.sync()
    print('BOOT_A='+ident,flush=True)
    def fault():
        print('POWER_CUT_NOW: TRAINED, ARTIFACTS AND RECEIPT UNCOMMITTED',flush=True)
        while True:time.sleep(1)
    q.work(base,fault)
    raise AssertionError('host should kill VM')
print('BOOT_B='+ident,flush=True)
assert ident!=control.read_text()
assert q.status('reference')=={'status':'pending'}
assert q.artifacts('reference')==[]
assert q.lab.active()[0]=='base'
r=q.work(base)
assert r==q.status('reference') and r['published'] is False
assert all(x['decision']=='rejected' for x in r['decisions'])
assert len(q.artifacts('reference'))==5
for n,h,body in q.artifacts('reference'):assert h==digest(body)==r['artifacts'][n]
assert q.work(base) is None and q.lab.active()[0]=='base'
print('TRAINING_RECEIPT_SHA='+digest(canonical(r).encode()))
print('P32_RESULTS='+json.dumps(r))
print('TRAINING_VM_PASS')
q.close()
