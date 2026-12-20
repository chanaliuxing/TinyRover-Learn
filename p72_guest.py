"""Exercise the real supervisor against disposable guest storage boundaries."""
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import time

from p7_guest import JOB, inspect, setup
from pretrained_supervisor import probe, run, work_once

def allocate(path, n):
    with path.open("xb",buffering=0) as f:
        buf = b"0" * 4096
        for _ in range(n // 4096):
            assert f.write(buf) == len(buf)

def event_from(p):
    if not select.select([p.stderr],[],[],20)[0]:
        raise AssertionError("timed out waiting for supervisor state")
    line = p.stderr.readline()
    assert line
    return json.loads(line)

def options():
    return dict(scratch_bytes=128*1024, ledger_bytes=128*1024,
                separate=True, initial=0.20, maximum=0.40, max_checks=10)

def cli_case(where, base, scratch, ledger, block, reason):
    q, expected = setup(ledger)
    q.close()
    if where == "ledger_low":
        allocate(block, probe(ledger.parent).free_bytes - 64*1024)
    fallback = Path("/tmp")
    assert probe(fallback).free_bytes > 1024*1024
    signature = set(fallback.glob("p32-worker-*"))
    command = [sys.executable,str(Path(__file__).with_name("pretrained_supervisor.py")),
               str(ledger),str(base),str(scratch),"--scratch-min-bytes","131072",
               "--ledger-min-bytes","131072","--separate-filesystems",
               "--initial-seconds","0.2","--max-seconds","0.4","--max-checks","10"]
    with subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                          env={**os.environ,"TMPDIR":str(fallback)}) as p:
        try:
            before = time.monotonic()
            waits = [event_from(p), event_from(p)]
            assert all(x["event"] == "waiting" and x["reasons"] == [reason] for x in waits), waits
            assert [x["delay_seconds"] for x in waits] == [0.2,0.4]
            assert time.monotonic() - before >= 0.2
            assert not set(fallback.glob("p32-worker-*")) - signature
            assert not list(scratch.glob("p32-worker-*"))
            inspect(ledger,expected)
            # Release only this scenario's space or path. Do not restart the supervisor.
            if block.is_file():
                block.unlink()
            else:
                block.rename(scratch)
            pid = p.pid
            stdout, stderr = p.communicate(timeout=150)
            assert p.pid == pid and p.returncode == 0, (p.returncode, stderr)
        finally:
            if p.poll() is None:
                p.kill()
    after = [json.loads(line) for line in stderr.splitlines()]
    attempts = [e for e in after if e["event"] == "attempt"]
    assert len(attempts) == 1
    volume = attempts[0]["volumes"]
    assert volume["scratch"]["device"] != volume["ledger"]["device"]
    assert inspect(ledger,expected,False) == json.loads(stdout)
    assert not set(fallback.glob("p32-worker-*")) - signature
    return {"case":where,"reason":reason,"waiting_before_relief":len(waits),
            "delays_seconds":[e["delay_seconds"] for e in waits],"attempts_after_relief":1,
            "same_process_resumed":True,"distinct_filesystems":True,
            "fallback_worker_dirs":0,"previous_active":expected[0],
            "previous_receipt_sha256":expected[1],"final_artifacts":len(json.loads(stdout)["artifacts"])}

def late_fill(base,scratch,ledger):
    q, expected = setup(ledger)
    q.close()
    fill = scratch / "late-fill"
    calls, events = [], []
    def attempt(db, base_path, exact_scratch):
        calls.append(exact_scratch)
        if len(calls) == 1:
            allocate(fill, probe(exact_scratch).free_bytes - 4096)
        return work_once(db, base_path, exact_scratch)
    def event(data):
        events.append(data)
        if data["event"] == "waiting":
            assert data["reasons"] == ["trainer_output"], data
            inspect(ledger,expected)
            fill.unlink()
    code, receipt = run(ledger,base,scratch,event=event,attempt=attempt,**options())
    assert code == 0 and inspect(ledger,expected,False) == receipt
    assert calls == [scratch,scratch]
    return {"case":"scratch_after_preflight","events":[x["event"] for x in events],
            "runtime_reason":events[1]["reasons"][0],"previous_active":expected[0],
            "previous_receipt_sha256":expected[1],"final_artifacts":len(receipt["artifacts"])}

def main():
    base = Path("/work/pretrained_worker/base")
    scratch, ledger = Path("/scratch"), Path("/ledger")
    missing = scratch / "absent"
    staged = scratch / "staged"
    staged.mkdir()
    cases = [cli_case("scratch_missing",base,missing,ledger/"missing.sqlite",staged,
                      "scratch_unavailable")]
    # Prepare the second ledger on the disk that will actually run out of space;
    # then allocate only enough to leave room for read-only inspection.
    low = ledger / "hold"
    cases.append(cli_case("ledger_low",base,missing,ledger/"low.sqlite",low,"ledger_capacity"))
    cases.append(late_fill(base,missing,ledger/"late.sqlite"))
    events = []
    code, receipt = run(ledger/"late.sqlite",base,scratch/"never-created",event=events.append,
                        **(options()|{"max_checks":3}))
    assert code == 75 and receipt is None
    assert [e["event"] for e in events] == ["waiting","waiting","retry_exhausted"]
    print("P72_EVIDENCE="+json.dumps({"cases":cases,"exhaustion":{"checks":len(events),"trainer_attempts":0,
                                                            "exit":code}},sort_keys=True))

if __name__ == "__main__":
    main()
