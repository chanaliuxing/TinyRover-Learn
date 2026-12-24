#!/bin/bash
set -euxo pipefail
root=/opt/rover-boot
mkdir -p "$root/src" "$root/deps" "$root/data/captures" "$root/data/scratch"
tar -C "$root/src" -xzf /mnt/rover-seed/source.tar.gz
tar -C "$root/deps" -xzf /mnt/rover-seed/deps.tar.gz
cp /mnt/rover-seed/bootcheck.py "$root/"
cp /mnt/rover-seed/donkey-boot.service /mnt/rover-seed/donkey-boot-check.service /etc/systemd/system/
export PYTHONPATH="$root/deps:$root/src/hardware/TinyRover-CoreS3-v1.0-RC1/host:$root/src/hardware/TinyRover-CoreS3-v1.0-RC1/tests:$root/src"
python3 "$root/bootcheck.py" seed
systemctl daemon-reload
systemctl enable donkey-boot.service donkey-boot-check.service
systemctl start --no-block donkey-boot-check.service
