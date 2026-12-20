"""Guest-only fault/replay acceptance. Disk is a QEMU-only scratch image."""
from pathlib import Path
import subprocess
import sys
import time

from roverloop import digest
from training_cycle import Lab, dataset

disk = Path("/persist")
marker = disk/"training-first-boot"
db = disk/"training.sqlite"
boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
lab = Lab(db)
a, b, bad = dataset()
if not marker.exists():
    print("BOOT_A="+boot,flush=True)
    lab.submit(*a)
    marker.write_text(boot)
    subprocess.run(["/bin/busybox","sync"],check=True)
    def cut():
        print("POWER_CUT_NOW",flush=True)
        time.sleep(30)
        raise RuntimeError("host fault injector did not stop the guest")
    lab.work_one(fault=cut)
    raise RuntimeError("unreachable")
print("BOOT_B="+boot,flush=True)
assert marker.read_text()!=boot
assert lab.active()[0]=="base"
assert lab.db.execute("select count(*) from trials").fetchone()[0]==0
assert lab.db.execute("select count(*) from pending").fetchone()[0]==1
first = lab.work_one()
assert first["promoted"] and lab.work_one() is None
lab.submit(*b)
lab.submit(*bad)
second, rejected = lab.work_one(), lab.work_one()
assert second["promoted"] and not rejected["promoted"] and lab.work_one() is None
rolled = lab.rollback(second["active"],"offline rollback exercise")
assert rolled == first["active"]
lab.close()
print("TRAINING_RECEIPT_SHA=" + digest(dict(receipts=[first,second,rejected],active_after_rollback=rolled)),flush=True)
subprocess.run([sys.executable,"-m","unittest","-v","test_training_cycle","test_roverloop","test_replay_queue"], check=True)
print("TRAINING_VM_PASS",flush=True)
