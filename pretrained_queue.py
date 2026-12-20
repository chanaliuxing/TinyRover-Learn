"""Durable offline research job: the adapter and receipt finalize together."""
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile

from training_cycle import Lab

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
        try:yield
        except BaseException:
            self.db.rollback();raise
        else:self.db.commit()

    @contextmanager
    def worker_lock(self):
        # An advisory host lock serializes trainers while reads and submissions remain possible.
        with open(str(self.path)+'.pretrained.lock','ab') as f:
            fcntl.flock(f,fcntl.LOCK_EX)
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

    def work(self,base,fault=None):
        with self.worker_lock():
            r=self.db.execute('SELECT id,manifest FROM pretrained_jobs WHERE receipt IS NULL ORDER BY seq LIMIT 1').fetchone()
            if r is None:return None
            job,m=r
            if canonical(manifest())!=m:raise ValueError('queued trainer/fixture differs from checked-out code')
            frozen=json.loads(m)
            with tempfile.TemporaryDirectory(prefix='p32-worker-') as tmp:
                dest=Path(tmp)/'output'
                subprocess.run([sys.executable,str(WORKER/'run_pretrained.py'),str(Path(base).absolute()),str(dest)],
                               check=True,stdout=subprocess.DEVNULL,
                               env={**os.environ,'OPENBLAS_NUM_THREADS':'1','PYTHONDONTWRITEBYTECODE':'1'})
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
                with self.tx():
                    for n,raw in records.items():
                        self.db.execute('INSERT INTO pretrained_artifacts VALUES(?,?,?,?)',(job,n,digest(raw),raw))
                    self.db.execute('UPDATE pretrained_jobs SET receipt=? WHERE id=?',(canonical(receipt),job))
                    if fault:fault() # deliberately after both DB writes and before COMMIT
                return receipt

def main():
    p=argparse.ArgumentParser();p.add_argument('database');p.add_argument('action',choices=['submit','work','status'])
    p.add_argument('value');a=p.parse_args();q=Queue(a.database)
    try:
        if a.action=='submit':q.submit(a.value);result=q.status(a.value)
        elif a.action=='work':result=q.work(a.value)
        else:result=q.status(a.value)
        print(canonical(result),end='')
    finally:q.close()
if __name__=='__main__': main()
