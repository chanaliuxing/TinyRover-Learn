"""Boot offline twice and independently compare persisted VM receipts to native."""
import json
import os
import re
import subprocess
from pathlib import Path
from sys import argv

from p42_cycle import run


def accept(deb, out):
    disk = out/'p42-guest.raw'
    with disk.open('xb') as f:
        f.truncate(64*1024*1024)
    env = {**os.environ, 'LD_LIBRARY_PATH': str(deb/'usr/lib/x86_64-linux-gnu')}
    subprocess.run([deb/'usr/sbin/mke2fs', '-q', '-t', 'ext4', '-F', disk], env=env, check=True)
    args = [deb/'usr/bin/qemu-system-x86_64','-machine','pc,accel=tcg','-m','768','-smp','2',
            '-display','none','-vga','none','-serial','stdio','-monitor','none','-nic','none','-no-reboot',
            '-L',deb/'usr/share/qemu','-bios',deb/'usr/share/seabios/bios-256k.bin',
            '-kernel',next((deb/'boot').glob('vmlinuz-*')),'-initrd',out/'initramfs.cpio.gz',
            '-append','console=ttyS0 quiet panic=1 rdinit=/init',
            '-drive',f'file={disk},format=raw,if=virtio,cache=writethrough']
    ids, reports = [], []
    for i in (1, 2):
        with (out/f'p42-vm-{i}.log').open('wb') as log:
            subprocess.run(args, stdout=log, stderr=subprocess.STDOUT, env=env, check=True, timeout=180)
        content = (out/f'p42-vm-{i}.log').read_text()
        if not all(line in content for line in (
            'p42_cycle.py: OK', 'p42-scenes.json: OK', 'test_p42_cycle.py: OK',
            'Ran 5 tests', 'VM_SHUTDOWN_CLEAN'
        )):
            raise RuntimeError(f'Boot {i} acceptance markers missing')
        reports.append(json.loads(re.search(r'^P42_RESULT=(.+)$',content,re.M)[1]))
        ids.append(re.search(r'^BOOT_ID=([a-f0-9-]+)$',content,re.M)[1])
    host = run(out/'native.sqlite', [1,2])
    if ids[0] == ids[1] or reports != [[host[0]], [host[0],host[1],host[1]]]:
        raise RuntimeError('Boot IDs or receipt chains do not match acceptance')
    return {"kernel":next((deb/'boot').glob('vmlinuz-*')).name,
            "boot_ids":ids, "guest_tests_per_boot":5, "host_and_guest_receipts_match":True,
            "duplicate_generation_returns_existing_receipt":True,
            "clean_shutdowns":2, "generations":host}


if __name__ == "__main__":
    report = accept(Path(argv[1]).resolve(),Path(argv[2]).resolve())
    print(json.dumps(report,sort_keys=True,indent=2))
