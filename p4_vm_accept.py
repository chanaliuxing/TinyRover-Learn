"""Boot the exact training slice in a networkless Debian x86-64 Linux VM."""
import argparse,gzip,os,re,shutil,stat,subprocess,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent/"pretrained_worker"))
from pretrained import HASHES,digest

def main():
    p=argparse.ArgumentParser()
    p.add_argument('debian');p.add_argument('deps');p.add_argument('output')
    a=p.parse_args();deb=Path(a.debian).resolve();deps=Path(a.deps).resolve()
    out=Path(a.output).resolve();out.mkdir(exist_ok=False,parents=True);root=out/'initroot'
    here=Path(__file__).resolve().parent
    for name in ('bin','proc','sys','dev','tmp','work','work/base','usr/bin'):
        (root/name).mkdir(parents=True,exist_ok=True)
    def install(src,path):
        dest=root/path.lstrip('/');dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(src,dest)
    install(deb/'usr/bin/busybox','bin/busybox')
    (root/'bin/sh').symlink_to('busybox')
    python=Path('/usr/bin/python3.13');stdlib=Path('/usr/lib/python3.13')
    install(python,'usr/bin/python3')
    ignore=shutil.ignore_patterns('__pycache__','*.pyc','tests','test')
    shutil.copytree(stdlib,root/'usr/lib/python3.13',ignore=ignore)
    shutil.copytree(deps,root/'opt/deps',ignore=ignore,symlinks=False)
    # Wheel dependencies live in the copied wheel directories; copy host OS-linked dependencies too.
    oslibs=set()
    for binary in [python,*stdlib.glob('lib-dynload/*.so'),*deps.rglob('*.so'),*deps.rglob('*.so.*')]:
        if not binary.is_file():continue
        res=subprocess.run(['ldd',str(binary)],capture_output=True,text=True)
        for match in re.findall(r'(?m)(/[a-zA-Z0-9_.+/\-]+)\s+\(',res.stdout):
            path=Path(match)
            if path.is_file() and not path.resolve().is_relative_to(deps): oslibs.add(path)
    for lib in sorted(oslibs):install(lib,str(lib))
    files=['p4_episode.py','p4_eval.py','test_p4_episode.py','p4-layouts.json','pretrained_worker/pretrained.py']
    for f in files:install(here/f,'work/'+f)
    for f in HASHES:install(here/'pretrained_worker'/'base'/f,'work/pretrained_worker/base/'+f)
    (root/'work/source.sha256').write_text(''.join(f'{digest((here/f).read_bytes())}  {f}\n' for f in files))
    init=root/'init'
    init.write_text("""#!/bin/sh
b=/bin/busybox
$b mount -t proc proc /proc
$b mount -t sysfs sys /sys
$b mount -t devtmpfs dev /dev
exec >/dev/console 2>&1
trap '$b poweroff -f' EXIT
set -e
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 PYTHONPATH=/opt/deps
export PATH=/bin:/usr/bin
cd /work
echo VM_KERNEL=$($b uname -r) BOOT_ID=$($b cat /proc/sys/kernel/random/boot_id)
$b sha256sum -c source.sha256
/usr/bin/python3 -m unittest -v test_p4_episode
/usr/bin/python3 p4_eval.py pretrained_worker/base
echo P4_VM_ACCEPTED
""")
    init.chmod(0o755)
    with gzip.open(out/'training.cpio.gz','wb',compresslevel=2) as f:
        def put(name,mode,data,ino):
            name=name.encode()
            fields=[ino,mode,0,0,1,0,len(data),0,0,0,0,len(name)+1,0]
            f.write(b'070701'+b''.join(f'{x:08x}'.encode() for x in fields))
            f.write(name+b'\x00'+b'\x00'*(-(111+len(name))%4))
            f.write(data+b'\x00'*(-len(data)%4))
        for i,q in enumerate(sorted(root.rglob('*')),1):
            mode=q.lstat().st_mode
            data=os.readlink(q).encode() if stat.S_ISLNK(mode) else q.read_bytes() if q.is_file() else b''
            put(str(q.relative_to(root)),mode,data,i)
        put('TRAILER!!!',0,b'',i+1)
    qemu=deb/'usr/bin/qemu-system-x86_64'
    firmware=deb/'usr/share/qemu'
    env=os.environ.copy()
    env['LD_LIBRARY_PATH']=str(deb/'usr/lib/x86_64-linux-gnu')+':'+str(deb/'lib/x86_64-linux-gnu')
    cmd=[str(qemu),'-L',str(firmware),'-bios',str(deb/'usr/share/seabios/bios-256k.bin'),'-machine','pc,accel=tcg',
         '-nodefaults','-display','none','-serial','stdio','-monitor','none','-nic','none','-m','1024',
         '-kernel',str(next((deb/'boot').glob('vmlinuz-*'))),'-initrd',str(out/'training.cpio.gz'),
         '-append','console=ttyS0 quiet loglevel=3 panic=5','-no-reboot']
    with (out/'serial.log').open('wb') as f:
        r=subprocess.run(cmd,env=env,stdout=f,stderr=subprocess.STDOUT,timeout=150)
    log=(out/'serial.log').read_text(errors='replace')
    print(log)
    if r.returncode!=0 or 'P4_VM_ACCEPTED' not in log or 'Power down' not in log:
        raise RuntimeError(f'VM did not verify cleanly, exit {r.returncode}')
    print('HOST_EXIT=0')
if __name__=='__main__':main()
