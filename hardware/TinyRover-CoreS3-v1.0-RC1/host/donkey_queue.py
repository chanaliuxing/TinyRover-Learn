"""Discover finished CoreS3 captures and build offline candidates in a durable ledger."""

import argparse
import contextlib
import json
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from donkey_replay import REPO, dataset, freeze, has_demonstrations, inspection, validate_routes
from donkey_shadow import review_evidence, verify_bundle
from policy import canon, digest

sys.path.insert(0, str(REPO))
from candidate_store import immediate_transaction, locked_worker
from trainer_lifecycle import StopRequested, TrainerDeadline, check_stop, run_trainer


class VisualQueue:
    def __init__(self, path):
        self.path = path.resolve()
        self.db = sqlite3.connect(self.path, isolation_level=None)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=DELETE")
        self.db.execute("PRAGMA synchronous=EXTRA")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS visual_jobs(
                seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE,
                manifest BLOB NOT NULL, receipt BLOB);
            CREATE TABLE IF NOT EXISTS visual_artifacts(
                job TEXT NOT NULL REFERENCES visual_jobs(id), name TEXT NOT NULL,
                sha256 TEXT NOT NULL, body BLOB NOT NULL, PRIMARY KEY(job,name));
            CREATE TABLE IF NOT EXISTS visual_exposure(
                kind TEXT NOT NULL, value TEXT NOT NULL, split TEXT NOT NULL,
                PRIMARY KEY(kind,value));
            CREATE TABLE IF NOT EXISTS visual_auto_inputs(
                fingerprint TEXT PRIMARY KEY, job TEXT NOT NULL REFERENCES visual_jobs(id));
            CREATE TABLE IF NOT EXISTS visual_shadow_reviews(
                seq INTEGER PRIMARY KEY, job TEXT REFERENCES visual_jobs(id),
                rollback_to INTEGER REFERENCES visual_shadow_reviews(seq),
                operation TEXT NOT NULL, evidence BLOB, recorded_ns INTEGER NOT NULL);
        """)

    def close(self):
        self.db.close()

    def status(self, job):
        row = self.db.execute("SELECT receipt FROM visual_jobs WHERE id=?", (job,)).fetchone()
        return {"status": "missing"} if row is None else (
            json.loads(row[0]) if row[0] is not None else {"status": "pending", "job": job}
        )

    def previous_candidate(self, job):
        receipt = self.status(job)
        row = self.db.execute(
            "SELECT sha256,body FROM visual_artifacts WHERE job=? AND name='donkey.keras'", (job,)
        ).fetchone()
        if row is None or receipt.get("artifacts", {}).get("donkey.keras") != row[0] or digest(row[1]) != row[0]:
            raise ValueError("previous job has no verified candidate")
        return {"job": job, "sha256": row[0]}, row[1]

    def submit(self, data, routes, previous_job=None, *, follow_latest=False):
        if follow_latest and previous_job is not None:
            raise ValueError("choose a pinned reference or follow the latest passing candidate")
        routes = validate_routes(routes)
        train, holdout = dataset(data)
        summary = inspection(train, holdout)
        planned = set(routes["old"] + routes["new"])
        seen = {row["group"] for row in holdout}
        missing, unexpected = sorted(planned - seen), sorted(seen - planned)
        if unexpected:
            return dict(status="route_plan_mismatch", missing_routes=missing,
                        unexpected_routes=unexpected, **summary)
        if not has_demonstrations(summary, train):
            return dict(status="need_demonstrations", missing_routes=missing, **summary)
        if missing:
            return dict(status="need_holdout_routes", missing_routes=missing, **summary)
        manifest = freeze(train, holdout, routes)
        fingerprint = digest(canon(manifest))
        with immediate_transaction(self.db):
            if follow_latest:
                scheduled = self.db.execute(
                    "SELECT job FROM visual_auto_inputs WHERE fingerprint=?", (fingerprint,)
                ).fetchone()
                if scheduled:
                    return self.status(scheduled[0])
                # Reuse a baseline run made by an older watcher for the same inputs.
                legacy = self.status(fingerprint)
                if legacy["status"] != "missing":
                    self.db.execute("INSERT INTO visual_auto_inputs VALUES(?,?)",
                                    (fingerprint, fingerprint))
                    return legacy
                latest = self.db.execute("""
                    SELECT id FROM visual_jobs
                    WHERE json_extract(CAST(receipt AS TEXT), '$.decision') = 'improved'
                      AND json_extract(CAST(manifest AS TEXT), '$.capture_scope') = ?
                    ORDER BY seq DESC LIMIT 1
                """, (manifest["capture_scope"],)).fetchone()
                if latest:
                    previous_job = latest[0]
            if previous_job:
                previous = self.db.execute(
                    "SELECT json_extract(CAST(manifest AS TEXT), '$.capture_scope') "
                    "FROM visual_jobs WHERE id=?", (previous_job,)
                ).fetchone()
                if previous is not None and previous[0] != manifest["capture_scope"]:
                    raise ValueError("previous candidate has a different or unknown capture scope")
                manifest["reference"] = self.previous_candidate(previous_job)[0]
            body = canon(manifest)
            job = digest(body)
            if self.db.execute("SELECT 1 FROM visual_jobs WHERE id=?", (job,)).fetchone() is None:
                for row in manifest["records"]:
                    for key in ("group", "sha", "episode"):
                        params = (key, row[key], row["split"])
                        self.db.execute("INSERT OR IGNORE INTO visual_exposure VALUES(?,?,?)", params)
                        prior = self.db.execute(
                            "SELECT split FROM visual_exposure WHERE kind=? AND value=?", params[:2]
                        ).fetchone()[0]
                        if prior != row["split"]:
                            raise ValueError(f"cross-trial holdout overlap: {key}")
                self.db.execute("INSERT INTO visual_jobs(id,manifest) VALUES(?,?)", (job, body))
            if follow_latest:
                self.db.execute("INSERT INTO visual_auto_inputs VALUES(?,?)", (fingerprint, job))
        return self.status(job)

    def work(self, data, *, scratch=None, seconds=1200, stop_signal=None, before_commit=None):
        with locked_worker(self.path, stop_signal):
            pending = self.db.execute(
                "SELECT id,manifest FROM visual_jobs WHERE receipt IS NULL ORDER BY seq LIMIT 1"
            ).fetchone()
            if pending is None:
                return None
            job, body = pending
            with tempfile.TemporaryDirectory(prefix="donkey-candidate-", dir=scratch) as tmp:
                frozen = Path(tmp) / "frozen.json"
                frozen.write_bytes(body)
                out = Path(tmp) / "out"
                command = [sys.executable, str(Path(__file__).with_name("donkey_replay.py")),
                           "compare", "--data", str(data.resolve()), "--frozen", str(frozen),
                           "--out", str(out)]
                reference = json.loads(body)["reference"]
                if reference is not None:
                    actual, weights = self.previous_candidate(reference["job"])
                    if actual != reference:
                        raise ValueError("previous candidate differs from the queued manifest")
                    previous = Path(tmp) / "prior.keras"
                    previous.write_bytes(weights)
                    command += ["--prior-model", str(previous)]
                try:
                    run_trainer(command, env=os.environ.copy(), seconds=seconds, stop_signal=stop_signal)
                except subprocess.CalledProcessError as exc:
                    if exc.returncode != 3:
                        raise
                    records = {}
                    decision = "inputs_changed"
                else:
                    records = {name: (out / name).read_bytes()
                               for name in ("manifest.json", "report.json", "donkey.keras")}
                    report = json.loads(records["report.json"])
                    if records["manifest.json"] != body or report["manifest_sha256"] != job:
                        raise ValueError("worker output differs from the queued manifest")
                    decision = report["status"]
                hashes = {name: digest(raw) for name, raw in records.items()}
                receipt = dict(status="finished", job=job, published=False,
                               decision=decision, artifacts=hashes)
                check_stop(stop_signal)
                with immediate_transaction(self.db):
                    self.db.executemany("INSERT INTO visual_artifacts VALUES(?,?,?,?)", [
                        (job, name, hashes[name], raw) for name, raw in records.items()
                    ])
                    self.db.execute("UPDATE visual_jobs SET receipt=? WHERE id=?", (canon(receipt), job))
                    if before_commit:
                        before_commit()
                    check_stop(stop_signal)
                return receipt

    def export(self, job, output):
        receipt = self.status(job)
        if receipt["status"] != "finished" or not receipt["artifacts"]:
            raise ValueError("job has no finished candidate")
        records = self.db.execute(
            "SELECT name,sha256,body FROM visual_artifacts WHERE job=?", (job,)
        ).fetchall()
        if {name: checksum for name, checksum, _ in records} != receipt["artifacts"] or any(
            digest(raw) != checksum for _, checksum, raw in records
        ):
            raise ValueError("artifact checksum mismatch")
        output.mkdir(parents=True, exist_ok=False)
        for name, _, raw in records:
            (output / name).write_bytes(raw)
        (output / "receipt.json").write_bytes(canon(receipt))

    def shadow_jobs(self):
        return [job for job, in self.db.execute("""
            SELECT id FROM visual_jobs
            WHERE json_extract(CAST(receipt AS TEXT), '$.decision') = 'improved'
            ORDER BY seq
        """)]

    def stage_shadow(self, job, root):
        if len(job) != 64 or any(c not in "0123456789abcdef" for c in job):
            raise ValueError("invalid shadow job ID")
        root.mkdir(parents=True, exist_ok=True)
        target = root / job
        if target.exists():
            if verify_bundle(target)["job"] != job:
                raise ValueError("staged bundle belongs to a different job")
            return None
        with tempfile.TemporaryDirectory(prefix=".stage-", dir=root) as temp:
            bundle = Path(temp) / "bundle"
            self.export(job, bundle)
            if verify_bundle(bundle)["job"] != job:
                raise ValueError("candidate bundle belongs to a different job")
            try:
                bundle.rename(target)
            except OSError:
                if not target.is_dir() or verify_bundle(target)["job"] != job:
                    raise
                return None
        return {"status": "shadow_ready", "job": job, "bundle": str(target)}

    def review_state(self):
        row = self.db.execute("""
            SELECT seq,job,rollback_to,operation,evidence,recorded_ns
            FROM visual_shadow_reviews ORDER BY seq DESC LIMIT 1
        """).fetchone()
        if row is None:
            return {"job": None}
        seq, job, target, operation, evidence, at = row
        return dict(seq=seq, job=job, rollback_to=target, operation=operation,
                    evidence=json.loads(evidence) if evidence else None, recorded_ns=at)

    def approve_shadow(self, bundle, log):
        provenance = verify_bundle(bundle)
        job = provenance["job"]
        evidence = review_evidence(log, provenance)
        with immediate_transaction(self.db):
            receipt = self.status(job)
            if receipt.get("decision") != "improved" or receipt != json.loads(
                (bundle / "receipt.json").read_bytes()
            ):
                raise ValueError("shadow bundle is not from a passing local job")
            current = self.review_state()
            if current["job"] != job:
                self.db.execute("""
                    INSERT INTO visual_shadow_reviews(job,rollback_to,operation,evidence,recorded_ns)
                    VALUES(?,?,'approve',?,?)
                """, (job, current.get("seq") if current["job"] else None,
                      canon(evidence), time.time_ns()))
            return self.review_state()

    def rollback_shadow(self):
        with immediate_transaction(self.db):
            current = self.review_state()
            if current["job"] is None:
                return current
            target = self.db.execute("""
                SELECT job,rollback_to,evidence FROM visual_shadow_reviews WHERE seq=?
            """, (current["rollback_to"],)).fetchone()
            job, prior, evidence = target if target else (None, None, None)
            self.db.execute("""
                INSERT INTO visual_shadow_reviews(job,rollback_to,operation,evidence,recorded_ns)
                VALUES(?,?,'rollback',?,?)
            """, (job, prior, evidence, time.time_ns()))
            return self.review_state()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("submit", "work", "watch"):
        p = sub.add_parser(name)
        p.add_argument("--data", type=Path, required=True)
        if name != "work":
            p.add_argument("--routes", type=Path, required=True)
            p.add_argument("--previous-job")
        if name != "submit":
            p.add_argument("--scratch", type=Path)
            p.add_argument("--seconds", type=float, default=1200)
        if name == "watch":
            p.add_argument("--shadow-ready", type=Path)
    status = sub.add_parser("status")
    status.add_argument("job")
    export = sub.add_parser("export")
    export.add_argument("job")
    export.add_argument("--out", type=Path, required=True)
    approve = sub.add_parser("approve-shadow")
    approve.add_argument("bundle", type=Path)
    approve.add_argument("--log", type=Path, required=True)
    sub.add_parser("shadow-review-status")
    sub.add_parser("rollback-shadow")
    args = parser.parse_args()
    if hasattr(args, "seconds") and not 0.05 <= args.seconds <= 86400:
        parser.error("--seconds must be between 0.05 and 86400")

    stopping = None

    def stop(signum, _):
        nonlocal stopping
        stopping = signum

    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, stop)

    with contextlib.closing(VisualQueue(args.db)) as queue:
        try:
            if args.command == "status":
                print(json.dumps(queue.status(args.job)))
            elif args.command == "export":
                queue.export(args.job, args.out)
            elif args.command == "submit":
                print(json.dumps(queue.submit(args.data, json.loads(args.routes.read_text()), args.previous_job)))
            elif args.command == "approve-shadow":
                print(json.dumps(queue.approve_shadow(args.bundle, args.log)))
            elif args.command == "shadow-review-status":
                print(json.dumps(queue.review_state()))
            elif args.command == "rollback-shadow":
                print(json.dumps(queue.rollback_shadow()))
            else:
                previous = None
                previous_inputs = None
                valid_inputs = True
                if args.command == "watch" and args.shadow_ready:
                    for job in queue.shadow_jobs():
                        result = queue.stage_shadow(job, args.shadow_ready)
                        if result:
                            print(json.dumps(result), flush=True)
                while True:
                    if args.command == "watch":
                        observed = (args.routes, *sorted(args.data.glob("*/DONE")),
                                    *sorted(args.data.glob("*/context.json")),
                                    *sorted(args.data.glob("*/labels.json")))
                        inputs = [(str(path), path.stat().st_mtime_ns) for path in observed]
                        if inputs != previous_inputs:
                            try:
                                state = queue.submit(args.data, json.loads(args.routes.read_text()),
                                                     args.previous_job, follow_latest=args.previous_job is None)
                            except ValueError as exc:
                                valid_inputs = False
                                state = {"status": "invalid_input", "reason": str(exc)}
                            else:
                                valid_inputs = True
                            if state != previous:
                                print(json.dumps(state), flush=True)
                                previous = state
                            previous_inputs = inputs
                    receipt = (queue.work(args.data, scratch=args.scratch, seconds=args.seconds,
                                          stop_signal=lambda: stopping) if valid_inputs else None)
                    if args.command == "work" or receipt is not None:
                        print(json.dumps(receipt), flush=True)
                    if args.command == "work":
                        break
                    if args.shadow_ready and receipt and receipt["decision"] == "improved":
                        result = queue.stage_shadow(receipt["job"], args.shadow_ready)
                        if result:
                            print(json.dumps(result), flush=True)
                    for _ in range(10):
                        check_stop(lambda: stopping)
                        time.sleep(1)
        except StopRequested as exc:
            return 128 + exc.signum
        except TrainerDeadline:
            print("trainer deadline; job remains pending", file=sys.stderr)
            return 75
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
