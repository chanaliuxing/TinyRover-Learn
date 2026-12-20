"""Motor-disabled, synthetic-feature episode pipeline and durable trial queue."""
import dataclasses as dc
import json
import math
import sqlite3

from roverloop import BASE, Sample, digest, fixture, score, train_adapter, validate

MODE = 'synthetic-feature-replay-v1'
ZERO = (0.0, 1.0, 0.0)


@dc.dataclass(frozen=True)
class Frame:
    epoch: str
    sequence: int
    capture_ns: int | None
    ingress_ns: int
    decision_ns: int


@dc.dataclass(frozen=True)
class Clock:
    epoch: str
    offset_ns: int
    error_ns: int

    def __post_init__(self):
        if self.error_ns < 0:
            raise ValueError('negative clock uncertainty')


def inspect_frames(frames, epoch, clock, ttl_ns):
    """Frame order is scoped to an explicit source epoch, never inferred from data."""
    if not epoch or ttl_ns <= 0:
        raise ValueError('invalid replay configuration')
    latest, result = None, []
    for f in frames:
        latency = f.decision_ns - f.ingress_ns
        upper = None
        if f.epoch != epoch:
            reason = 'wrong_source_epoch'
        elif latest is not None and f.sequence <= latest:
            reason = 'duplicate_or_out_of_order'
        elif latest is not None and f.sequence > latest + 1:
            reason = 'sequence_gap'
            latest = f.sequence
        elif f.sequence < 0 or f.ingress_ns < 0 or latency < 0:
            reason = 'invalid_frame_order'
        else:
            latest = f.sequence
            if f.capture_ns is None or clock is None or clock.epoch != epoch:
                reason = 'capture_age_unknown'
            elif f.capture_ns < 0:
                reason = 'invalid_capture_mark'
            else:
                mapped = f.capture_ns + clock.offset_ns
                upper = f.decision_ns - mapped + clock.error_ns
                if mapped - clock.error_ns > f.ingress_ns:
                    reason = 'capture_in_future'
                elif upper > ttl_ns:
                    reason = 'expired_or_uncertain'
                else:
                    reason = 'fresh'
        result.append({'epoch': f.epoch, 'sequence': f.sequence, 'reason': reason,
                       'ingress_to_decision_ns': latency if latency >= 0 else None,
                       'capture_age_upper_ns': upper})
    return result


def json_string(obj):
    return json.dumps(obj, sort_keys=True, allow_nan=False, separators=(',', ':'))


def materialize(rows):
    result = []
    for row in rows:
        if row.get('label_source') not in ('fixture', 'human', 'verified_rule'):
            raise ValueError('independent label required')
        sample = Sample(**row['sample'])
        if not row.get('episode_id'):
            raise ValueError('episode ID required')
        if sample.label not in (-1, 1):
            raise ValueError('invalid label')
        result.append(sample)
    ids = {r['episode_id'] for r in rows}
    return result, ids


class Queue:
    def __init__(self, db_path):
        self.db = sqlite3.connect(db_path, isolation_level=None, timeout=15)
        self.db.execute('PRAGMA synchronous=EXTRA')
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS queue (
              seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, input_sha TEXT NOT NULL,
              payload TEXT NOT NULL, receipt TEXT
            );
            CREATE TABLE IF NOT EXISTS releases (
              id TEXT PRIMARY KEY, parent TEXT, factors TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS state (singleton INTEGER PRIMARY KEY CHECK(singleton=1), active TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS rollbacks (seq INTEGER PRIMARY KEY, from_id TEXT, to_id TEXT, reason TEXT);
        """)
        self.db.execute('INSERT OR IGNORE INTO releases VALUES(?,?,?)', ('V0',None,json_string(ZERO)))
        self.db.execute("INSERT OR IGNORE INTO state VALUES(1,'V0')")

    def close(self):
        self.db.close()

    def active(self):
        return self.db.execute('SELECT active FROM state WHERE singleton=1').fetchone()[0]

    def enqueue(self, job_id, payload):
        if not isinstance(job_id, str) or not job_id:
            raise ValueError('job ID required')
        frozen = json_string(payload)
        token = digest([MODE, BASE, payload])
        with self._transaction():
            old = self.db.execute('SELECT input_sha FROM queue WHERE id=?', (job_id,)).fetchone()
            if old and old[0] != token:
                raise ValueError('job ID conflicts with original input')
            if old:
                return False
            self.db.execute('INSERT INTO queue(id,input_sha,payload) VALUES (?,?,?)', (job_id,token,frozen))
            return True

    def work(self, before_commit=lambda:None):
        with self._transaction():
            row = self.db.execute('SELECT id,input_sha,payload FROM queue WHERE receipt IS NULL ORDER BY seq LIMIT 1').fetchone()
            if not row:
                return None
            job, input_sha, raw = row
            parent = self.active()
            receipt = dict(mode=MODE,job=job,input_sha=input_sha,parent=parent,active=parent)
            data = json.loads(raw)
            try:
                frames = [Frame(**f) for f in data['frames']]
                clock = Clock(**data['clock']) if data['clock'] else None
                traces = inspect_frames(frames,data['epoch'],clock,data['ttl_ns'])
                receipt['trace'] = traces
                if len(traces) != len(data['train']) or not traces or any(x['reason']!='fresh' for x in traces):
                    raise ValueError('training frames incomplete or ineligible')
                train, train_ids = materialize(data['train'])
                held, held_ids = materialize(data['held'])
                control, control_ids = materialize(data['control'])
                if held_ids & (train_ids | control_ids):
                    raise ValueError('episode leakage across training and evaluation')
                validate(train, held)
                validate(control, held)
                if len(control)!=len(train):
                    raise ValueError('candidate and control must have equal sample budgets')
            except (ValueError, TypeError, KeyError) as err:
                receipt.update(status='invalid',reason=str(err))
            else:
                factors = tuple(json.loads(self.db.execute('SELECT factors FROM releases WHERE id=?',(parent,)).fetchone()[0]))
                candidate = train_adapter(train,factors)
                comparison = train_adapter(control,factors)
                if not all(math.isfinite(x) for x in [*candidate,*comparison]):
                    raise ArithmeticError('non-finite training result')
                before, after, baseline = score(held,factors), score(held,candidate),score(held,comparison)
                wanted = after['new-task'] > max(before['new-task'],baseline['new-task'])
                rule = score(held,(0.0,1.0,1_000_000.0)) if data.get('rule_baseline')=='marker_side' else None
                if rule is not None:
                    receipt['fixed_rule']=rule
                if after['old-task'] < before['old-task']:
                    reason = 'old_task_regression'
                elif rule is not None and after['new-task'] <= rule['new-task']:
                    reason = 'prefer_fixed_rule'
                else:
                    reason = 'synthetic_gate_pass' if wanted else 'no_new_task_gain_over_control'
                promoted = reason=='synthetic_gate_pass'
                version = digest([parent,input_sha,candidate])
                receipt.update(status='promoted' if promoted else 'rejected',reason=reason,
                               before=before, after=after, same_budget_control=baseline,candidate=version)
                if promoted:
                    self.db.execute('INSERT OR IGNORE INTO releases VALUES (?,?,?)',(version,parent,json_string(candidate)))
                    self.db.execute('UPDATE state SET active=? WHERE singleton=1',(version,))
                    receipt['active']=version
            self.db.execute('UPDATE queue SET receipt=? WHERE id=?',(json_string(receipt),job))
            before_commit()
        return receipt

    def rollback(self, expected, reason):
        if not reason.strip():
            raise ValueError('rollback needs a reason')
        with self._transaction():
            if self.active() != expected:
                raise ValueError('active release changed')
            parent = self.db.execute('SELECT parent FROM releases WHERE id=?',(expected,)).fetchone()[0]
            if parent is None:
                raise ValueError('already at V0')
            self.db.execute('UPDATE state SET active=? WHERE singleton=1',(parent,))
            self.db.execute('INSERT INTO rollbacks(from_id,to_id,reason) VALUES (?,?,?)',(expected,parent,reason))
        return parent

    def _transaction(self):
        from contextlib import contextmanager
        @contextmanager
        def txn():
            self.db.execute('BEGIN IMMEDIATE')
            try:
                yield
                self.db.execute('COMMIT')
            except BaseException:
                self.db.execute('ROLLBACK')
                raise
        return txn()


def demo_job(bad=False):
    """Synthetic labels and explicit clock mapping; makes no hardware claim."""
    train,held = fixture('train',bad=bad),fixture('held')
    # Old observations have no useful second feature. Count matches candidate.
    ctrl = tuple(dc.replace(s, x=(s.label*abs(s.x[0]),0.0)) for s in fixture('train'))
    def records(rows):
        return [{'episode_id':s.session,'sample':dc.asdict(s),'label_source':'fixture'} for s in rows]
    frames = [dc.asdict(Frame('camera-a',i,1000+i*10,1020+i*10,1025+i*10)) for i in range(len(train))]
    return {'epoch':'camera-a','frames':frames,'clock':dc.asdict(Clock('camera-a',0,2)),
            'ttl_ns':100,'train':records(train),'held':records(held),'control':records(ctrl)}

def main():
    import argparse
    from pathlib import Path

    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state', type=Path, required=True)
    sub=parser.add_subparsers(dest='command', required=True)
    add=sub.add_parser('enqueue'); add.add_argument('job'); add.add_argument('manifest',type=Path)
    sub.add_parser('drain')
    sub.add_parser('status')
    undo=sub.add_parser('rollback'); undo.add_argument('expected'); undo.add_argument('reason')
    fixture_cmd=sub.add_parser('fixture'); fixture_cmd.add_argument('--bad',action='store_true')
    args=parser.parse_args()
    if args.command=='fixture':
        print(json_string(demo_job(args.bad)))
        return
    q=Queue(args.state)
    try:
        if args.command=='enqueue':
            data=json.loads(args.manifest.read_text())
            print(json_string({'job':args.job,'queued':q.enqueue(args.job,data),'active':q.active()}))
        elif args.command=='drain':
            while (receipt:=q.work()) is not None:
                print(json_string(receipt),flush=True)
        elif args.command=='status':
            jobs=[dict(job=i,receipt=json.loads(raw) if raw is not None else None)
                  for i,raw in q.db.execute('SELECT id,receipt FROM queue ORDER BY seq')]
            print(json_string({'active':q.active(),'jobs':jobs}))
        else:
            print(json_string({'active':q.rollback(args.expected,args.reason)}))
    finally:
        q.close()

if __name__=='__main__':
    main()
