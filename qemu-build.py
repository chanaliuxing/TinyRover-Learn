"""Build an offline x86_64 Linux guest root using local Debian packages."""
import gzip
import lzma
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

deb=Path(sys.argv[1]).resolve()
out=Path(sys.argv[2]).resolve()
out.mkdir(parents=True,exist_ok=True)
root=out/'initroot'; root.mkdir(exist_ok=True)
here=Path(__file__).resolve().parent
for name in ('bin','proc','sys','dev','persist','tmp','work','modules','usr/bin'):
    (root/name).mkdir(parents=True,exist_ok=True)
def install(src,path):
    dest=root/path.lstrip('/')
    dest.parent.mkdir(parents=True,exist_ok=True)
    shutil.copy2(src,dest)
install(deb/'usr/bin/busybox','bin/busybox')
if not (root/'bin/sh').exists(): (root/'bin/sh').symlink_to('busybox')
ver=subprocess.check_output(['/usr/bin/python3','-c','import sys;print(f"{sys.version_info.major}.{sys.version_info.minor}")'],text=True).strip()
python=Path('/usr/bin/python'+ver)
stdlib=Path('/usr/lib/python'+ver)
install(python,'usr/bin/python3')
shutil.copytree(stdlib,root/stdlib.relative_to('/'),dirs_exist_ok=True,ignore=shutil.ignore_patterns('__pycache__','*.pyc','test','tests'))
for binary in [python,*stdlib.glob('lib-dynload/*.so')]:
    output=subprocess.run(['ldd',str(binary)],capture_output=True,text=True).stdout
    for p in re.findall(r'(?m)(/[a-zA-Z0-9_.+/\-]+)\s+\(',output):
        if Path(p).is_file(): install(p,p)
deps=Path(sys.argv[3]).resolve() if len(sys.argv)>3 else None
if deps is not None:
    shutil.copytree(deps,root/'opt/vision',ignore=shutil.ignore_patterns('__pycache__','*.pyc','tests'))
    required=((deps/'cv2/cv2.abi3.so', * (deps/'numpy/_core').glob('*.so'))
       if not any(os.environ.get(k) == "1" for k in ("ROVER_PRETRAINED_ONLY","ROVER_P7_ONLY","ROVER_P72_ONLY","ROVER_P73_ONLY","ROVER_P74_ONLY"))
       else tuple(deps.rglob('*.so')))
    for binary in required:
        output=subprocess.check_output(['ldd',str(binary)],text=True)
        for path in re.findall(r'(?m)(/[a-zA-Z0-9_.+/\-]+)\s+\(',output):
            if Path(path).is_file() and not Path(path).is_relative_to(deps):
                install(path,path)
for file in here.glob('*.py'): install(file,'work/'+file.name)
if len(sys.argv)>4:
    from recorded_bench import FILE_DIGESTS
    photos=Path(sys.argv[4]).resolve()
    for path in FILE_DIGESTS:
        install(photos/path, 'reference/'+path)
modules={p.name.split('.ko')[0]:p for p in (deb/'usr/lib/modules').rglob('*.ko.xz')}
done=set()
def mod(name):
    if name in done:return
    p=modules[name]; payload=lzma.decompress(p.read_bytes())
    deps=re.search(rb'\x00depends=([^\x00]*)',payload)
    if deps:
        for dep in deps[1].decode().split(','):
            if dep and dep in modules:mod(dep)
    (root/'modules'/f'{len(done):02}-{name}.ko').write_bytes(payload)
    done.add(name)
for name in ['virtio_blk','crc32c_generic','ext4']:mod(name)
init=root/'init'
init.write_text("""#!/bin/sh
b=/bin/busybox
$b mount -t proc proc /proc
$b mount -t sysfs sys /sys
$b mount -t devtmpfs dev /dev
exec >/dev/console 2>&1
set -e
for m in /modules/*; do $b insmod "$m"; done
$b mount -t ext4 /dev/vda /persist
export PYTHONDONTWRITEBYTECODE=1
export PATH=/bin:/usr/bin
export PYTHONPATH=/opt/vision
export OPENBLAS_NUM_THREADS=1
cd /work
echo GUEST_KERNEL=$($b uname -r)
if [ -f /persist/first-boot.txt ]; then
  /usr/bin/python3 -m unittest -v
fi
/usr/bin/python3 vm-guest.py
$b sync
$b umount /persist
echo VM_SHUTDOWN_CLEAN
$b poweroff -f
""")
if os.environ.get("ROVER_TRAINING_ONLY") == "1":
    init.write_text("""#!/bin/sh
b=/bin/busybox
$b mount -t proc proc /proc
$b mount -t sysfs sys /sys
$b mount -t devtmpfs dev /dev
exec >/dev/console 2>&1
set -e
for m in /modules/*; do $b insmod "$m"; done
$b mount -t ext4 /dev/vda /persist
export PYTHONDONTWRITEBYTECODE=1
export PATH=/bin:/usr/bin
cd /work
echo GUEST_KERNEL=$($b uname -r)
/usr/bin/python3 vm-training.py
$b sync
$b umount /persist
echo VM_SHUTDOWN_CLEAN
$b poweroff -f
""")
if os.environ.get("ROVER_PRETRAINED_ONLY") == "1":
    if deps is None: raise SystemExit("Pretrained VM needs installed NumPy and SciPy wheels")
    for name in ('pretrained.py','run_pretrained.py','base/model.safetensors','base/vocab.txt','base/config.json'):
        install(here/'pretrained_worker'/name,'work/pretrained_worker/'+name)
    from hashlib import sha256
    received=['pretrained_queue.py','candidate_store.py','trainer_lifecycle.py','p32_guest.py','training_cycle.py','roverloop.py',
              'pretrained_worker/pretrained.py','pretrained_worker/run_pretrained.py',
              'pretrained_worker/base/model.safetensors','pretrained_worker/base/vocab.txt','pretrained_worker/base/config.json']
    (root/'work/p32.sha256').write_text(''.join(sha256((here/name).read_bytes()).hexdigest()+'  '+name+'\n' for name in received))
    init.write_text("""#!/bin/sh
b=/bin/busybox
$b mount -t proc proc /proc
$b mount -t sysfs sys /sys
$b mount -t devtmpfs dev /dev
exec >/dev/console 2>&1
trap '$b poweroff -f' EXIT
set -e
for m in /modules/*; do $b insmod "$m"; done
$b mount -t ext4 /dev/vda /persist
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 PYTHONPATH=/opt/vision
cd /work
echo GUEST_KERNEL=$($b uname -r)
/bin/busybox sha256sum -c p32.sha256
/usr/bin/python3 p32_guest.py /persist /work/pretrained_worker/base
$b sync
$b umount /persist
echo VM_SHUTDOWN_CLEAN
""")
if os.environ.get("ROVER_P7_ONLY") == "1":
    if deps is None: raise SystemExit("P7 requires NumPy and SciPy")
    from hashlib import sha256
    worker_files = ('pretrained.py','run_pretrained.py','base/model.safetensors',
                    'base/vocab.txt','base/config.json')
    for name in worker_files:
        install(here/'pretrained_worker'/name,'work/pretrained_worker/'+name)
    checked = ('p7_guest.py','pretrained_queue.py','candidate_store.py','trainer_lifecycle.py','training_cycle.py','roverloop.py',
               *(f'pretrained_worker/{name}' for name in worker_files))
    (root/'work/p7.sha256').write_text(''.join(
        sha256((here/name).read_bytes()).hexdigest()+'  '+name+'\n' for name in checked))
    init.write_text("""#!/bin/sh
b=/bin/busybox
$b mount -t proc proc /proc
$b mount -t sysfs sys /sys
$b mount -t devtmpfs dev /dev
exec >/dev/console 2>&1
trap '$b poweroff -f' EXIT
set -e
for m in /modules/*; do $b insmod "$m"; done
$b mount -t ext4 /dev/vda /persist
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 PYTHONPATH=/opt/vision
cd /work
echo GUEST_KERNEL=$($b uname -r)
echo BOOT_ID=$($b cat /proc/sys/kernel/random/boot_id)
$b sha256sum -c p7.sha256
if [ -f /persist/p7-before.json ]; then
    /usr/bin/python3 p7_guest.py /persist /work/pretrained_worker/base --resume
else
    $b mkdir /tiny
    $b mount -t tmpfs -o size=4096,nr_inodes=32 tmpfs /tiny
    /usr/bin/python3 p7_guest.py /persist /work/pretrained_worker/base /tiny
    $b umount /tiny
fi
$b sync
$b umount /persist
echo VM_SHUTDOWN_CLEAN
""")

if any(os.environ.get(k) == "1" for k in ("ROVER_P72_ONLY","ROVER_P73_ONLY","ROVER_P74_ONLY")):
    check = next((x for x in ("p74","p73") if os.environ.get(f"ROVER_{x.upper()}_ONLY") == "1"), "p72")
    if deps is None: raise SystemExit("P7.2 requires NumPy and SciPy")
    from hashlib import sha256
    worker_files = ('pretrained.py','run_pretrained.py','base/model.safetensors',
                    'base/vocab.txt','base/config.json')
    for name in worker_files:
        install(here/'pretrained_worker'/name,'work/pretrained_worker/'+name)
    checked = (f'{check}_guest.py','p7_guest.py','pretrained_supervisor.py','pretrained_queue.py',
               'training_cycle.py','roverloop.py','trainer_lifecycle.py','candidate_store.py',
               *(('p73_guest.py',) if check == 'p74' else ()),
               *(f'pretrained_worker/{name}' for name in worker_files))
    (root/f'work/{check}.sha256').write_text(''.join(
        sha256((here/name).read_bytes()).hexdigest()+'  '+name+'\n' for name in checked))
    init.write_text("""#!/bin/sh
b=/bin/busybox
$b mount -t proc proc /proc
$b mount -t sysfs sys /sys
$b mount -t devtmpfs dev /dev
exec >/dev/console 2>&1
trap '$b poweroff -f' EXIT
set -e
for m in /modules/*; do $b insmod "$m"; done
$b mkdir /ledger /scratch
$b mount -t ext4 /dev/vda /ledger
$b mount -t tmpfs -o size=524288,nr_inodes=64 tmpfs /scratch
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 PYTHONPATH=/opt/vision
cd /work
echo GUEST_KERNEL=$($b uname -r)
echo BOOT_ID=$($b cat /proc/sys/kernel/random/boot_id)
$b sha256sum -c p72.sha256
/usr/bin/python3 p72_guest.py
$b sync
$b umount /scratch
$b umount /ledger
echo VM_SHUTDOWN_CLEAN
""".replace("p72", check))
if os.environ.get("ROVER_P42_ONLY") == "1":
    from hashlib import sha256
    install(here/'p42-scenes.json', 'work/p42-scenes.json')
    checked = ('p42_cycle.py', 'p42-scenes.json', 'test_p42_cycle.py')
    (root/'work/p42.sha256').write_text(''.join(
        sha256((here/name).read_bytes()).hexdigest()+'  '+name+'\n' for name in checked))
    init.write_text("""#!/bin/sh
b=/bin/busybox
$b mount -t proc proc /proc
$b mount -t sysfs sys /sys
$b mount -t devtmpfs dev /dev
exec >/dev/console 2>&1
trap '$b poweroff -f' EXIT
set -e
for m in /modules/*; do $b insmod "$m"; done
$b mount -t ext4 /dev/vda /persist
export PYTHONDONTWRITEBYTECODE=1
cd /work
echo GUEST_KERNEL=$($b uname -r)
echo BOOT_ID=$($b cat /proc/sys/kernel/random/boot_id)
$b sha256sum -c p42.sha256
/usr/bin/python3 -m unittest -v test_p42_cycle
if [ -e /persist/cycles.sqlite ]; then
    /usr/bin/python3 p42_cycle.py /persist/cycles.sqlite 1 2 2
else
    /usr/bin/python3 p42_cycle.py /persist/cycles.sqlite 1
fi
$b sync
$b umount /persist
echo VM_SHUTDOWN_CLEAN
""")
if os.environ.get("ROVER_P43_ONLY") == "1":
    from hashlib import sha256
    install(here/'p42-scenes.json', 'work/p42-scenes.json')
    install(here/'p43-fixtures.json', 'work/p43-fixtures.json')
    checked = ('p42_cycle.py', 'p42-scenes.json', 'test_p42_cycle.py',
               'p43_drift.py', 'p43-fixtures.json', 'test_p43_drift.py')
    (root/'work/p43.sha256').write_text(''.join(
        sha256((here/name).read_bytes()).hexdigest()+'  '+name+'\n' for name in checked))
    init.write_text("""#!/bin/sh
b=/bin/busybox
$b mount -t proc proc /proc
$b mount -t sysfs sys /sys
$b mount -t devtmpfs dev /dev
exec >/dev/console 2>&1
trap '$b poweroff -f' EXIT
set -e
export PYTHONDONTWRITEBYTECODE=1
cd /work
echo GUEST_KERNEL=$($b uname -r)
echo BOOT_ID=$($b cat /proc/sys/kernel/random/boot_id)
$b sha256sum -c p43.sha256
/usr/bin/python3 -m unittest -v test_p43_drift test_p42_cycle
/usr/bin/python3 -c 'import p43_drift,json;print("P43_RESULT="+json.dumps(p43_drift.run(),sort_keys=True))'
echo VM_SHUTDOWN_CLEAN
""")
init.chmod(0o755)
with gzip.open(out/'initramfs.cpio.gz','wb',compresslevel=3) as f:
    def put(name,mode,data,ino):
        fields=[ino,mode,0,0,1,0,len(data),0,0,0,0,len(name)+1,0]
        f.write(b'070701'+b''.join(f'{x:08x}'.encode() for x in fields))
        f.write(name+b'\x00'+b'\x00'*(- (111+len(name))%4))
        f.write(data+b'\x00'*(-len(data)%4))
    for i,p in enumerate(sorted(root.rglob('*')),1):
        mode=p.lstat().st_mode
        data=os.readlink(p).encode() if stat.S_ISLNK(mode) else p.read_bytes() if p.is_file() else b''
        put(str(p.relative_to(root)).encode(),mode,data,i)
    put(b'TRAILER!!!',0,b'',i+1)
print('initramfs ready', sorted(done))
