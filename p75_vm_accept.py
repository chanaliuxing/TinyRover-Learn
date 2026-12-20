"""Launch three actual offline systemd boots against a disposable Debian overlay.

Set QEMU/QEMU_IMG and optionally BIOS_DIR, using a trusted pre-fetched Debian
trixie genericcloud amd64 QCOW2 and a directory with pinned CPython 3.13 wheels
installed for amd64. Run with pycdlib available on the host.
"""
import argparse
import io
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tarfile

import pycdlib


USER_DATA = """#cloud-config
runcmd:
  - [bash, -ec, 'export TERM=dumb SYSTEMD_COLORS=0 SYSTEMD_PAGER=cat; mkdir -p /mnt/seed; mount -o ro LABEL=CIDATA /mnt/seed; tar -xzf /mnt/seed/project.tar.gz -C /; umount /mnt/seed; chmod -R a+rX /opt/tinyrover; useradd --system --no-create-home tinyrover; cd /opt/tinyrover; PYTHONPATH=/opt/tinyrover/deps OPENBLAS_NUM_THREADS=1 /usr/bin/python3 p75_guest.py --prepare; systemd-analyze verify /etc/systemd/system/tinyrover-trainer.service /etc/systemd/system/tinyrover-vm-observer.service; systemctl daemon-reload; systemctl enable tinyrover-trainer tinyrover-vm-observer; echo P75_PREPARED >/dev/ttyS0; systemctl --no-block poweroff']
"""
OBSERVER = """[Unit]
Description=Disposable TinyRover VM acceptance observer
After=tinyrover-trainer.service

[Service]
Type=oneshot
WorkingDirectory=/opt/tinyrover
Environment=PYTHONPATH=/opt/tinyrover/deps OPENBLAS_NUM_THREADS=1 PYTHONDONTWRITEBYTECODE=1
ExecStart=/usr/bin/python3 /opt/tinyrover/p75_guest.py
ExecStopPost=/usr/bin/systemctl --no-block poweroff
TimeoutStartSec=240
StandardOutput=journal+console
StandardError=journal+console

[Install]
WantedBy=multi-user.target
"""


def make_inputs(out, deps):
    root = Path(__file__).resolve().parent
    (out / "observer").write_text(OBSERVER)
    inputs = ("p75_guest.py", "p7_guest.py", "pretrained_supervisor.py",
                     "pretrained_queue.py", "trainer_lifecycle.py", "training_cycle.py", "roverloop.py",
                     "pretrained_worker/pretrained.py", "pretrained_worker/run_pretrained.py",
                     "pretrained_worker/base/model.safetensors", "pretrained_worker/base/config.json",
                     "pretrained_worker/base/vocab.txt")
    checked = [*( (root / n, n) for n in inputs ),
               (root / "deploy/tinyrover-trainer.service",
                "/etc/systemd/system/tinyrover-trainer.service")]
    manifest = "".join(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {name}\n"
                       for path, name in checked)
    (out / "p75-inputs.sha256").write_text(manifest)
    with tarfile.open(out / "project.tar.gz", "w:gz", compresslevel=1) as tar:
        tar.add(out / "p75-inputs.sha256", arcname="opt/tinyrover/p75-inputs.sha256")
        for name in inputs:
            tar.add(root / name, arcname="opt/tinyrover/" + name)
        tar.add(deps, arcname="opt/tinyrover/deps")
        tar.add(root / "deploy/tinyrover-trainer.service",
                arcname="etc/systemd/system/tinyrover-trainer.service")
        tar.add(out / "observer", arcname="etc/systemd/system/tinyrover-vm-observer.service")
    iso = pycdlib.PyCdlib()
    iso.new(interchange_level=3, rock_ridge="1.09", vol_ident="CIDATA")
    for short, real, val in (
        ("USER.;1", "user-data", USER_DATA),
        ("META.;1", "meta-data", "instance-id: tinyrover-p75\nlocal-hostname: tinyrover-vm\n"),
        ("NET.;1", "network-config", "version: 2\nethernets:\n  isolated:\n    match:\n      macaddress: \"52:54:00:12:34:75\"\n    addresses: [192.0.2.10/24]\n"),
    ):
        data = val.encode()
        iso.add_fp(io.BytesIO(data), len(data), "/" + short, rr_name=real)
    iso.add_file(str(out / "project.tar.gz"), "/PROJ.TAR;1", rr_name="project.tar.gz")
    iso.write(str(out / "seed.iso"))
    iso.close()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("base", "deps", "out"):
        p.add_argument(name, type=lambda x: Path(x).resolve())
    a = p.parse_args()
    a.out.mkdir()
    make_inputs(a.out, a.deps)
    overlay = a.out / "disposable.qcow2"
    subprocess.run([os.getenv("QEMU_IMG", "qemu-img"), "create", "-f", "qcow2",
                    "-F", "qcow2", "-b", str(a.base), str(overlay)], check=True)
    opts = []
    if biosdir := os.getenv("BIOS_DIR"):
        opts = ["-L", biosdir, "-bios", str(Path(biosdir) / "bios-256k.bin")]
    results = {}
    for boot, marker in enumerate(("P75_PREPARED", "P75_INTERRUPTED", "P75_RECOVERED"), 1):
        log = a.out / f"boot-{boot}.log"
        print(f"Boot {boot}: {log}", flush=True)
        with log.open("wb") as f:
            subprocess.run([os.getenv("QEMU", "qemu-system-x86_64"), *opts,
                            "-machine", "pc,accel=tcg", "-cpu", "max", "-m", "1024", "-smp", "2",
                            "-nographic", "-monitor", "none", "-no-reboot",
                            "-netdev", "hubport,id=isolated,hubid=75",
                            "-device", "virtio-net-pci,netdev=isolated,mac=52:54:00:12:34:75,romfile=",
                            "-drive", f"file={overlay},if=virtio,format=qcow2",
                            "-cdrom", str(a.out / "seed.iso")],
                           stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                           timeout=300, check=True)
        lines = log.read_text(errors="replace").splitlines()
        matches = ([line for line in lines if line.strip() == marker] if boot == 1 else
                   [line[line.index(marker + "="):] for line in lines if marker + "=" in line])
        assert len(matches) == 1, (marker, log)
        if boot > 1:
            results[marker] = json.loads(matches[0].split("=", 1)[1])
    assert results["P75_INTERRUPTED"]["boot_id"] != results["P75_RECOVERED"]["boot_id"]
    expected = hashlib.sha256((a.out / "p75-inputs.sha256").read_bytes()).hexdigest()
    assert all(record["source_manifest_sha256"] == expected for record in results.values())
    (a.out / "evidence.json").write_text(json.dumps(results, indent=2) + "\n")
    print("P7.5 passed:", a.out / "evidence.json")


if __name__ == "__main__":
    main()
