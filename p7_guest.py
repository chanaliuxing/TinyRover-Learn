"""Offline storage recovery acceptance on a disposable database and guest tmpfs."""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

from pretrained_queue import Queue, digest, storage_boundary
from training_cycle import dataset

JOB = "candidate"

def proof(q):
    active = q.lab.active()
    receipt, = q.db.execute("SELECT receipt FROM trials WHERE id='cycle-a'").fetchone()
    assert active[0] != "base" and receipt
    return active[0], digest(receipt.encode())

def inspect(path, expected, pending=True):
    q = Queue(path)
    try:
        assert proof(q) == expected
        rows = q.artifacts(JOB)
        status = q.status(JOB)
        if pending:
            assert status == {"status": "pending"} and not rows
        else:
            assert status["status"] == "finished" and not status["published"]
            assert len(rows) == 5
            assert {n: digest(body) for n, _, body in rows} == status["artifacts"]
            assert all(sha == status["artifacts"][n] for n, sha, _ in rows)
        return status
    finally:
        q.close()

def setup(path):
    assert not path.exists(), "acceptance requires a fresh disposable database"
    q = Queue(path)
    q.lab.submit(*dataset()[0])
    assert q.lab.work_one()["promoted"]
    q.submit(JOB)
    return q, proof(q)

def recover(q, base, expected):
    receipt = q.work(base)
    assert inspect(q.path, expected, False) == receipt
    assert q.work(base) is None
    return receipt

def db_full(path, base):
    q, expected = setup(path)
    try:
        pages, = q.db.execute("PRAGMA page_count").fetchone()
        q.db.execute(f"PRAGMA max_page_count={pages}")
        trace = []
        q.db.set_trace_callback(lambda sql: trace.append(sql.split(maxsplit=3)[:3]))
        try:
            q.work(base)
        except sqlite3.Error as exc:
            assert exc.sqlite_errorcode == sqlite3.SQLITE_FULL
            assert storage_boundary(exc) == "ledger"
            assert ["INSERT", "INTO", "pretrained_artifacts"] in trace
            assert ["COMMIT"] not in trace, trace
            assert not q.db.in_transaction
        else:
            raise AssertionError("expected actual SQLite size limit")
        finally:
            q.db.set_trace_callback(None)
        inspect(path, expected)
        q.db.execute(f"PRAGMA max_page_count={pages + 1024}")
        return {"error":"SQLITE_FULL","at":"artifact INSERT","page_limit":pages,
                "previous_active":expected[0],"previous_receipt_sha256":expected[1],
                "final_artifacts":len(recover(q, base, expected)["artifacts"])}
    finally:
        q.close()

def commit_busy(path, base):
    q, expected = setup(path)
    reader = sqlite3.connect(path)
    try:
        # A real reader holds a shared lock: writes fit in the page cache,
        # but DELETE-mode COMMIT cannot acquire the exclusive lock.
        reader.execute("BEGIN")
        reader.execute("SELECT id FROM pointer").fetchall()
        q.db.execute("PRAGMA busy_timeout=0")
        trace = []
        q.db.set_trace_callback(lambda sql: trace.append(sql.split()[0]))
        try:
            q.work(base)
        except sqlite3.Error as exc:
            assert exc.sqlite_errorcode == sqlite3.SQLITE_BUSY
            assert "COMMIT" in trace and trace[-1] == "ROLLBACK", trace
            assert not q.db.in_transaction
        else:
            raise AssertionError("expected actual commit contention")
        finally:
            q.db.set_trace_callback(None)
            reader.rollback()
        inspect(path, expected)
        return {"error":"SQLITE_BUSY","at":"COMMIT","rollback_observed":True,
                "previous_active":expected[0],"previous_receipt_sha256":expected[1],
                "final_artifacts":len(recover(q, base, expected)["artifacts"])}
    finally:
        reader.close()
        q.close()

def temp_fail(path, base, tiny_tmp):
    q, expected = setup(path)
    q.close()
    assert os.statvfs(tiny_tmp).f_bavail * os.statvfs(tiny_tmp).f_frsize == 4096
    t = subprocess.run([sys.executable, str(Path(__file__).with_name("pretrained_queue.py")),
                        str(path), "work", str(base)], text=True, capture_output=True,
                       env={**os.environ, "TMPDIR":str(tiny_tmp)}, check=False)
    assert t.returncode == 75 and t.stdout == "", t
    assert t.stderr.splitlines() == [
        "trainer output: ENOSPC",
        '{"status": "retryable_storage_error", "boundary": "trainer_output"}'], t.stderr
    inspect(path, expected)
    return {"error":"ENOSPC","at":"trainer output","stdout_empty":True,
            "exit":t.returncode,"tmp_bytes":4096,
            "previous_active":expected[0],"previous_receipt_sha256":expected[1]}

def main():
    p = argparse.ArgumentParser()
    p.add_argument("work",type=Path)
    p.add_argument("base",type=Path)
    p.add_argument("tmp",type=Path,nargs="?")
    p.add_argument("--resume",action="store_true")
    a = p.parse_args()
    if a.resume:
        prior = json.loads((a.work/"p7-before.json").read_text())
        assert "trainer" in prior
        for name, key in (("limit", "database"), ("commit", "commit")):
            record = prior[key]
            inspect(a.work/f"{name}.sqlite",
                    (record["previous_active"], record["previous_receipt_sha256"]), False)
        record = prior["trainer"]
        expected = (record["previous_active"], record["previous_receipt_sha256"])
        path = a.work/"trainer.sqlite"
        inspect(path, expected)
        q = Queue(path)
        try:
            receipt = recover(q, a.base, expected)
        finally:
            q.close()
        result = {"previous_cases_restored":2,"trainer_final_artifacts":len(receipt["artifacts"]),
                  "prior_receipts_preserved":True, "published":False}
    else:
        result = {"sqlite":sqlite3.sqlite_version,"database":db_full(a.work/"limit.sqlite", a.base),
                  "commit":commit_busy(a.work/"commit.sqlite",a.base)}
        if a.tmp:
            result["trainer"] = temp_fail(a.work/"trainer.sqlite", a.base, a.tmp)
            (a.work/"p7-before.json").write_text(json.dumps(result))
    print("P7_EVIDENCE="+json.dumps(result,sort_keys=True))

if __name__ == "__main__":
    main()
