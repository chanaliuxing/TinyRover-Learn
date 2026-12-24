#!/usr/bin/env python3
"""The "Teach the rover" loop against the pinned TinyRover code, with a hand-pushed fake CoreS3 on 127.0.0.1.

    <venv>/bin/python tools/tinyrover_record_loop.py --work NEW_DIR --source SNAPSHOT [--quick]

SNAPSHOT is the pinned commit with deck-native.patch applied (the store's src/<commit>-<patch>). Real: station.py,
donkey_queue.py watch, donkey_shadow.py, approve and roll back, and the page's own Learner and Keeper with their real
timing. Faked: the car, systemd (a table of processes) and the acceptance record. The car sends WEB_BENCH frames with
STOP output, as the direct-bench firmware does while it is pushed by hand; it never moves anything, and a MOVE, HOLD
or REL that reaches it fails the run. --quick records one route and stops before training.

Each step prints `RECORD step=<name> ok=<0|1> <facts>`. It binds only 127.0.0.1:8765 and :8787 and writes only --work.
On Windows it is a developer check (stand-ins for flock, the descriptor folders and the Unix socket); the VM plan in
docs/tinyrover-deck-standalone.md section 21 is the proof.
"""
import argparse
import asyncio
from collections import Counter
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import types

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "deckai-linux"))
WINDOWS = os.name == "nt"
if WINDOWS:
    stub = types.ModuleType("fcntl")
    stub.LOCK_EX, stub.LOCK_NB, stub.LOCK_UN, stub.LOCK_SH, stub.flock = 2, 4, 8, 1, lambda *_a: None
    sys.modules.setdefault("fcntl", stub)

import tinyrover_keep as K          # noqa: E402
import tinyrover_learn as L         # noqa: E402
import tinyrover_pipeline as P      # noqa: E402
import tinyrover_service as T       # noqa: E402
import tinyrover_station as S       # noqa: E402

DEVICE = "Rover-FAKE-PUSHED"
PRIORITY = {"creationflags": getattr(subprocess, "ABOVE_NORMAL_PRIORITY_CLASS", 0)}     # a busy developer PC
WAVES = [(0, 1), (1, 0), (1, 1), (0, 2), (2, 0), (2, 1), (1, 2), (2, 2), (1, -1)]  # upstream's software loop
ENV = {"env_id": "e" * 64, "env": "e" * 64, "snapshot": "fec654b0c8af-" + "0" * 12}


class Car:
    """A CoreS3 that is pushed by hand: pictures of the pushed direction, telemetry of a standing motor."""

    def __init__(self, key):
        import numpy as np
        self.np, self.key, self.epoch = np, key, "%016X" % (time.time_ns() & (1 << 64) - 1)
        self.bank = {}
        self.look, self.world, self.telemetry, self.cut, self.quit = None, 1, {}, False, False
        self.session, self.seq, self.counts, self.arm, self.offline = 0, 0, Counter(), 0, 0.0
        self.x, self.y = np.meshgrid(np.arange(320), np.arange(240))
        threading.Thread(target=lambda: asyncio.run(self.main()), daemon=True).start()

    def picture(self):
        """The waves of the pushed direction, at nine phases, with a little new noise so that no two are the same."""
        from PIL import Image
        key = (self.look, self.world, self.seq % 9)
        if key not in self.bank:
            noise = self.np.random.default_rng(hash(key) % 2**32).normal(0, 3, self.x.shape)
            waves = 0
            if self.look is not None:
                kx, ky = WAVES[L.ACTIONS.index(self.look)]
                waves = self.np.sign(self.np.cos((kx * self.x + ky * self.y) * self.np.pi / 12 + .1 * self.world + key[2] * .1))
            self.bank[key] = self.np.clip(120 + 90 * waves + noise, 8, 247).astype("uint8")
        pixels = self.bank[key].copy()
        pixels[:8] += self.np.random.randint(0, 8, (8, 320), dtype="uint8")
        out = io.BytesIO()
        Image.fromarray(pixels).save(out, "JPEG", quality=65)
        return out.getvalue()

    def sign(self, body):
        return hmac.digest(self.key, body, "sha256") + body

    async def main(self):
        import aiohttp
        async with aiohttp.ClientSession() as http:
            while not self.quit:
                self.session += 1
                try:
                    await self.connection(http)
                except (aiohttp.ClientError, OSError, asyncio.TimeoutError):
                    pass
                await asyncio.sleep(1 + self.offline)

    async def connection(self, http):
        import aiohttp
        async with http.ws_connect("ws://127.0.0.1:8765/rover", max_msg_size=0) as ws:
            say = lambda obj, pic=b"": ws.send_bytes(self.sign(T.canon(obj) + b"\n" + pic))
            await say(dict(type="hello", v=1, epoch=self.epoch, session=self.session, device=DEVICE, camera=1, reset_reason=1))
            state = {"beats": 0, "why": "ready"}

            async def listen():
                async for msg in ws:
                    if msg.type != aiohttp.WSMsgType.BINARY:
                        continue
                    _s, serial, op, seq, *_rest = msg.data[32:].decode().split()
                    self.counts[op] += 1
                    us = time.monotonic_ns() // 1000
                    if op == "HB":
                        state["beats"] += 1
                    elif op == "STOP":
                        self.arm += 1
                    await say(dict(type="ack", session=self.session, serial=int(serial), seq=int(seq), id=0, rx_us=us,
                                   result={"HB": "hb", "STOP": "stop"}.get(op, "locked")))

            async def send():
                while state["beats"] < 3:
                    await asyncio.sleep(0.05)
                self.seq = 0
                while not self.cut and not self.quit:
                    begun = time.monotonic()
                    self.seq += 1
                    us = time.monotonic_ns() // 1000
                    ms, pic = us // 1000 & 0xFFFFFFFF, self.picture()
                    have = dict(dict(front=800, rear=900, sonar=-1), **self.telemetry)
                    await say(dict(type="frame", session=self.session, epoch=self.epoch, seq=self.seq, capture_us=us, send_us=us,
                                   ms=ms, arm=self.arm, mode="WEB_BENCH", id=0, active="STOP", last="STOP", action_seq=0, start=0,
                                   end=0, duration=0, why=state["why"], hit=0, tilt=0, imu_ok=1, imu_drop=0,
                                   imu=[[ms, 0, 0, 1, 0, 0, 0]], **{k: [have[k], ms - 30] for k in ("front", "rear", "sonar")}), pic)
                    await asyncio.sleep(max(0.0, 0.112 - (time.monotonic() - begun)))
                self.cut = False

            tasks = [asyncio.create_task(listen()), asyncio.create_task(send())]
            _done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()


class Loop:
    def __init__(self, work, source):
        self.root, self.source, self.units, self.ok = work / "store", source, {}, True
        self.root.mkdir(parents=True)
        T.layout(self.root)
        self.host = source / T.PACKAGE / "host"
        (self.root / "state/shadow-ready").mkdir(exist_ok=True)
        T.private_write(self.root / "state/env.json", ENV)
        T.private_write(self.root / "state/routes.json", S.ROUTES)
        S.runtime = lambda _root, _env: (Path(sys.executable), self.host)
        S.station_gate = lambda _root, _key: None
        S.runtime_gate = lambda _home, _root: None
        S._READY["launch"] = (Path(__file__), "0" * 64)
        self.env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", **T.TF_ENV)
        if WINDOWS:     # the pinned queue locks its database file with flock
            (work / "stand-in").mkdir()
            (work / "stand-in/fcntl.py").write_text("LOCK_EX, LOCK_NB, LOCK_UN, LOCK_SH = 2, 4, 8, 1\ndef flock(*a): pass\n")
            self.env["PYTHONPATH"] = str(work / "stand-in")
            L.tool_env = lambda *_a: self.env
            relay, self.address = L.relay, None

            def loopback(root, get):
                server = relay(root, get, address=("127.0.0.1", 0))
                self.address = server.server_address
                return server
            L.relay = loopback
        self.key = "0123456789abcdef" * 2
        (work / "rover-key").write_text(self.key)
        self.work = work

    def say(self, step, ok, **facts):
        self.ok = self.ok and bool(ok)
        print(f"RECORD step={step} ok={int(bool(ok))} " + " ".join(f"{k}={json.dumps(v, separators=(',', ':'))}" for k, v in facts.items()),
              flush=True)
        return ok

    def start(self, unit, argv):
        out = open(self.work / (unit + ".log"), "ab")
        self.units[unit] = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=out, env=self.env,
                                            cwd=str(self.root / "state"), **PRIORITY)

    def command(self, cmd, **kw):
        """systemctl and systemd-run for our three units; everything else runs as it is, without -E for the stand-in."""
        cmd = [str(x) for x in cmd]
        if cmd[0].endswith("systemctl"):
            unit = cmd[3]
            job = self.units.get(unit)
            alive = job is not None and job.poll() is None
            if cmd[2] == "stop" and alive:
                job.terminate()
                job.wait(30)
            return types.SimpleNamespace(returncode=0, stdout=f"ActiveState={'active' if alive else 'inactive'}\n"
                                         f"MainPID={job.pid if alive else 0}\n")
        if cmd[0].endswith("systemd-run"):
            unit = types.SimpleNamespace(pid=1, code=None)
            unit.poll = lambda: unit.code

            def shadow():
                try:
                    connect = (lambda: socket.create_connection(self.address, timeout=2)) if WINDOWS else None
                    unit.code = L.run_shadow(self.root, self.root, isolated=lambda: True, connect=connect, run=self.command)
                except BaseException as exc:  # noqa: BLE001
                    print("shadow unit:", repr(exc), flush=True)
                    unit.code = 1
            self.units[cmd[cmd.index("--unit") + 1]] = unit
            threading.Thread(target=shadow, daemon=True).start()
            return types.SimpleNamespace(returncode=0, stdout="")
        if cmd[0].endswith("journalctl"):
            return types.SimpleNamespace(returncode=0, stdout="")
        if WINDOWS:
            cmd = [x for x in cmd if x != "-E"]
        kw = {k: v for k, v in kw.items() if k != "env"}
        if kw.get("stderr") == subprocess.DEVNULL:
            kw["stderr"] = open(self.work / "tools.log", "ab")
        return subprocess.run(cmd, env=self.env, **PRIORITY, **kw)

    def station(self):
        context = self.root / "state/capture-context.json"
        argv = [sys.executable, "-B", "-s", str(self.host / "station.py"), "--data", str(self.root / "captures"), "--models",
                str(self.root / "models"), "--pair-key", str(self.work / "rover-key"), "--rover-bind", "127.0.0.1",
                "--no-remote-drive", "--ui-token-file", str(self.root / "state/ui-token"), "--split", "bench", "--group", "bench",
                *(["--capture-context", str(context)] if context.is_file() else [])]
        self.command(["systemctl", "--user", "stop", S.STATION_UNIT])
        self.start(S.STATION_UNIT, argv)
        T.private_write(self.root / "state/station.json", {"argv": argv})

    def watcher(self):
        """What tinyrover_station.sync does: start it unless the record or a cleaning pass says wait."""
        reason = L.hold(self.root)
        job = self.units.get(S.WATCH_UNIT)
        if reason is None and (job is None or job.poll() is not None):
            state = self.root / "state"
            self.start(S.WATCH_UNIT, [sys.executable, "-B", str(self.host / "donkey_queue.py"), "--db", str(state / "training.sqlite"),
                                      "watch", "--data", str(P.view(self.root)), "--routes", str(state / "routes.json"),
                                      "--scratch", str(state), "--shadow-ready", str(state / "shadow-ready")])
        return reason

    def learner(self):
        page = L.Learner(self.root, store=lambda: self.root, run=self.command, talking=lambda: False)
        page.enter()
        return page

    def wait(self, what, seconds, test):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if test():
                return True
            time.sleep(0.1)
        self.say("wait", False, what=what)
        return False

    def do(self, page, name, *args, during=None):
        """One tap, and its answer."""
        self.wait("idle", 30, lambda: not page.busy)
        page.last = None
        page.ask(name, *args)
        while page.busy:
            clip = page.clip
            self.car.look = clip["action"] if clip else None
            if during and clip and clip["stage"] == "push":
                during()
                during = None
            time.sleep(0.05)
        self.car.look = None
        return page.last

    def route(self, page, world, quick=False):
        self.car.world, times, repeats = world, [], []
        said = self.do(page, "begin")
        if said[2] != "begun":
            return self.say("begin", False, said=said)
        self.wait("link", 60, lambda: page.view.get("link") == "ok")
        for action in L.ACTIONS[:3] if quick else L.ACTIONS:
            begun = time.monotonic()
            said = self.do(page, "record", action)
            for _again in range(3):         # the owner does the same when the page says "repeat"
                if said[0] or said[2] not in ("frame_gap", "stale", "link"):
                    break
                repeats.append(said[2])
                begun = time.monotonic()
                said = self.do(page, "record", action)
            times.append(round(time.monotonic() - begun, 1))
            if not said[0]:
                return self.say("clip", False, said=said)
        usable = [c["n"] for c in self.book()["clips"][-len(times):]]
        return self.say("route", True, world=world, clips=len(times), usable=usable, repeats=repeats, seconds_per_clip=max(times))

    def book(self):
        return json.loads(L.record_path(self.root).read_text())

    def upstream(self):
        """The pinned train.examples() on every labelled clip gives exactly the labels the page counted."""
        code = ("import sys, json; from pathlib import Path; sys.path.insert(0, sys.argv[1]); from train import examples; "
                "d = Path(sys.argv[2]); print(json.dumps({p.parent.name: len(list(examples(p.parent, include_replay=True))) "
                "for p in d.glob('*/DONE')}))")
        found = json.loads(subprocess.run([sys.executable, "-c", code, str(self.host), str(self.root / "captures")], env=self.env,
                                          capture_output=True, text=True, check=True).stdout)
        want = {c["episode"]: c["n"] for c in self.book()["clips"] if c["state"] == "saved"}
        return self.say("pinned_rules_agree", {k: v for k, v in found.items() if v} == want, clips=len(want), labels=sum(want.values()))

    def result(self, page, older):
        """Wait for training like the owner does: the page changes by itself."""
        begun = time.monotonic()
        seen = lambda: page.view["phase"] == "result" and page.view["last"]["job"] != older
        while time.monotonic() - begun < 1500 and not seen():
            self.watcher()
            time.sleep(1)
        view = page.view
        self.say("trained", seen(), seconds=round(time.monotonic() - begun), **{k: view.get("last", {}).get(k) for k in
                                                                                ("decision", "old", "new", "missed")})
        return view.get("last")

    def main(self, quick):
        self.station()
        self.car = Car(self.key.encode())
        page = self.learner()
        self.wait("first link", 60, lambda: (self.root / "state/ui-token").exists() and self.car.seq > 5)
        said = self.do(page, "begin")
        self.wait("context wait", 5, lambda: page.view.get("link") == "context_wait")
        self.say("context_waits_for_a_station_start", said[2] == "begun" and page.view.get("link") == "context_wait")
        self.station()          # what the next sync does when the command line changed
        self.wait("link", 60, lambda: page.view.get("link") == "ok")

        self.car.telemetry = {"rear": -1}
        self.wait("no echo", 5, lambda: page.view["blocked"].get("B") == "rear_no_echo")
        self.say("rear_blocked", self.do(page, "record", "B")[2] == "rear_no_echo")
        self.car.telemetry = {}

        def drop():
            self.car.cut = True
        self.wait("link", 5, lambda: page.view.get("link") == "ok")
        session = self.car.session
        said = self.do(page, "record", "F", during=drop)
        self.say("link_drop", said[2] == "link", said=said[2])
        self.wait("reconnect", 60, lambda: self.car.session > session and self.car.seq > 9)
        time.sleep(1)

        self.car.look = "L"     # Home stops in the middle of a push: the thread is simply abandoned
        page.ask("record", "L")
        self.wait("push", 10, lambda: page.clip and page.clip["stage"] == "push")
        page.get = page.post = lambda *_a, **_k: (_ for _ in ()).throw(OSError("Home is gone"))
        page.leave()
        self.wait("stopped", 10, lambda: not page.busy)
        page = self.learner()
        keeper = K.Keeper(self.root, store=lambda: self.root, run=self.command, pause=lambda s: time.sleep(min(s, 2)),
                          opened=None if not WINDOWS else lambda: {max(p.name for p in (self.root / "captures").glob("[0-9]*"))})
        if WINDOWS:
            from test_tinyrover_keep import PathFolder
            keeper.folder = PathFolder
        station = lambda: self.units[S.STATION_UNIT].pid
        T.private_write(S.evidence_path(self.root), {"pid": station(), "frames": [1, 2, 3]})
        self.wait("route sealed after the restart", 30, lambda: keeper.rotate() or json.loads(
            S.console_get("/state", S.read_ui_token(self.root))[1])["capture"]["split"] == "bench")
        extra = [e["kind"] for e in self.book()["extra"]]
        self.say("restart_in_push", self.book()["clips"] == [] and len(extra) >= 2 and self.book()["trying"] is None, repeats=len(extra))

        self.route(page, 1, quick)
        said = self.do(page, "undo")
        self.say("undo", said[2] == "undone")
        if quick:
            self.upstream()
            return self.finish(page)
        said = self.do(page, "record", L.ACTIONS[-1])
        self.say("again_after_undo", said[2] == "saved")
        for world in (2, 3, 4):
            self.say("watcher_held", self.watcher() == "recording")
            if not self.route(page, world):
                return self.finish(page)
        self.upstream()
        self.say("time_to_undo", L.hold(self.root) == "recording_undo")
        first = self.result(page, None)
        self.wait("staged", 60, lambda: page.view.get("ready"))
        job = page.view.get("ready")
        self.say("ready", job == first["job"] and first["decision"] == "improved")

        stops = self.car.counts["STOP"]
        self.car.look = "R"
        said = self.do(page, "shadow")
        begun = time.monotonic()
        turn = 0
        while page.view["shadow"]["state"] in ("none", "running") and time.monotonic() - begun < 400:
            turn += 1
            self.car.look = L.ACTIONS[turn // 10 % 9]
            time.sleep(0.1)
        self.car.look = None
        self.say("shadow", page.view["shadow"]["state"] == "clean", said=said[2], stop_requests=self.car.counts["STOP"] - stops,
                 **{k: page.view["shadow"].get(k) for k in ("predictions", "p95", "age")})
        self.wait("shadow round noted", 20, lambda: any(e["kind"] == "shadow" for e in self.book()["extra"]))
        said = self.do(page, "approve", job)
        self.wait("review", 10, lambda: page.view.get("review") == job)
        self.say("approve", said[2] == "approved" and page.view["review"] == job)
        said = self.do(page, "rollback", job)
        self.wait("review", 10, lambda: page.view.get("review") is None)
        self.say("rollback", said[2] == "rolled_back" and page.view["review"] is None)

        self.do(page, "again")
        for world in (5, 6):
            self.route(page, world)
        second = self.result(page, job)
        self.say("second_pass", second["decision"] in L.DECISIONS and (second["decision"] == "improved") == (page.view["ready"] is not None))
        self.keep(keeper, station)
        self.place(page, keeper)
        return self.finish(page)

    def keep(self, keeper, station):
        """The caps, made small: repeats, undone clips and idle rounds go, accepted clips stay byte for byte."""
        accepted = {c["episode"] for c in self.book()["clips"] if c["state"] == "saved"}

        def sums():
            return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for n in accepted for p in (self.root / "captures" / n).iterdir()}
        before, sizes = sums(), dict(K.CAPS)
        T.private_write(S.evidence_path(self.root), {"pid": station(), "frames": [1, 2, 3]})
        keeper.rotated = keeper.mono() - K.ROTATE
        sent, link, seq = Counter(self.car.counts), self.car.session, self.car.seq
        rotated = keeper.rotate()
        time.sleep(1.5)
        new = {op: n - sent[op] for op, n in self.car.counts.items() if op != "HB" and n != sent[op]}
        self.say("rotate_sends_one_stop", rotated and new == {"STOP": 1}, sent=new, same_link=self.car.session == link,
                 frames_go_on=self.car.seq > seq)
        K.CAPS.update(bench=2_000_000, repeat=1, shadow=1)
        while keeper.round():
            pass
        K.CAPS.update(sizes)
        left = {p.name for p in (self.root / "captures").iterdir()}
        kinds = Counter(json.loads((self.root / "captures" / n / "run.json").read_text())["split"] for n in left - {K.TRASH})
        gone = {e["episode"] for e in self.book()["extra"] if e["kind"] == "repeat"} & left
        self.say("keep", sums() == before and not gone and accepted <= left, accepted=len(accepted), left=dict(kinds))
        self.upstream()

    def place(self, page, keeper):
        """The owner deletes the first training place; the watcher goes on with the rest."""
        refused = self.do(page, "delete", (1, 2))[2]
        page.want_places = True
        self.wait("list", 10, lambda: len(page.view.get("places") or ()) == 6)
        names = {c["episode"]: (c["pass"], c["slot"]) for c in self.book()["clips"] if c["state"] == "saved"}
        end = time.monotonic() + 600        # a job on changed data may still be training: the page says so
        while (said := self.do(page, "delete", (1, 0)))[2] == "in_training" and time.monotonic() < end:
            time.sleep(5)
        while keeper.round():
            pass
        left = {p.name for p in (self.root / "captures").iterdir()}
        self.say("delete_a_place", refused == "exam_stays" and said[2] == "deleting"
                 and {names[n] for n in set(names) - left} == {(1, 0)} and len(set(names) - left) == 9, said=said[2])
        self.upstream()
        self.watcher()
        time.sleep(15)
        self.say("watcher_goes_on", self.units[S.WATCH_UNIT].poll() is None, hold=L.hold(self.root))

    def finish(self, page):
        page.leave()
        moved = {op: n for op, n in self.car.counts.items() if op not in ("HB", "STOP")}
        self.say("nothing_moved", not moved, other_requests=moved)
        self.car.quit = True
        for unit in list(self.units):
            self.command(["systemctl", "--user", "stop", unit])
        print(f"RECORD result={'PASS' if self.ok else 'FAIL'}", flush=True)
        return 0 if self.ok else 1


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--work", type=Path, required=True)
    p.add_argument("--source", type=Path, required=True)
    p.add_argument("--quick", action="store_true")
    a = p.parse_args()
    work = a.work.absolute()
    if str(work).startswith("/var/lib/deckai"):
        p.error("not a test directory")
    work.mkdir(mode=0o700)      # new, or stop
    if WINDOWS:
        import ctypes
        ctypes.windll.kernel32.SetPriorityClass(ctypes.c_void_p(-1), PRIORITY["creationflags"])
    loop = Loop(work, a.source.resolve(strict=True))
    try:
        return loop.main(a.quick)
    finally:
        for unit in list(loop.units.values()):
            if isinstance(unit, subprocess.Popen) and unit.poll() is None:
                unit.kill()


if __name__ == "__main__":
    raise SystemExit(main())
