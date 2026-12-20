"""Durable offline research job: the adapter and receipt finalize together."""
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
import argparse
import errno
import fcntl
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time

from training_cycle import Lab
from trainer_lifecycle import check_stop, run_trainer

HERE=Path(__file__).resolve().parent
WORKER=HERE/'pretrained_worker'
sys.path.insert(0,str(WORKER))
from pretrained import REPO, REV, HASHES, digest
from run_pretrained import episodes, contract, SEEDS, STEPS

def canonical(value):
    return json.dumps(value,sort_keys=True,indent=2)+'\n'

def manifest():
    groups=episodes();contract(groups)
    rows={k:[asdict(e) for e in v] for k,v in groups.items()}
    return {'worker':'bert-tiny-pooler-lora-v1','model':REPO,'revision':REV,'weights':HASHES,
            'seeds':list(SEEDS),'steps':STEPS,'episode_sha256':digest(canonical(rows).encode()),
            'code':{f:digest((WORKER/f).read_bytes()) for f in ('pretrained.py','run_pretrained.py')}}

TEMPORARY_FAILURE = 75

# Keep the pinned trainer byte-for-byte stable so existing pending jobs resume.
# This launcher only distinguishes an OS storage error from any trainer failure.
TRAINER_LAUNCHER = """import errno, runpy, sys
sys.argv.pop(0)
sys.path.insert(0, __import__('os').path.dirname(sys.argv[0]))
try:
    runpy.run_path(sys.argv[0], run_name='__main__')
except OSError as exc:
    if exc.errno != errno.ENOSPC:
        raise
    print('trainer output: ENOSPC', file=sys.stderr)
    raise SystemExit(75)
"""

def storage_boundary(exc):
    """A retry signal, not an evaluation receipt. Never persist it to the full ledger."""
    if isinstance(exc, sqlite3.Error) and getattr(exc, 'sqlite_errorcode', None) == sqlite3.SQLITE_FULL:
        return 'ledger'
    if isinstance(exc, subprocess.CalledProcessError) and exc.returncode == TEMPORARY_FAILURE:
        return 'trainer_output'
    if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
        return 'worker_storage'
    return None

class Queue:
    """Same offline ledger, isolated pretrained job type; no release path."""
    def __init__(self,path):
        self.path=Path(path).absolute()
        self.lab=Lab(self.path);self.db=self.lab.db
        self.db.executescript("""
          PRAGMA foreign_keys=ON;
          CREATE TABLE IF NOT EXISTS pretrained_jobs(
           seq INTEGER PRIMARY KEY,id TEXT NOT NULL UNIQUE,manifest TEXT NOT NULL UNIQUE,receipt TEXT);
          CREATE TABLE IF NOT EXISTS pretrained_artifacts(
           job TEXT NOT NULL REFERENCES pretrained_jobs(id), name TEXT NOT NULL, sha TEXT NOT NULL,
           body BLOB NOT NULL,PRIMARY KEY(job,name));
        """)
    def close(self): self.lab.close()

    @contextmanager
    def tx(self):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
            self.db.commit()
        except BaseException:
            # SQLite may already have ended the transaction (e.g. SQLITE_FULL).
            # Also handle a returned COMMIT failure while it remains open.
            if self.db.in_transaction:
                self.db.rollback()
            raise

    @contextmanager
    def worker_lock(self,stop_signal=None):
        # An advisory host lock serializes trainers while reads and submissions remain possible.
        with open(str(self.path)+'.pretrained.lock','ab') as f:
            if stop_signal is None:
                fcntl.flock(f,fcntl.LOCK_EX)
            else:
                while True:
                    check_stop(stop_signal)
                    try:
                        fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        time.sleep(0.05)
                check_stop(stop_signal)
            yield

    def submit(self,job):
        if not isinstance(job,str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}',job): raise ValueError('invalid job ID')
        m=canonical(manifest())
        with self.tx():
            same=self.db.execute('SELECT manifest FROM pretrained_jobs WHERE id=?',(job,)).fetchone()
            if same:
                if same[0]!=m:raise ValueError('job ID reused with different input')
                return
            if self.db.execute('SELECT 1 FROM pretrained_jobs WHERE manifest=?',(m,)).fetchone():
                raise ValueError('same evaluation manifest already submitted')
            self.db.execute('INSERT INTO pretrained_jobs(id,manifest) VALUES(?,?)',(job,m))

    def status(self,job):
        q=self.db.execute('SELECT receipt FROM pretrained_jobs WHERE id=?',(job,)).fetchone()
        if q is None:return {'status':'missing'}
        return json.loads(q[0]) if q[0] else {'status':'pending'}

    def artifacts(self,job):
        return self.db.execute('SELECT name,sha,body FROM pretrained_artifacts WHERE job=? ORDER BY name',(job,)).fetchall()

    def work(self,base,fault=None,*,scratch=None,verify_base=None,trainer_seconds=None,stop_signal=None):
        with self.worker_lock(stop_signal):
            r=self.db.execute('SELECT id,manifest FROM pretrained_jobs WHERE receipt IS NULL ORDER BY seq LIMIT 1').fetchone()
            if r is None:return None
            job,m=r
            if canonical(manifest())!=m:raise ValueError('queued trainer/fixture differs from checked-out code')
            frozen=json.loads(m)
            if verify_base is not None:
                verify_base(Path(base))
            with tempfile.TemporaryDirectory(prefix='p32-worker-',dir=scratch) as tmp:
                dest=Path(tmp)/'output'
                command=[sys.executable,'-c',TRAINER_LAUNCHER,str(WORKER/'run_pretrained.py'),str(Path(base).absolute()),str(dest)]
                env={**os.environ,'OPENBLAS_NUM_THREADS':'1','PYTHONDONTWRITEBYTECODE':'1'}
                if trainer_seconds is None:
                    subprocess.run(command,check=True,stdout=subprocess.DEVNULL,env=env)
                else:
                    run_trainer(command,env=env,seconds=trainer_seconds,stop_signal=stop_signal)
                check_stop(stop_signal)
                report=json.loads((dest/'report.json').read_text())
                body=(dest/'manifest.json').read_bytes()
                if report['manifest_sha256']!=frozen['episode_sha256'] or digest(body)!=frozen['episode_sha256'] or (
                    report['base_sha256'],report['revision'],report['source'],report['steps_per_branch']
                    )!=(frozen['weights'],frozen['revision'],frozen['model'],frozen['steps']) or [r['seed'] for r in report['runs']]!=frozen['seeds']:
                    raise ValueError('trainer output differs from signed-off manifest')
                records={'manifest.json':body,'report.json':(dest/'report.json').read_bytes()}
                for run in report['runs']:
                    name=f"candidate-{run['seed']}.npz"
                    raw=(dest/name).read_bytes()
                    if len(raw)>100000 or digest(raw)!=run['adapter_sha256']:
                        raise ValueError('candidate artifact missing or mismatched')
                    records[name]=raw
                receipt={'status':'finished','job':job,'scope':'offline_synthetic_text_experiment',
                         'manifest_sha256':digest(m.encode()),'published':False,
                         'decisions':[{'seed':r['seed'],'decision':r['decision'],'reasons':r['gate_reasons']} for r in report['runs']],
                         'artifacts':{n:digest(raw) for n,raw in sorted(records.items())}}
                check_stop(stop_signal)
                with self.tx():
                    for n,raw in records.items():
                        self.db.execute('INSERT INTO pretrained_artifacts VALUES(?,?,?,?)',(job,n,digest(raw),raw))
                    self.db.execute('UPDATE pretrained_jobs SET receipt=? WHERE id=?',(canonical(receipt),job))
                    if fault:fault() # deliberately after both DB writes and before COMMIT
                    check_stop(stop_signal)
                return receipt

def main():
    p=argparse.ArgumentParser();p.add_argument('database');p.add_argument('action',choices=['submit','work','status'])
    p.add_argument('value');a=p.parse_args();q=None
    try:
        q=Queue(a.database)
        if a.action=='submit':q.submit(a.value);result=q.status(a.value)
        elif a.action=='work':result=q.work(a.value)
        else:result=q.status(a.value)
        print(canonical(result),end='')
    except (OSError, sqlite3.Error, subprocess.CalledProcessError) as exc:
        boundary = storage_boundary(exc)
        if boundary is None: raise
        print(json.dumps({'status':'retryable_storage_error','boundary':boundary}),file=sys.stderr)
        return TEMPORARY_FAILURE
    finally:
        if q is not None: q.close()
if __name__=='__main__': sys.exit(main())
