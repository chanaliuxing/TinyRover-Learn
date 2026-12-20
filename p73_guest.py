"""Offline acceptance against a corrupt pinned copy and a real trainer kill."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from p7_guest import inspect, setup

BASE = Path("/work/pretrained_worker/base")
SCRATCH = Path("/scratch")

def launch(database, base, *extra):
    return subprocess.Popen(
        [sys.executable,"/work/pretrained_supervisor.py",str(database),str(base),str(SCRATCH),
         "--scratch-min-bytes","131072","--ledger-min-bytes","131072","--separate-filesystems",
         "--initial-seconds","0.4","--max-seconds","0.8","--max-checks","10",*extra],
        stdout=subprocess.PIPE,stderr=subprocess.PIPE)

def event(process):
    line = process.stderr.readline()
    assert line, process.poll()
    return json.loads(line)

def seeded(path):
    q, expected = setup(path)
    q.close()
    return expected

def completed(process, path, expected):
    raw, extra = process.communicate(timeout=180)
    assert process.returncode == 0, (process.returncode, extra)
    receipt = json.loads(raw)
    assert inspect(path,expected,False) == receipt
    assert not list(SCRATCH.glob("p32-worker-*"))
    return receipt

def corrupt(path):
    model = path.parent/"damaged-base"
    model.mkdir()
    for f in BASE.iterdir():
        (model/f.name).symlink_to(f)
    weights = model/"model.safetensors"
    weights.unlink()
    contents = bytearray((BASE/weights.name).read_bytes())
    contents[-1] ^= 1      # one actual byte differs; file size and name unchanged
    weights.write_bytes(contents)
    del contents
    expected = seeded(path)
    with launch(path, model) as p:
        try:
            waits = []
            for want in range(1,3):
                assert event(p)["event"] == "attempt"
                state = event(p)
                assert state["reasons"] == ["pinned_model_invalid"] and state["file"] == weights.name
                assert state["check"] == want
                assert not (Path(f"/proc/{p.pid}/task/{p.pid}/children")).read_text().strip()
                assert not list(SCRATCH.glob("p32-worker-*"))
                waits.append(state["delay_seconds"])
            inspect(path,expected)
            replacement = weights.with_name("replacement")
            replacement.symlink_to(BASE/weights.name)
            os.replace(replacement, weights)
            receipt = completed(p,path,expected)
        finally:
            if p.poll() is None:
                p.kill()
    return {"case":"one_byte_changed","waiting_delays":waits,"trainer_before_repair":False,
            "recovered_without_restart":True,"final_artifacts":len(receipt["artifacts"]),
            "old_active":expected[0],"old_receipt_sha256":expected[1]}

def kill_real_child(p):
    children = Path(f"/proc/{p.pid}/task/{p.pid}/children")
    deadline = time.monotonic()+12
    while time.monotonic() < deadline:
        ids = children.read_text().split()
        manifests = list(SCRATCH.glob("p32-worker-*/output/manifest.json"))
        if ids and manifests:
            assert len(ids) == len(manifests) == 1
            pid = int(ids[0])
            cmd = Path(f"/proc/{pid}/cmdline").read_bytes()
            assert b"/work/pretrained_worker/run_pretrained.py" in cmd
            os.kill(pid,signal.SIGKILL)
            return pid
        time.sleep(0.01)
    raise AssertionError("did not observe the running trainer child")

def interrupted(path):
    expected = seeded(path)
    with launch(path,BASE,"--max-interruptions","1") as p:
        try:
            assert event(p)["event"] == "attempt"
            child = kill_real_child(p)
            state = event(p)
            assert state["event"]=="waiting" and state["reasons"]==["trainer_interrupted"]
            assert state["signal"]==int(signal.SIGKILL) and state["interruptions"]==1
            inspect(path,expected)
            receipt = completed(p,path,expected)
        finally:
            if p.poll() is None:
                p.kill()
    return {"case":"actual_kill","child_pid":child,"signal":state["signal"],"interruptions":1,
            "recovered_without_restart":True,"final_artifacts":len(receipt["artifacts"]),
            "old_active":expected[0],"old_receipt_sha256":expected[1]}

def main():
    work = Path("/ledger")
    result = [corrupt(work/"corrupt.sqlite"),interrupted(work/"interrupted.sqlite")]
    print("P73_EVIDENCE="+json.dumps(result,sort_keys=True))

if __name__ == "__main__":
    main()
