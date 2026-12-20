"""Offline boundary test using actual Linux signals and supervised processes."""
import json
import os
from pathlib import Path
import signal
import time

from p73_guest import BASE, SCRATCH, completed, event, launch, seeded
from p7_guest import inspect


def running_trainer(process):
    children=Path(f"/proc/{process.pid}/task/{process.pid}/children")
    until=time.monotonic()+15
    while time.monotonic()<until:
        pids=children.read_text().split()
        if pids:
            assert len(pids)==1
            pid=int(pids[0])
            try:
                argv=Path(f"/proc/{pid}/cmdline").read_bytes()
            except FileNotFoundError:
                continue
            if b"/work/pretrained_worker/run_pretrained.py" in argv:
                assert os.getpgid(pid)==pid
                return pid
        time.sleep(0.01)
    raise AssertionError("trainer process was not observed")


def interrupted(path, deadline):
    expected=seeded(path)
    args=["--trainer-seconds","5"] if deadline else []
    with launch(path,BASE,*args) as p:
        try:
            assert event(p)["event"]=="attempt"
            child=running_trainer(p)
            if deadline:
                # Force the actual child to remain alive beyond the deadline.
                os.kill(child,signal.SIGSTOP)
            else:
                os.kill(p.pid,signal.SIGTERM)
            stdout,stderr=p.communicate(timeout=25)
            events=[json.loads(line) for line in stderr.splitlines()]
            assert stdout==b"" and p.returncode==(75 if deadline else 143), (p.returncode,stderr)
            assert events[-1]["event"]==("trainer_deadline" if deadline else "supervisor_stopped"), events
            assert not Path(f"/proc/{child}").exists()
            assert not list(SCRATCH.glob("p32-worker-*"))
            inspect(path,expected)
        finally:
            if p.poll() is None:
                p.kill()
    with launch(path,BASE) as p:
        receipt=completed(p,path,expected)
    with launch(path,BASE) as p:
        stdout,stderr=p.communicate(timeout=30)
        assert p.returncode==0 and json.loads(stdout) is None, stderr
    return {"case":"trainer_deadline" if deadline else "supervisor_sigterm",
            "interrupted_exit":75 if deadline else 143,"child_reaped":True,"scratch_clean":True,
            "prior_active":expected[0],"prior_receipt_sha256":expected[1],
            "restarted_invocation":True,"repeated_invocation_empty":True,
            "final_artifacts":len(receipt["artifacts"])}


if __name__=="__main__":
    root=Path("/ledger")
    cases=[interrupted(root/"deadline.sqlite",True),interrupted(root/"stop.sqlite",False)]
    print("P74_EVIDENCE="+json.dumps(cases,sort_keys=True))
