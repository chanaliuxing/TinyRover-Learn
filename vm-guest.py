"""QEMU integration, two independent kernel boots of one isolated block image."""
import json
import os
import time
from pathlib import Path
from replay_queue import Queue, demo_job

disk = Path('/persist')
state = disk/'test-ledger.sqlite'
boot_id = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
q = Queue(state)
first = disk/'first-boot.txt'
if not first.exists():
    first.write_text(boot_id)
    with first.open() as handle: os.fsync(handle.fileno())
    os.sync()
    assert q.enqueue('valid',demo_job())
    assert q.enqueue('poisoned',demo_job(bad=True))
    print('PENDING_BEFORE_CUT='+str(q.db.execute('SELECT count(*) FROM queue').fetchone()[0]),flush=True)
    print('BOOT_A='+boot_id,flush=True)
    def interrupt():
        print('POWER_CUT_NOW',flush=True)
        time.sleep(45)
        raise RuntimeError('host did not cut power')
    q.work(interrupt)
    raise AssertionError('unexpected commit')
assert boot_id != first.read_text().strip()
print('BOOT_B='+boot_id,flush=True)
assert q.active()=='V0'
print('RECOVERED_QUEUE='+str(q.db.execute('SELECT id, receipt IS NULL FROM queue ORDER BY seq').fetchall()),flush=True)
assert q.db.execute('SELECT count(*) FROM queue WHERE receipt IS NULL').fetchone()[0]==2
admitted=q.work()
denied=q.work()
assert admitted['status']=='promoted'
assert denied['status']=='rejected' and denied['reason']=='old_task_regression'
assert q.work() is None and q.active()==admitted['candidate']
assert q.db.execute('SELECT count(*) FROM releases').fetchone()[0]==2
assert q.rollback(admitted['candidate'],'VM manual rollback verification')=='V0'
assert q.db.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
print('QEMU_RECEIPTS='+json.dumps([admitted,denied],sort_keys=True),flush=True)
from vision_replay import make_demo, compile_job
pixels=Path('/tmp/image-samples')
v=Queue('/tmp/image-queue.sqlite')
v.enqueue('image',compile_job(make_demo(pixels),pixels))
trial=v.work()
assert trial['reason']=='prefer_fixed_rule' and v.active()=='V0'
print('VISION_TRIAL='+json.dumps({k:trial[k] for k in ['before','after','fixed_rule','same_budget_control','status','reason']},sort_keys=True),flush=True)
v.close()
from hashlib import sha256
from fork_sim import run
closed_loop = run()
canonical = json.dumps(closed_loop,sort_keys=True,separators=(',',':')).encode()
print('FORK_SIM_COUNTS='+json.dumps(closed_loop['counts'],sort_keys=True),flush=True)
print('FORK_SIM_SHA256='+sha256(canonical).hexdigest(),flush=True)
from challenge_scenes import run as run_stress, digest
stress = run_stress()
print('STRESS_COUNTS='+json.dumps(stress['counts'],sort_keys=True),flush=True)
print('STRESS_SHA256='+digest(stress),flush=True)
from marker_identity import run as run_marker
marker = run_marker()
print('MARKER_COUNTS='+json.dumps(marker['counts'],sort_keys=True),flush=True)
print('MARKER_SHA256='+digest(marker),flush=True)
from camera_bench import run as run_camera
cam = run_camera()
print('CAMERA_COUNTS='+json.dumps(cam['counts'],sort_keys=True),flush=True)
print('CAMERA_COUNTS_SHA256='+digest(cam['counts']),flush=True)
if Path('/reference').is_dir():
    from recorded_bench import bench
    photos = bench('/reference')
    print('PHOTO_RESULTS='+json.dumps(photos,sort_keys=True),flush=True)
    print('PHOTO_SHA256='+digest(photos),flush=True)
print('VM_ACCEPTANCE_PASS',flush=True)
q.close()
