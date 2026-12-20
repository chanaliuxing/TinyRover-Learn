"""Compare the offline VM benchmark with native on identical source and inputs."""
import json
import os
import re
import subprocess
from pathlib import Path
from sys import argv

from p43_drift import run


def acceptance(deb, out):
    kernel = next((deb/'boot').glob('vmlinuz-*'))
    cmd = [deb/'usr/bin/qemu-system-x86_64','-machine','pc,accel=tcg','-m','768','-smp','2',
           '-display','none','-vga','none','-serial','stdio','-monitor','none','-nic','none','-no-reboot',
           '-L',deb/'usr/share/qemu','-bios',deb/'usr/share/seabios/bios-256k.bin',
           '-kernel',kernel,'-initrd',out/'initramfs.cpio.gz',
           '-append','console=ttyS0 quiet panic=1 rdinit=/init']
    log = out/'p43-vm.log'
    with log.open('xb') as f:
        subprocess.run(cmd,stdout=f,stderr=subprocess.STDOUT,check=True,timeout=180,
                       env={**os.environ,'LD_LIBRARY_PATH':str(deb/'usr/lib/x86_64-linux-gnu')})
    output = log.read_text()
    required = ['VM_SHUTDOWN_CLEAN', 'Ran 10 tests'] + [name+': OK' for name in
      ('p42_cycle.py','p42-scenes.json','test_p42_cycle.py','p43_drift.py','p43-fixtures.json','test_p43_drift.py')]
    if not all(marker in output for marker in required):
        raise RuntimeError("missing guest acceptance marker")
    guest = json.loads(re.search(r'^P43_RESULT=(.+)$',output,re.M)[1])
    if guest != run():
        raise RuntimeError('native and guest results differ')
    return {"boot_id":re.search(r'^BOOT_ID=([a-f0-9-]+)$',output,re.M)[1],
            "kernel":kernel.name,"guest_tests":10,"source_checksums_verified":True,
            "host_matches_guest":True,"clean_shutdown":True,"benchmark":guest}


if __name__=="__main__":
    print(json.dumps(acceptance(*(Path(s).resolve() for s in argv[1:])),sort_keys=True,indent=2))
