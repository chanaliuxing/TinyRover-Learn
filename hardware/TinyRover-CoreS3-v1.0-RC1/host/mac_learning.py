"""Mac recordings and isolated learner. This module has no command sender."""

import asyncio
from collections import Counter
import contextlib
import json
import os
from pathlib import Path
import re

from aiohttp import web
from drive_labels import label
from policy import ACTIONS, canon
from review import read_events, serve_review
from station import Run, clock
from train import save

HERE = Path(__file__).resolve().parent
HEADERS = {"Cache-Control": "no-store", "X-Frame-Options": "DENY"}


def read(path, default):
    return json.loads(path.read_bytes()) if path.is_file() else default


def finish(run):
    run.close(False)
    folder = run.d
    events = read_events(folder)
    labels, dropped = label(events)
    if run.split == "bench":
        labels = {}
    save(folder / "labels.json", labels)
    save(folder / "drive.json", dict(labels=len(labels), dropped=dropped))
    (folder / "DONE").touch()
    return dict(name=folder.name, labels=len(labels), dropped=dropped)


class Learning:
    def __init__(self, root, python, demo=None):
        self.root = root
        self.data = root / "episodes"
        self.data.mkdir(parents=True, exist_ok=True)
        self.python, self.demo = str(python), demo
        self.run = self.source = self.latest = self.prediction = None
        self.message = ""
        self.counts = Counter()
        self.saving = False
        self.dirty = asyncio.Event()
        self.dirty.set()
        self.trainer = "checking"
        self.model = "waiting"
        self.job = None
        self.synthetic = False
        self.completed = None
        self.frames = asyncio.Event()
        self.last_result = None

    def abort(self):
        if self.run:
            run, self.run = self.run, None
            self.message = "录制中断，未送训练"
            run.close(False)
        self.latest = self.prediction = None

    def start(self, source, role, group):
        if self.run or self.saving:
            raise web.HTTPConflict(text="已有录制任务")
        if role not in ("bench", "train", "old", "new") or not re.fullmatch(
            r"[\w-]{1,48}", group
        ):
            raise web.HTTPBadRequest(
                text="请输入路线名，仅用汉字、字母、数字、下划线或短横线"
            )
        if role != "bench":
            for done in self.data.glob("*/DONE"):
                m = read(done.parent / "run.json", {})
                if m.get("group") == group and m.get("route_role") not in (
                    role,
                    "bench",
                ):
                    raise web.HTTPConflict(text="该路线已分配给其他集合")
        device = read(source.d / "run.json", {})["device"]
        if device["device"].startswith("Rover-"):
            device = dict(device, camera_mount="inverted")
        split = "eval" if role in ("old", "new") else role
        run = Run(self.data, device, split, group)
        path = run.d / "run.json"
        save(
            path,
            dict(
                read(path, {}),
                route_role=role,
                label_class="human_drive" if role != "bench" else "bench",
            ),
        )
        self.run, self.source, self.role = run, source, role
        self.counts.clear()
        self.message = ""
        self.completed = None

    def ingest(self, source, event, jpeg):
        if self.run and self.source is not source:
            self.abort()
        if event["type"] == "frame":
            if event.get("jpeg_mode") != "RGB":
                self.abort()
                return
            self.latest = (event, jpeg)
            self.frames.set()
        if not self.run:
            return
        try:
            if event["type"] == "frame":
                name = f"{event['seq']}.jpg"
                os.link(source.d / name, self.run.d / name)
                self.counts[event["active"]] += 1
            self.run.log(event)
        except OSError:
            self.abort()

    async def stop(self):
        if not self.run or not self.counts:
            raise web.HTTPConflict(text="等待录制彩色帧")
        self.saving = True
        run, self.run = self.run, None
        try:
            self.completed = await asyncio.to_thread(finish, run)
            self.message = "已保存，可复盘"
            if run.split != "bench":
                self.dirty.set()
        finally:
            self.saving = False

    def status(self):
        now = clock()
        result = self.prediction
        if result and (
            now - result["at"] > 500_000_000 or (self.run and self.run.split == "eval")
        ):
            result = None
        training = read(self.root / "status.json", {})
        if self.trainer:
            training["status"] = self.trainer
        return dict(
            recording=bool(self.run),
            saving=self.saving,
            group=self.run.group if self.run else None,
            seconds=(now - self.run.start) // 10**9 if self.run else 0,
            counts={a: self.counts[a] for a in ACTIONS},
            completed=self.completed,
            message=self.message,
            training=training,
            prediction=result,
            model=self.model,
            synthetic=self.synthetic,
            job=self.job,
            last_result=self.last_result,
            blind=bool(self.run and self.run.split == "eval"),
        )

    async def serve(self, req, watch):
        if req.method == "POST" and (
            req.headers.get("Origin") != "http://" + req.host
            or req.headers.get("X-Station") != watch.ui
        ):
            raise web.HTTPForbidden()
        if req.path == "/reviews" or req.path.startswith("/review/"):
            response = await serve_review(req, self.data, watch.ui)
            if req.method == "POST":
                self.dirty.set()
            return response
        if req.path != "/learning":
            raise web.HTTPNotFound()
        if req.headers.get("X-Station") != watch.ui:
            raise web.HTTPForbidden()
        if req.method == "POST":
            if (
                not watch.run
                or watch.bench_hold
                or watch.last.get("active") != "STOP"
                or clock() - watch.last_rx >= 300_000_000
            ):
                raise web.HTTPConflict(text="请松开方向键并等待小车回报 STOP")
            op = req.query.get("op")
            if (
                op == "start"
                and self.latest
                and clock() - self.latest[0]["ingress_ns"] < 400_000_000
            ):
                self.start(
                    watch.run, req.query.get("role"), req.query.get("group", "").strip()
                )
            elif op == "finish":
                await self.stop()
            else:
                raise web.HTTPConflict(text="等待新画面")
        return web.json_response(self.status(), headers=HEADERS)

    async def worker(self, kind, path):
        env = dict(
            os.environ,
            TF_CPP_MIN_LOG_LEVEL="2",
            TF_NUM_INTEROP_THREADS="2",
            TF_NUM_INTRAOP_THREADS="2",
            OMP_NUM_THREADS="2",
        )
        pipe = asyncio.subprocess.PIPE
        with (self.root / "worker.log").open("ab") as log:
            return await asyncio.create_subprocess_exec(
                self.python,
                "-B",
                str(HERE / "mac_worker.py"),
                kind,
                str(path),
                stdin=pipe if kind == "shadow" else asyncio.subprocess.DEVNULL,
                stdout=pipe if kind == "shadow" else log,
                stderr=log,
                env=env,
            )

    async def monitor(self):
        while True:
            await self.dirty.wait()
            self.dirty.clear()
            self.trainer = "checking"
            try:
                proc = await self.worker("cycle", self.root)
                self.trainer = None
                if await proc.wait():
                    raise RuntimeError()
            except (OSError, RuntimeError):
                self.trainer = "error"
                await asyncio.sleep(15)
                self.dirty.set()

    def bundle(self):
        job = read(self.root / "candidate.json", {}).get("job")
        if job and re.fullmatch("[a-f0-9]{64}", job):
            return self.root / "ready" / job, False
        return self.demo, bool(self.demo)

    async def shadow(self):
        while True:
            proc = None
            try:
                path, self.synthetic = self.bundle()
                if not path:
                    await asyncio.sleep(1)
                    continue
                self.model = "loading"
                proc = await self.worker("shadow", path)
                ready = json.loads(await asyncio.wait_for(proc.stdout.readline(), 90))
                self.job = ready["ready"]
                if self.job != path.name:
                    raise ValueError("bundle mismatch")
                self.model = "online"
                while self.bundle()[0] == path:
                    await self.frames.wait()
                    self.frames.clear()
                    if not self.latest:
                        continue
                    m, pic = self.latest
                    source_run = self.run
                    if m.get("fresh") != "fresh":
                        continue
                    meta = {
                        k: m[k]
                        for k in (
                            "type",
                            "session",
                            "epoch",
                            "seq",
                            "fresh",
                            "age_upper_ns",
                            "ingress_ns",
                            "sha256",
                        )
                    }
                    proc.stdin.write(canon(dict(meta, size=len(pic))) + b"\n" + pic)
                    await proc.stdin.drain()
                    event = json.loads(
                        await asyncio.wait_for(proc.stdout.readline(), 10)
                    )
                    self.last_result = event.get("status") if event else "empty"
                    if (
                        not event
                        or event.get("status") != "prediction"
                        or not self.latest
                    ):
                        continue
                    if (event["epoch"], event["session"], event["seq"]) != (
                        m["epoch"],
                        m["session"],
                        m["seq"],
                    ):
                        continue
                    if (
                        self.latest[0]["session"] != m["session"]
                        or clock() - m["ingress_ns"] + m["age_upper_ns"] >= 280_000_000
                    ):
                        continue
                    self.prediction = dict(event, at=clock(), actual=m["active"])
                    if self.run and self.run is source_run and self.run.split != "eval":
                        self.run.log(
                            dict(
                                self.prediction,
                                type="prediction",
                                model=self.job,
                                synthetic=self.synthetic,
                            )
                        )
            except Exception as exc:
                self.model = "error"
                print("shadow:", type(exc).__name__, flush=True)
                await asyncio.sleep(5)
            finally:
                self.prediction = None
                if proc and proc.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        proc.terminate()
                    await proc.wait()
