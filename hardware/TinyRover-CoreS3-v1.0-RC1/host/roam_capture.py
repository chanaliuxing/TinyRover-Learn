"""Read-only, bounded ROAM recorder fed by Watch after authentication.

Use the existing station JPEG store and Mac Learning's hardlink/DONE convention.
Do not feed the manual nine-class training queue. Only explicit, non-USB,
on-ground ROAM v2 observations can yield outcome-v1 samples. No command path.
"""
from collections import deque
from hashlib import sha256
import json
import os
from pathlib import Path
from queue import Empty, Full, Queue
import re
from threading import Thread
import time

from drive_labels import after
from roam_labels import derive, uint


def encode(data):
    return json.dumps(data, allow_nan=False, ensure_ascii=False,
                      separators=(",", ":")).encode() + b"\n"


def write_lines(path, items):
    with path.open("xb") as out:
        for row in items:
            out.write(encode(row))
        out.flush()
        os.fsync(out.fileno())


class RoamCapture:
    """One producer on Watch's event loop. All disk and label work is off-loop."""

    def __init__(self, root=None):
        self.root = Path(root) if root else None
        self.history = deque(maxlen=256)
        self.worker = None
        self.summary = {"state": "idle", "path": ""}

    @property
    def busy(self):
        return bool(self.worker and self.worker.is_alive())

    def start(self, source, hello, gesture, ms, site="", field=False, context=None):
        if self.busy:
            raise ValueError("capture_busy")
        if not (uint(gesture) and gesture and uint(ms) and 5000 <= ms <= 120000
                and uint(hello.get("session")) and isinstance(hello.get("epoch"), str)
                and re.fullmatch("[0-9a-fA-F]{16}", hello["epoch"])
                and type(field) is bool and isinstance(site, str)
                and (not site and not field or re.fullmatch(r"[\w-]{1,48}", site))):
            raise ValueError("bad_capture")
        if field and not (re.fullmatch(r"Rover-[0-9A-Fa-f]{4}", hello.get("device", ""))
                          and hello.get("roam_v") == 2 and hello.get("roam") == 1
                          and hello.get("video_channel") == 1 and hello.get("v") == 1
                          and not hello.get("trial") and not hello.get("synthetic")):
            raise ValueError("field_requires_rover")
        if context is None:
            context = {}
        if not isinstance(context, dict) or len(encode(context)) > 4096:
            raise ValueError("bad_context")
        profile = hello.get("roam_profile")
        if field and not (uint(profile) and profile and profile == context.get("profile")
                          and context.get("action") == "AUTO"
                          and all(isinstance(context.get(k), str) and context[k].strip()
                                  for k in ("battery", "surface", "origin"))):
            raise ValueError("bad_context")
        self.source = Path(source.d)
        parent = self.source.parent
        root = self.root or (parent.parent if parent.name == "captures" else parent)
        rel = Path("roam", "field" if field else "diagnostic", f"{time.time_ns()}-{gesture}")
        self.folder = root / rel
        self.meta = dict(schema="outcome_v1", host="roam_capture_v1", run_id=gesture,
                         budget_ms=ms, site=site, field=field, context=context, path=str(rel),
                         **{k: hello.get(k) for k in ("epoch", "session", "device", "ota",
                                                      "roam_v", "upright", "mirror")})
        self.scope = hello["epoch"], hello["session"]
        # A new session resets host gesture numbers. A prior run may still be
        # visible on the first fresh pad after reconnect. Ignore that old receipt.
        self.meta["pad_at"] = next((r["ms"] for _, r in reversed(self.history)
                                    if r["type"] == "pad" and uint(r.get("ms"))
                                    and (r.get("epoch"), r.get("session")) == self.scope), None)
        self.queue = Queue(maxsize=1024)
        self.closing = self.overflow = False
        self.host_end = None
        self.deadline = time.monotonic() + ms/1000 + 6
        self.summary = dict(state="recording", why="", path=str(rel), run_id=gesture,
                            powered_ms=0, motion_ms=0, longest_ms=0, usable=0, excluded=0, events=0)
        for t, r in self.history:
            if time.monotonic()-t <= 3.5 and (r.get("epoch"), r.get("session")) == self.scope:
                self.queue.put_nowait(dict(r, pre_roll=True))
        self.worker = Thread(target=self._work, name="roam-write", daemon=True)
        try:
            self.worker.start()
        except RuntimeError as exc:
            self.summary = dict(self.summary, state="error", why="writer_start")
            raise OSError("writer_start") from exc

    def ingest(self, obj):
        if obj.get("type") not in ("frame", "state", "pad"):
            return
        r = dict(obj)
        self.history.append((time.monotonic(), r))
        if self.busy and not self.closing:
            try:
                self.queue.put_nowait(r)
            except Full:
                self.overflow = True

    def end(self, why):
        # Host intent is not evidence of a stop. Allow for a full lease and post-roll.
        if self.busy and not self.host_end:
            self.host_end = str(why)[:60]
            self.deadline = min(self.deadline, time.monotonic()+6)

    def close(self):
        self.history.clear()
        self.closing = True
        self.end("disconnect")

    def wait(self, timeout=None):
        """For shutdown/tests outside the event loop."""
        if self.worker and self.worker.ident is not None:
            self.worker.join(timeout)
        return not self.busy

    def _link(self, r, seen, issues):
        seq = r.get("seq")
        if not uint(seq) or not seq or type(r.get("capture_us")) is not int:
            issues.add("bad_frame")
            return False
        ident = r["capture_us"], r.get("sha256")
        if seq in seen:
            if seen[seq] != ident:
                issues.add("frame_conflict")
            return False
        seen[seq] = ident
        src = self.source / f"{seq}.jpg"
        dst = self.folder / src.name
        if not src.is_file() or src.is_symlink() or src.stat().st_size >= 65000:
            issues.add("frame_missing")
            return False
        os.link(src, dst)
        if sha256(dst.read_bytes()).hexdigest() != r.get("sha256"):
            issues.add("frame_hash")
            return False
        return True

    def _work(self):
        try:
            self._record()
        except Exception as exc:
            # No DONE on a broken or unfinished recording. Never propagate to Watch.
            self.summary = dict(self.summary, state="error", why=type(exc).__name__)

    def _record(self):
        self.folder.mkdir(parents=True, mode=0o700)
        write_lines(self.folder / "run.json", [self.meta])
        rows, seen, issues = [], {}, set()
        tail = float("inf")
        digest = sha256()
        with (self.folder / "telemetry.jsonl").open("xb") as out:
            while True:
                if self.closing or time.monotonic() >= min(self.deadline, tail):
                    self.closing = True
                    if self.queue.empty():
                        break
                try:
                    r = self.queue.get(timeout=.05)
                except Empty:
                    continue
                if (r.get("epoch"), r.get("session")) != self.scope:
                    issues.add("identity")
                    continue
                if not uint(r.get("ms")):
                    issues.add("bad_clock")
                    continue
                r = dict(r, jpeg_ok=False)
                run = r.get("roam") or {}
                ref = self.meta["pad_at"]
                if r.get("pre_roll") or (ref is not None and uint(run.get("at"))
                                        and after(run["at"], ref) < 0):
                    r.pop("roam", None)
                if r["type"] == "frame":
                    r["jpeg_ok"] = self._link(r, seen, issues)
                line = encode(r)
                digest.update(line)
                out.write(line)
                rows.append(r)
                run = r.get("roam") or {}
                if (run.get("run") == self.meta["run_id"] and run.get("why")
                        and r.get("active") == "STOP" and r.get("mode") in ("WEB_BENCH", "LOCK")):
                    if tail == float("inf"):
                        tail = time.monotonic()+2.25
                        self.summary = dict(self.summary, state="tail", why=run["why"])
            out.flush()
            os.fsync(out.fileno())
        if self.overflow:
            issues.add("recorder_overflow")
        if self.host_end in ("capture_failed", "video_lost", "usb", "send_error", "disconnect"):
            issues.add(self.host_end)
        meta = dict(self.meta, host_end=self.host_end)
        summary, outputs = derive(meta, rows, issues)
        for name, data in outputs.items():
            write_lines(self.folder / (name+".jsonl"), data)
        summary.update(host_end=self.host_end, telemetry_sha256=digest.hexdigest(),
                       meta_sha256=sha256(encode(self.meta)).hexdigest())
        write_lines(self.folder / "summary.json", [summary])
        if summary["state"] == "saved":
            (self.folder / "DONE").touch(exist_ok=False)
        self.summary = summary


def review_contact(folder, decision, note, out):
    """Re-evaluate one manually confirmed contact; preserve the original round."""
    folder, out = Path(folder).resolve(), Path(out).resolve()
    if (not note.strip() or len(note) > 500 or not uint(decision) or not decision
            or folder == out or folder in out.parents or not (folder / "DONE").is_file()):
        raise ValueError("need a completed run, decision, evidence note and new output directory")
    raw = (folder / "run.json").read_bytes()
    receipt = json.loads((folder / "summary.json").read_bytes())
    meta = json.loads(raw)
    if (not meta["field"] or receipt["state"] != "saved" or receipt["issues"]
            or sha256(raw).hexdigest() != receipt["meta_sha256"]):
        raise ValueError("not a verified field capture")
    digest, rows = sha256(), []
    with (folder / "telemetry.jsonl").open("rb") as src:
        for line in src:
            digest.update(line)
            rows.append(json.loads(line))
    if digest.hexdigest() != receipt["telemetry_sha256"]:
        raise ValueError("telemetry changed")
    for r in rows:
        if r.get("jpeg_ok"):
            seq = r["seq"]
            if not uint(seq):
                raise ValueError("bad frame index")
            file = folder / f"{seq}.jpg"
            if file.is_symlink() or sha256(file.read_bytes()).hexdigest() != r["sha256"]:
                raise ValueError("changed image")
    summary, outputs = derive(meta, rows, confirmed=[decision])
    if not any(d["id"] == decision and d["reason"] == "confirmed_contact"
               for d in outputs["forward"]):
        raise ValueError("contact cannot be attributed to this decision")
    proof = dict(source=meta["path"], epoch=meta["epoch"], session=meta["session"],
                 run_id=meta["run_id"], decision_id=decision, note=note,
                 reviewed_ns=time.time_ns(), telemetry_sha256=receipt["telemetry_sha256"],
                 meta_sha256=receipt["meta_sha256"])
    out.mkdir(parents=True, mode=0o700)
    write_lines(out / "contact.json", [proof])
    write_lines(out / "forward.jsonl", outputs["forward"])
    write_lines(out / "summary.json", [summary])
    (out / "DONE").touch(exist_ok=False)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Confirm one incident after human video review")
    parser.add_argument("operation", choices=["review-contact"])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--decision", type=int, required=True)
    parser.add_argument("--note", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        review_contact(args.folder, args.decision, args.note, args.out)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
