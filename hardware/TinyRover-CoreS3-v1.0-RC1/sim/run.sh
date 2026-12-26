#!/bin/sh
# Simulation only: no network, the repository read-only, results in OUT.
#   sim/run.sh OUT train|exam [options of drive.py]
set -eu
out=$(cd "$1" && pwd); shift
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../../.." && pwd)
rc=hardware/TinyRover-CoreS3-v1.0-RC1
exec docker run --rm --network none --cpus "${SIM_CPUS:-5}" -v "$root:/repo:ro" -v "$out:/out" \
  -e PYTHONDONTWRITEBYTECODE=1 -e TF_CPP_MIN_LOG_LEVEL=3 -e TF_NUM_INTRAOP_THREADS="${SIM_THREADS:-5}" -e OMP_NUM_THREADS="${SIM_THREADS:-5}" \
  tinyrover-drive-sim sh -euc '
    cd /repo/'"$rc"'
    python -c "import sys; sys.path.insert(0, \"tests\"); import real_gate; real_gate.build(\"/tmp\")"
    mode=$1; shift
    exec python sim/drive.py "$mode" /out --gate /tmp/gate.so "$@"' sh "$@"
