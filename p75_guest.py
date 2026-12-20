"""Checks for the disposable systemd guest only; never run on a physical device."""
import json
import hashlib
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from p7_guest import inspect, setup

UNIT = "tinyrover-trainer.service"
LEDGER = Path("/var/lib/tinyrover")
DB = LEDGER / "queue.sqlite"
SCRATCH = LEDGER / "scratch"
FIX = Path("/var/lib/tinyrover-vm-evidence")
OVERRIDE = Path("/etc/systemd/system", UNIT + ".d", "acceptance.conf")


def ctl(*args, check=True):
    return subprocess.run(["systemctl", *args], text=True, check=check,
                          stdout=subprocess.PIPE).stdout.strip()


def prop(name):
    return ctl("show", UNIT, "--property", name, "--value")


def until(fn, seconds=90):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if (result := fn()):
            return result
        time.sleep(0.02)
    raise AssertionError("timed out: " + repr(fn))


def journal(invocation=None):
    args = ["journalctl", "-b", "-o", "json", "--no-pager", "-u", UNIT]
    if invocation:
        args.append("_SYSTEMD_INVOCATION_ID=" + invocation)
    return [json.loads(line) for line in subprocess.check_output(args, text=True).splitlines()]


def message(rows, event):
    for row in rows:
        try:
            parsed = json.loads(row["MESSAGE"])
        except (TypeError, ValueError):
            continue
        if isinstance(parsed, dict) and parsed.get("event") == event:
            return parsed


def trainer(parent):
    children = Path(f"/proc/{parent}/task/{parent}/children")
    try:
        for child in children.read_text().split():
            if b"run_pretrained.py" in Path(f"/proc/{child}/cmdline").read_bytes():
                return int(child)
    except FileNotFoundError:
        return None


def stopped(child):
    assert not Path(f"/proc/{child}").exists()
    assert not list(SCRATCH.glob("p32-worker-*"))


def unit_run():
    p = int(prop("MainPID"))
    i = prop("InvocationID")
    assert p > 0 and len(i) == 32 and int(i, 16) != 0
    return p, i


def prepare():
    FIX.mkdir()
    LEDGER.mkdir(exist_ok=True)
    q, expected = setup(DB)
    q.close()
    (FIX / "expected.json").write_text(json.dumps(expected))
    subprocess.run(["chown", "-R", "tinyrover:tinyrover", str(LEDGER)], check=True)
    OVERRIDE.parent.mkdir(exist_ok=True)
    OVERRIDE.write_text(
        "[Service]\nExecStart=\nExecStart=/usr/bin/python3 /opt/tinyrover/pretrained_supervisor.py "
        "/var/lib/tinyrover/queue.sqlite /opt/tinyrover/pretrained_worker/base /var/lib/tinyrover/scratch "
        "--trainer-seconds=12 --initial-seconds=1 --max-seconds=2 --max-checks=50\n"
    )


def execute():
    assert ctl("is-enabled", UNIT) == "enabled"
    verified = Path("/opt/tinyrover/p75-inputs.sha256")
    subprocess.run(["sha256sum", "--quiet", "-c", str(verified)], cwd=verified.parent, check=True)
    source_digest = hashlib.file_digest(verified.open("rb"), "sha256").hexdigest()
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    expected = tuple(json.loads((FIX / "expected.json").read_text()))
    if not (FIX / "interrupted.json").exists():
        pid, invocation = unit_run()
        until(lambda: message(journal(invocation), "waiting"))
        assert message(journal(invocation), "waiting")["reasons"] == ["scratch_unavailable"]
        ctl("start", UNIT)
        assert unit_run() == (pid, invocation)
        SCRATCH.mkdir()
        subprocess.run(["chown", "tinyrover:tinyrover", str(SCRATCH)], check=True)
        child = until(lambda: trainer(pid))
        os.kill(child, signal.SIGSTOP)
        ctl("stop", UNIT)
        stopped(child)
        assert prop("Result") == "success"
        until(lambda: message(journal(invocation), "supervisor_stopped"))
        inspect(DB, expected)

        ctl("start", UNIT)
        pid, inv_deadline = unit_run()
        assert inv_deadline != invocation
        child = until(lambda: trainer(pid))
        os.kill(child, signal.SIGSTOP)
        until(lambda: prop("ActiveState") == "failed")
        stopped(child)
        assert prop("ExecMainStatus") == "75" and prop("NRestarts") == "0"
        until(lambda: message(journal(inv_deadline), "trainer_deadline"))
        inspect(DB, expected)
        OVERRIDE.unlink()
        result = {"boot_id": boot, "pid1": Path("/proc/1/comm").read_text().strip(),
                  "source_manifest_sha256": source_digest, "singleton": True, "stop": "success", "deadline_exit": 75,
                  "invocation_stop": invocation, "invocation_deadline": inv_deadline,
                  "child_reaped": True, "scratch_clean": True, "pending": True}
        (FIX / "interrupted.json").write_text(json.dumps(result))
        print("P75_INTERRUPTED=" + json.dumps(result), flush=True)
    else:
        before = json.loads((FIX / "interrupted.json").read_text())
        assert before["boot_id"] != boot
        until(lambda: bool(message(journal(), "attempt")))
        until(lambda: prop("ActiveState") in ("inactive", "failed"), seconds=180)
        assert prop("Result") == "success"
        receipt = inspect(DB, expected, False)
        def report():
            rows = journal()
            reports = [(index, row) for index, row in enumerate(rows)
                       if row["MESSAGE"] == "{" and "_STREAM_ID" in row]
            if not reports:
                return None
            assert len(reports) == 1
            index, row = reports[0]
            inv = row["_SYSTEMD_INVOCATION_ID"]
            stream_id = row["_STREAM_ID"]
            messages = [r["MESSAGE"] for r in rows[index:] if r.get("_STREAM_ID") == stream_id]
            try:
                parsed = json.loads("\n".join(messages))
            except json.JSONDecodeError:
                if "}" in messages:
                    raise
                return None
            assert parsed == receipt
            return inv
        inv = until(report)
        assert inv not in (before["invocation_stop"], before["invocation_deadline"])
        assert not list(SCRATCH.glob("p32-worker-*"))
        ctl("start", UNIT)
        until(lambda: prop("ActiveState") in ("inactive", "failed"))
        assert prop("Result") == "success" and inspect(DB, expected, False) == receipt
        until(lambda: any(r["MESSAGE"] == "null" for r in journal()))
        assert len([r for r in journal() if r["MESSAGE"] == "{" and "_STREAM_ID" in r]) == 1
        print("P75_RECOVERED=" + json.dumps({
            "boot_id": boot, "pid1": Path("/proc/1/comm").read_text().strip(),
            "source_manifest_sha256": source_digest, "invocation_recovered": inv, "receipts": 1, "artifacts": len(receipt["artifacts"]),
            "published": receipt["published"], "previous_active": expected[0],
            "previous_receipt_sha256": expected[1], "retry_empty": True,
        }), flush=True)


if __name__ == "__main__":
    assert Path("/proc/1/comm").read_text().strip() == "systemd"
    (prepare if sys.argv[1:] == ["--prepare"] else execute)()
