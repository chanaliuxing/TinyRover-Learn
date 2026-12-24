import hashlib,json,os,shutil,subprocess,sys,time,contextlib
from pathlib import Path
from test_donkey_replay import fixture
from donkey_queue import VisualQueue
r=Path('/opt/rover-boot/data')
data=r/'captures'
routes={'old':['room-2'],'new':['room-3']}
db=r/'ledger.sqlite'
state=r/'boot1.json'
def show():
    return subprocess.check_output(['systemctl','show','donkey-boot.service','-p','MainPID','-p','InvocationID','-p','ActiveState'],text=True).strip()
def boot():
    return Path('/proc/sys/kernel/random/boot_id').read_text().strip()
def wait(n):
    deadline=time.monotonic()+1500
    while time.monotonic()<deadline:
        try:
            with contextlib.closing(VisualQueue(db)) as q:
                rows=q.db.execute('SELECT id,receipt FROM visual_jobs ORDER BY seq').fetchall()
                if len(rows)==n and all(x[1] is not None for x in rows):
                    result=[]
                    for job,raw in rows:
                        receipt=json.loads(raw)
                        assert receipt['published'] is False and receipt['decision']!='improved'
                        artifacts=q.db.execute('SELECT name,sha256,body FROM visual_artifacts WHERE job=? ORDER BY name',(job,)).fetchall()
                        assert len(artifacts)==3
                        for name,h,body in artifacts:
                            assert hashlib.sha256(body).hexdigest()==h
                            if name=='report.json':
                                report=json.loads(body)
                                assert report['stop_evidence']['new']['status']=='not_tested'
                                assert report['stop_evidence']['new']['missed_stop'] is None
                        result.append({'id':job,'receipt':receipt,'sha256':hashlib.sha256(raw).hexdigest()})
                    assert q.shadow_jobs()==[] and q.review_state()['job'] is None
                    return result
        except Exception as exc:
            if isinstance(exc,AssertionError):raise
            print('POLL',type(exc).__name__,str(exc),flush=True)
        time.sleep(2)
    raise TimeoutError('receipt did not finish')
if sys.argv[1:]==['seed']:
    (r/'routes.json').write_text(json.dumps(routes))
    fixture(data)
    shutil.rmtree(data/'room-3-STOP')
    print('SEED synthetic first batch',flush=True)
    sys.exit(0)
print('BOOT_ID',boot(),'PID1',Path('/proc/1/comm').read_text().strip(),flush=True)
assert Path('/proc/1/comm').read_text().strip()=='systemd'
assert 'ActiveState=active' in show()
a=show()
subprocess.run(['systemctl','start','donkey-boot.service'],check=True)
assert show()==a
print('SINGLE_INSTANCE',a.replace('\n',' '),flush=True)
if not state.exists():
    first=wait(1)
    print('BOOT1_RECEIPT',json.dumps(first),flush=True)
    subprocess.run(['systemctl','stop','donkey-boot.service'],check=True)
    assert 'MainPID=0' in show()
    ready=r/'ready';ready.mkdir()
    fixture(ready,groups=(4,))
    (ready/'room-4-STOP').rename(data/'room-4-STOP')
    with contextlib.closing(VisualQueue(db)) as q:
        pending=q.submit(data,routes,follow_latest=True)
        assert pending['status']=='pending'
        assert pending['job']!=first[0]['id']
        assert q.db.execute('SELECT count(*) FROM visual_jobs').fetchone()==(2,)
    subprocess.run(['systemctl','start','donkey-boot.service'],check=True)
    pid=int(subprocess.check_output(['systemctl','show','donkey-boot.service','-p','MainPID','--value'],text=True))
    child=None
    deadline=time.monotonic()+120
    while time.monotonic()<deadline:
        kids=Path(f'/proc/{pid}/task/{pid}/children').read_text().split()
        for k in kids:
            try:
                cmd=Path(f'/proc/{k}/cmdline').read_bytes()
            except FileNotFoundError:
                continue
            if b'donkey_replay.py' in cmd and b'compare' in cmd:
                child=int(k); break
        if child: break
        time.sleep(.2)
    assert child is not None
    print('BOOT1_ACTIVE_TRAINER',child,flush=True)
    subprocess.run(['systemctl','stop','donkey-boot.service'],check=True)
    assert 'MainPID=0' in show() and not Path(f'/proc/{child}').exists()
    with contextlib.closing(VisualQueue(db)) as q:
        assert q.status(pending['job'])['status']=='pending'
        assert q.db.execute('SELECT count(*) FROM visual_artifacts WHERE job=?',(pending['job'],)).fetchone()==(0,)
    print('BOOT1_INTERRUPTED_WITHOUT_RECEIPT',flush=True)
    state.write_text(json.dumps({'boot':boot(),'first':first,'pending':pending,'unit':a}))
    print('BOOT1_PENDING',json.dumps(pending),flush=True)
else:
    old=json.loads(state.read_text())
    assert old['boot']!=boot() and old['unit']!=a
    second=wait(2)
    assert second[0]==old['first'][0]
    assert second[1]['id']==old['pending']['job']
    print('BOOT2_TWO_RECEIPTS',json.dumps(second),flush=True)
    print('PASS_SYSTEMD_BOOT_RECOVERY',flush=True)
    subprocess.run(['systemctl','stop','donkey-boot.service'],check=True)
    assert 'MainPID=0' in show()
os.sync()
subprocess.run(['systemctl','poweroff','--no-block'],check=True)
