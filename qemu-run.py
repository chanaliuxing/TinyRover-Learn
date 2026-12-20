"""Run offline fault-injection acceptance; never targets a physical disk."""
import json
import os
import re
from pathlib import Path
import selectors
import subprocess
import sys
import time

deb=Path(sys.argv[1]).resolve()
out=Path(sys.argv[2]).resolve()
kernel=next((deb/'boot').glob('vmlinuz-*'))
disk=out/'guest-only.raw'
if disk.exists(): raise SystemExit('Use a fresh output directory to create a new VM disk')
with disk.open('xb') as f:f.truncate(64*1024*1024)
env={**os.environ,'LD_LIBRARY_PATH':str(deb/'usr/lib/x86_64-linux-gnu')}
subprocess.run([str(deb/'usr/sbin/mke2fs'),'-q','-t','ext4','-F',str(disk)],env=env,check=True)
args=[str(deb/'usr/bin/qemu-system-x86_64'),'-machine','pc,accel=tcg','-m',("1024M" if any(os.environ.get(k)=="1" for k in ("ROVER_PRETRAINED_ONLY","ROVER_P7_ONLY","ROVER_P72_ONLY","ROVER_P73_ONLY","ROVER_P74_ONLY")) else "768M"),'-smp','2',
      '-display','none','-vga','none','-serial','stdio','-monitor','none','-nic','none','-no-reboot',
      '-L',str(deb/'usr/share/qemu'),'-bios',str(deb/'usr/share/seabios/bios-256k.bin'),
      '-kernel',str(kernel),'-initrd',str(out/'initramfs.cpio.gz'),'-append','console=ttyS0 quiet panic=1 rdinit=/init',
      '-drive',f'file={disk},format=raw,if=virtio,cache=writethrough']
def boot(number,kill_at=None):
    with (out/f'vm-boot-{number}.log').open('wb') as log, subprocess.Popen(
        args,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT) as p, selectors.DefaultSelector() as sel:
        sel.register(p.stdout,selectors.EVENT_READ)
        pending=b''
        all_output=b''
        end=time.monotonic()+int(os.environ.get("ROVER_QEMU_TIMEOUT", "180"))
        try:
            while time.monotonic()<end:
                if not sel.select(0.5):continue
                data=os.read(p.stdout.fileno(),8192)
                if not data:
                    p.wait(timeout=10)
                    break
                log.write(data);log.flush()
                all_output+=data
                if kill_at and kill_at in all_output:
                    p.kill();p.wait(timeout=5)
                    log.write(b'\nHOST: QEMU process killed before guest transaction commit.\n')
                    return all_output
            if p.poll() is None:raise TimeoutError('VM did not finish; inspect serial log')
            if p.returncode!=0:raise RuntimeError('QEMU terminated with error; inspect serial log')
            if kill_at:raise RuntimeError('Fault trigger never reached')
            return all_output
        finally:
            if p.poll() is None:p.kill()

if os.environ.get("ROVER_P74_ONLY") == "1":
    output = boot(1).decode().replace('\r', '')
    evidence = re.findall(r'^P74_EVIDENCE=(.+)$', output, re.M)
    boot_id = re.findall(r'^BOOT_ID=([0-9a-f-]+)$', output, re.M)
    kernel = re.findall(r'^GUEST_KERNEL=(.+)$', output, re.M)
    if len(evidence) != 1 or len(boot_id) != 1 or len(kernel) != 1 or 'VM_SHUTDOWN_CLEAN' not in output:
        raise RuntimeError('missing P7.4 shutdown or evidence')
    cases = json.loads(evidence[0])
    assert [c['final_artifacts'] for c in cases] == [5,5]
    assert [c['interrupted_exit'] for c in cases] == [75,143]
    assert all(c['child_reaped'] and c['scratch_clean'] and c['repeated_invocation_empty'] for c in cases)
    (out/'p74-result.json').write_text(json.dumps(
        {'boot_id':boot_id[0],'kernel':kernel[0],'clean_shutdown':True,'cases':cases},
        indent=2,sort_keys=True)+'\n')
    print('P7.4 QEMU acceptance passed:',out)
    sys.exit(0)
if os.environ.get("ROVER_P73_ONLY") == "1":
    output = boot(1).decode().replace('\r', '')
    evidence = re.findall(r'^P73_EVIDENCE=(.+)$', output, re.M)
    boot_id = re.findall(r'^BOOT_ID=([0-9a-f-]+)$', output, re.M)
    kernel = re.findall(r'^GUEST_KERNEL=(.+)$', output, re.M)
    if len(evidence) != 1 or len(boot_id) != 1 or len(kernel) != 1 or 'VM_SHUTDOWN_CLEAN' not in output:
        raise RuntimeError('missing P7.3 shutdown or evidence')
    cases = json.loads(evidence[0])
    assert [c['final_artifacts'] for c in cases] == [5,5]
    assert not cases[0]['trainer_before_repair'] and cases[1]['signal'] == 9
    (out/'p73-result.json').write_text(json.dumps(
        {'boot_id':boot_id[0],'kernel':kernel[0],'clean_shutdown':True,'cases':cases},
        indent=2,sort_keys=True)+'\n')
    print('P7.3 QEMU acceptance passed:',out)
    sys.exit(0)
if os.environ.get("ROVER_P72_ONLY") == "1":
    output = boot(1).decode().replace('\r', '')
    evidence = re.findall(r'^P72_EVIDENCE=(.+)$', output, re.M)
    boot_id = re.findall(r'^BOOT_ID=([0-9a-f-]+)$', output, re.M)
    kernel = re.findall(r'^GUEST_KERNEL=(.+)$', output, re.M)
    if len(evidence) != 1 or len(boot_id) != 1 or len(kernel) != 1 or 'VM_SHUTDOWN_CLEAN' not in output:
        raise RuntimeError('missing P7.2 shutdown or evidence')
    result = json.loads(evidence[0])
    assert [c['final_artifacts'] for c in result['cases']] == [5,5,5]
    assert result['exhaustion']['trainer_attempts'] == 0
    report = {'boot_id':boot_id[0],'kernel':kernel[0],'clean_shutdown':True,'evidence':result}
    (out/'p72-result.json').write_text(json.dumps(report,indent=2,sort_keys=True)+'\n')
    print('P7.2 QEMU acceptance passed:',out)
    sys.exit(0)
if os.environ.get("ROVER_P7_ONLY") == "1":
    results = []
    for n in (1, 2):
        output = boot(n).decode().replace('\r', '')
        evidence = re.findall(r'^P7_EVIDENCE=(.+)$', output, re.M)
        boot_id = re.findall(r'^BOOT_ID=([0-9a-f-]+)$', output, re.M)
        kernel = re.findall(r'^GUEST_KERNEL=(.+)$', output, re.M)
        if len(evidence) != 1 or len(boot_id) != 1 or len(kernel) != 1 or 'VM_SHUTDOWN_CLEAN' not in output:
            raise RuntimeError(f'missing P7 shutdown or evidence: boot {n}')
        results.append({'boot_id':boot_id[0],'kernel':kernel[0],'clean_shutdown':True,
                        'evidence':json.loads(evidence[0])})
    first,second = results
    assert first['boot_id'] != second['boot_id']
    assert first['evidence']['database']['error'] == 'SQLITE_FULL'
    assert first['evidence']['commit']['error'] == 'SQLITE_BUSY'
    assert first['evidence']['trainer']['error'] == 'ENOSPC'
    assert second['evidence']['trainer_final_artifacts'] == 5
    (out/'p7-result.json').write_text(json.dumps(results,indent=2,sort_keys=True)+'\n')
    print('P7 QEMU acceptance passed:',out)
    sys.exit(0)
first=boot(1,b'POWER_CUT_NOW')
second=boot(2)
if os.environ.get("ROVER_TRAINING_ONLY") == "1" or os.environ.get("ROVER_PRETRAINED_ONLY") == "1":
    if not (b"BOOT_A=" in first and b"BOOT_B=" in second
            and b"TRAINING_RECEIPT_SHA=" in second and b"TRAINING_VM_PASS" in second
            and b"VM_SHUTDOWN_CLEAN" in second):
        raise RuntimeError("training acceptance evidence missing")
else:
    assert b'BOOT_A=' in first and b'BOOT_B=' in second and b'CAMERA_COUNTS_SHA256=' in second and b'MARKER_SHA256=' in second and b'STRESS_SHA256=' in second and b'FORK_SIM_SHA256=' in second and b'VM_ACCEPTANCE_PASS' in second and b'VM_SHUTDOWN_CLEAN' in second
print('QEMU VM acceptance passed; logs:',out)
