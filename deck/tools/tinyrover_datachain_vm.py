#!/usr/bin/env python3
"""TinyRover data chain, software only, on the builder VM: recording -> labels -> watcher -> evaluation -> shadow.

Spec: docs/tinyrover-deck-standalone.md sections 5-9 and 18. This proves the chain *after* Stage A on a test-only
root with the SSD store's layout. Nothing here touches a CoreS3, firmware or a motor: the "car" is a fake
CoreS3 WebSocket client (this same file, `--car`, run by the venv) that sends HMAC-signed synthetic frames to the
pinned station on 127.0.0.1, and the station always runs with --no-remote-drive (a MOVE attempt must be refused).

    python3 tools/tinyrover_datachain_vm.py --work DIR --wheels-cache DIR [--clean | --clean-only]

- The venv is built by tinyrover_service.provision (same lock, same pip flags), with the wheel folder pointed at
  --wheels-cache so verified wheels are reused; the snapshot is fec654b + deck-native.patch, extracted and patched
  by the service's own code. Both live in <work>/store/{env,src}.
- <work>/store is the test root (captures/ state/ models/ logs/ tmp/ env/ src/ ...). Test data never leaves it.
- Every step prints `DATACHAIN step=<name> rc=<n> <facts>`; raw tool output goes to <work>/datachain.log (the
  pairing key and console tokens are redacted); <work>/datachain-summary.json has the versions and per-step rc.
- Exit status 0 only when every step passed.
"""
import argparse
from collections import Counter, deque
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import traceback

REPO = Path(__file__).resolve().parents[1]
LINUX = REPO / "deckai-linux"
MARKER = ".datachain-vm-root"
CONSOLE = "http://127.0.0.1:8787"
ROVER_URL = "ws://127.0.0.1:8765/rover"
PLACEHOLDER_BIND = "192.0.2.10"   # TEST-NET-1: only to build the Deck's station argv; replaced by 127.0.0.1
DEVICE = "SYNTHETIC-DECK-VM"      # not SIM / FIXTURE*: trainable and labelable; synthetic by name
ACTIONS = ["STOP", "F", "B", "L", "R", "FL", "FR", "BL", "BR"]
# Upstream tests/donkey_software_loop.py make_route: one spatial frequency per action.
FREQUENCIES = [(0, 1), (1, 0), (1, 1), (0, 2), (2, 0), (2, 1), (1, 2), (2, 2), (1, -1)]
# (group, world seed, split, takes per action): the routes of upstream's software loop, with the Deck's seeded
# route plan names (tinyrover_station.ROUTES: old heldout-old, new heldout-new).
GEN1 = [("train-a", 1, "train", 12), ("train-b", 2, "train", 12),
        ("heldout-old", 3, "eval", 3), ("heldout-new", 4, "eval", 3)]
GEN2 = [("train-c", 5, "train", 4)]
CONTEXT = {"purpose": "demo", "profile": "deck-vm-bench", "task": "datachain-vm", "firmware": "synthetic"}
SHADOW_SECONDS = 20
UNIT = "datachain-vm-watch-"


class Fail(RuntimeError):
    pass


def canon(value):
    return json.dumps(value, allow_nan=False, separators=(",", ":"), sort_keys=True).encode()


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def fact(value):
    text = json.dumps(value, separators=(",", ":")) if isinstance(value, (dict, list)) else str(value)
    return re.sub(r"\s+", "_", text)[:160]


# ================================================================ fake CoreS3 (runs in the venv: aiohttp, PIL)

def car_main(argv):
    """A fake CoreS3: WebSocket client, HMAC-SHA256 on every message, acks HB/STOP, never moves anything."""
    import asyncio
    import hmac
    import io
    import aiohttp
    import numpy as np
    from PIL import Image

    p = argparse.ArgumentParser()
    p.add_argument("--key-file", type=Path, required=True)
    p.add_argument("--url", default=ROVER_URL)
    p.add_argument("--epoch", required=True)
    p.add_argument("--fps", type=float, default=10.0)
    a = p.parse_args(argv)
    key = a.key_file.read_text().strip().encode()
    grid_x, grid_y = np.meshgrid(np.arange(320), np.arange(240))

    def jpeg(pixels):
        out = io.BytesIO()
        Image.fromarray(pixels).save(out, "JPEG", quality=85)  # q94 can exceed the station's 65000-byte limit
        return out.getvalue()

    def image(world, i, take):
        kx, ky = FREQUENCIES[i]
        noise = np.random.default_rng(1000 * world + 50 * i + take).normal(0, 3, grid_x.shape)
        waves = np.sign(np.cos((kx * grid_x + ky * grid_y) * np.pi / 12 + .12 * take + .085 * world))
        return jpeg(np.clip(125 + 95 * waves + noise, 0, 255).astype(np.uint8))

    filler = jpeg(np.full((240, 320), 96, np.uint8))
    st = dict(queue=deque(), cycle=None, cycle_i=0, counts=Counter(), moves=0, frames=0, bad=0, session=0,
              labels={}, quit=False)

    def emit(obj):
        print(json.dumps(obj), flush=True)

    def build(cmd):
        """In the stdin thread: JPEG encoding must not stall the heartbeat acks on the event loop."""
        if cmd.get("op") == "route":
            cmd["items"] = [(cmd["name"], action, image(cmd["world"], i, take))
                            for i, action in enumerate(ACTIONS) for take in range(cmd["takes"])]
        elif cmd.get("op") == "cycle":
            cmd["images"] = [image(cmd["world"], i, 0) for i in range(len(ACTIONS))]
        return cmd

    def handle(cmd):
        op = cmd.get("op")
        if op == "route":
            items = cmd["items"]
            st["labels"][cmd["name"]] = {}
            for n, item in enumerate(items):
                st["queue"].append((*item, n == len(items) - 1))
        elif op == "cycle":
            st["cycle"] = cmd["images"]
        elif op == "idle":
            st["cycle"] = None
        elif op == "stats":
            emit(dict(event="stats", counts=dict(st["counts"]), moves=st["moves"], frames=st["frames"],
                      bad_signatures=st["bad"], session=st["session"]))
        elif op == "quit":
            st["quit"] = True

    def sign(body):
        return hmac.digest(key, body, "sha256") + body

    async def one_session(http, session):
        async with http.ws_connect(a.url, max_msg_size=0) as ws:
            epoch = a.epoch
            await ws.send_bytes(sign(canon(dict(type="hello", v=1, epoch=epoch, session=session, device=DEVICE,
                                                reset_reason="synthetic_vm", fw="none")) + b"\n"))
            st["session"] = session
            emit(dict(event="connected", session=session))
            hb = {"n": 0}

            async def rx():
                async for msg in ws:
                    if msg.type != aiohttp.WSMsgType.BINARY:
                        continue
                    data = msg.data
                    if len(data) < 33 or not hmac.compare_digest(data[:32], hmac.digest(key, data[32:], "sha256")):
                        st["bad"] += 1
                        continue
                    fields = data[32:].decode().split()
                    _sess, serial, kind, seq = fields[0], int(fields[1]), fields[2], int(fields[3])
                    st["counts"][kind] += 1
                    now_us = time.monotonic_ns() // 1000
                    if kind == "HB":
                        hb["n"] += 1
                        ack = dict(type="ack", session=session, serial=serial, result="hb", rx_us=now_us)
                    elif kind == "STOP":
                        ack = dict(type="ack", session=session, serial=serial, result="stop", id=serial, seq=seq)
                    else:  # MOVE / HOLD / REL must never arrive on a --no-remote-drive station
                        st["moves"] += kind == "MOVE"
                        emit(dict(event="drive_command_received", kind=kind))
                        ack = dict(type="ack", session=session, serial=serial, result="rejected", id=serial, seq=seq)
                    await ws.send_bytes(sign(canon(ack) + b"\n"))

            async def tx():
                while hb["n"] < 3:          # frames start only after valid heartbeats (clock sync)
                    await asyncio.sleep(0.05)
                seq = 0
                period = 1.0 / a.fps
                next_at = time.monotonic()
                while not st["quit"]:
                    tag = None
                    if st["queue"]:
                        name, action, pic, last = st["queue"].popleft()
                        tag = (name, action, last)
                    elif st["cycle"]:
                        pic = st["cycle"][st["cycle_i"] % len(st["cycle"])]
                        st["cycle_i"] += 1
                    else:
                        pic = filler
                    seq += 1
                    us = time.monotonic_ns() // 1000
                    ms = (us // 1000) & 0xFFFFFFFF
                    meta = dict(type="frame", session=session, epoch=epoch, seq=seq, capture_us=us, send_us=us,
                                ms=ms, mode="LOCK", arm=0, active="STOP", why="stop", hit=0, tilt=0,
                                front=[800, ms], rear=[800, ms], sonar=[-1, 0], imu_ok=1,
                                imu=[[ms, 0, 0, 1, 0, 0, 0]], light=0, env=0, battery=0)
                    await ws.send_bytes(sign(canon(meta) + b"\n" + pic))
                    st["frames"] += 1
                    if tag:
                        st["labels"][tag[0]][str(seq)] = tag[1]
                        if tag[2]:
                            emit(dict(event="route_done", name=tag[0], session=session, labels=st["labels"][tag[0]]))
                    next_at += period
                    await asyncio.sleep(max(0.0, next_at - time.monotonic()))
                await ws.close()

            tasks = [asyncio.create_task(rx()), asyncio.create_task(tx())]
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            if st["queue"]:
                emit(dict(event="route_aborted", session=session))
                st["queue"].clear()
            emit(dict(event="disconnected", session=session))

    async def main():
        loop = asyncio.get_running_loop()

        def reader():
            for raw in sys.stdin:
                if raw.strip():
                    loop.call_soon_threadsafe(handle, build(json.loads(raw)))
            loop.call_soon_threadsafe(handle, {"op": "quit"})
        threading.Thread(target=reader, daemon=True).start()
        session = 0
        async with aiohttp.ClientSession() as http:
            while not st["quit"]:
                session += 1
                try:
                    await one_session(http, session)
                except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as exc:
                    emit(dict(event="connect_failed", session=session, error=type(exc).__name__))
                for _ in range(10):
                    if st["quit"]:
                        break
                    await asyncio.sleep(0.1)
        emit(dict(event="stats", counts=dict(st["counts"]), moves=st["moves"], frames=st["frames"],
                  bad_signatures=st["bad"], session=st["session"]))

    asyncio.run(main())
    return 0


# ================================================================ the harness (system python3)

class Harness:
    def __init__(self, work, cache):
        sys.path.insert(0, str(LINUX))
        import tinyrover_service as T
        import tinyrover_station as S
        self.T, self.S = T, S
        self.work, self.cache = work, cache
        self.store, self.home = work / "store", work / "home"
        self.logs = self.store / "logs"
        self.log_path = work / "datachain.log"
        self.secrets = set()
        self.steps, self.versions = {}, {}
        self.extra_env = {}            # empty on the VM
        self.py = None                 # the venv python
        self.station = self.car = self.watch = None
        self.watch_mode = self.isolation = "none"
        self.car_events, self.car_lock = [], threading.Lock()
        self.jobs = {}
        self.ui = None
        self.started = time.time()

    # ------------------------------------------------------------ logging

    def scrub(self, text):
        for s in self.secrets:
            if s:
                text = text.replace(s, "<redacted>")
        return text

    def raw(self, title, text=""):
        with open(self.log_path, "a", encoding="utf-8") as log:
            log.write(f"\n===== {title} ({time.strftime('%H:%M:%S')})\n")
            if text:
                log.write(self.scrub(text if text.endswith("\n") else text + "\n"))

    def say(self, step, rc, facts):
        text = f"DATACHAIN step={step} rc={rc} " + " ".join(f"{k}={fact(v)}" for k, v in facts.items())
        text = self.scrub(text.strip())
        print(text, flush=True)
        self.raw("result", text)
        self.steps[step] = dict(rc=rc, **{k: v for k, v in facts.items()})

    def step(self, name, fn, needs=()):
        missing = [n for n in needs if self.steps.get(n, {}).get("rc") != 0]
        if missing:
            self.say(name, 125, {"skipped": "needs_" + "+".join(missing)})
            return False
        self.raw(f"step {name} begins")
        try:
            facts = fn() or {}
            self.say(name, 0, facts)
            return True
        except Fail as exc:
            self.raw(f"step {name} failed", traceback.format_exc())
            self.say(name, 1, {"reason": str(exc)})
        except Exception as exc:  # noqa: BLE001 - recorded with its traceback, then the run goes on
            self.raw(f"step {name} error", traceback.format_exc())
            self.say(name, 2, {"reason": f"{type(exc).__name__}:{exc}"})
        return False

    def run(self, argv, *, timeout=600, env=None, cwd=None, title=None, check=True):
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env, cwd=cwd,
                           stdin=subprocess.DEVNULL)
        self.raw(title or " ".join(map(str, argv[:6])), f"$ {' '.join(map(str, argv))}\nrc={p.returncode}\n"
                 f"--- stdout\n{p.stdout}--- stderr\n{p.stderr}")
        if check and p.returncode:
            raise Fail(f"{title or Path(str(argv[0])).name}_rc_{p.returncode}")
        return p

    # ------------------------------------------------------------ provision (service code path)

    def prepare(self):
        T = self.T
        self.log_path.unlink(missing_ok=True)
        for name in ("captures", "state", "models", "logs", "tmp", "outbox", "wheels"):
            path = self.store / name
            if path.exists():
                T.make_writable(path)
                shutil.rmtree(path)
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.cache.mkdir(mode=0o700, parents=True, exist_ok=True)

    def read_pin(self, name):
        return (LINUX / name).read_bytes()

    def provision(self):
        T = self.T
        if sys.version_info[:2] != (3, 13):
            raise Fail(f"python_{sys.version.split()[0]}_is_not_cp313")
        lock, _source, patch = T.load_pins(self.read_pin)
        missing = sum(r["size"] for r in lock["wheels"] if not (self.cache / r["file"]).is_file())
        identity = T.env_id(lock, T.interpreter_id())
        need = missing + (0 if (self.store / "env" / identity / "deckai-env.json").is_file() else T.INSTALL_ESTIMATE)
        free = shutil.disk_usage(self.work).free
        if free < need + (256 << 20):
            raise Fail(f"not_enough_space_free_{free >> 20}MiB_need_{need >> 20}MiB")
        if need > missing:                # the venv is still to be built: Debian splits venv/ensurepip out
            probe = self.work / "venv-probe"
            p = subprocess.run([sys.executable, "-I", "-m", "venv", str(probe)], capture_output=True, text=True,
                               timeout=300, stdin=subprocess.DEVNULL)
            shutil.rmtree(probe, ignore_errors=True)
            if p.returncode:
                self.raw("venv probe", p.stdout + p.stderr)
                raise Fail("python3_venv_unavailable_install_python3.13-venv")
        cache, scratch = self.cache, self.store / "tmp"
        layout, pip_env = T.layout, T.pip_env

        def cached_layout(root):        # provision() unchanged; only its wheel folder is the reusable cache
            dirs = layout(root)
            dirs["wheels"] = cache
            return dirs

        def pip_env_tmp(home):          # pip's temp files stay in the test root, not a small /tmp
            return dict(pip_env(home), TMPDIR=str(scratch))
        T.layout, T.pip_env = cached_layout, pip_env_tmp
        try:
            self.store.mkdir(mode=0o700, parents=True, exist_ok=True)
            state = T.provision(self.home, self.read_pin, root=self.store, check=lambda: None)
        except T.Stop as exc:
            raise Fail("provision_" + exc.args[0]) from None
        finally:
            T.layout, T.pip_env = layout, pip_env
        unused = self.store / "wheels"   # layout() makes it; the cache is used instead
        if unused.is_dir() and not any(unused.iterdir()):
            unused.rmdir()
        self.env_state = state
        self.py, self.host = self.S.runtime(self.store, state)
        self.raw("provision state", json.dumps(state, indent=1, sort_keys=True))
        self.versions.update(env_id=state["env_id"], snapshot=state["snapshot"], python=state["python"],
                             patch_sha256=state["patch_sha256"])
        return dict(env=state["env_id"][:12], snapshot=state["snapshot"], py=state["python"],
                    downloaded_now=state["downloaded_now"], installed_bytes=state["installed_bytes"])

    # ------------------------------------------------------------ the venv tools

    def tool_env(self):
        return dict(self.watch_env, **self.extra_env)

    def queue(self, *args, title=None, check=True, timeout=600):
        argv = [str(self.py), "-B", "-s", "-E", str(self.host / "donkey_queue.py"),
                "--db", str(self.store / "state" / "training.sqlite"), *map(str, args)]
        p = self.run(argv, env=self.tool_env(), cwd=str(self.store / "state"), title=title or f"donkey_queue {args[0]}",
                     check=check, timeout=timeout)
        return p

    def upstream_json(self, code, *args):
        """Run a snippet in the venv with the pinned host on sys.path; it prints one JSON object."""
        argv = [str(self.py), "-B", "-s", "-E", "-c",
                "import sys, json; sys.path.insert(0, sys.argv[1]); " + code, str(self.host), *map(str, args)]
        p = self.run(argv, env=self.tool_env(), cwd=str(self.store / "tmp"), title="upstream check")
        return json.loads(p.stdout.strip().splitlines()[-1])

    # ------------------------------------------------------------ station (the Deck argv, loopback bind)

    def station_start(self):
        S = self.S
        for port in (8765, 8787):
            if S.port_busy(port=port):
                raise Fail(f"port_{port}_busy")
        S.ensure_key(self.store, self.py, self.host)
        key = S.read_key(S.key_path(self.store))
        self.secrets.add(key)
        deck = S.station_command(self.store, self.env_state, PLACEHOLDER_BIND)
        cut = deck.index("--")
        unit, payload = deck[:cut], list(deck[cut + 1:])
        if payload.count("--rover-bind") != 1 or "--no-remote-drive" not in payload or "--allow-drive" in payload:
            raise Fail("station_argv_unexpected")
        payload[payload.index("--rover-bind") + 1] = "127.0.0.1"
        payload[0] = str(self.py)
        env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", **self.extra_env}
        for i, item in enumerate(unit):
            if item == "--setenv":
                k, _, v = unit[i + 1].partition("=")
                env[k] = v
        cwd = next(x.split("=", 1)[1] for x in unit if x.startswith("--working-directory="))
        (self.store / "state" / "ui-token").unlink(missing_ok=True)
        out = open(self.logs / "station.out", "ab")
        self.station = subprocess.Popen(payload, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=out,
                                        stderr=subprocess.STDOUT, start_new_session=True)
        self.raw("station start", "deck argv (unit, with the placeholder bind):\n" + " ".join(deck)
                 + "\nrun here as a plain subprocess, bind 127.0.0.1:\n" + " ".join(payload))
        until = time.monotonic() + 120
        while time.monotonic() < until:
            if self.station.poll() is not None:
                raise Fail(f"station_exited_{self.station.returncode}")
            self.ui = S.read_ui_token(self.store)
            if self.ui:
                self.secrets.add(self.ui)
                try:
                    if self.http("GET", "/state")[0] == 200:
                        return deck
                except OSError:
                    pass
            time.sleep(0.3)
        raise Fail("station_not_ready")

    def station_stop(self):
        if self.station and self.station.poll() is None:
            stop_process(self.station)
        self.station = None

    def http(self, method, path, body=None, token=True, timeout=5):
        from urllib.error import HTTPError
        from urllib.request import ProxyHandler, Request, build_opener
        headers = {"X-Station": self.ui} if token else {}
        if body is not None:
            headers["Content-Type"] = "application/json"
        data = body if body is not None else (b"" if method == "POST" else None)
        request = Request(CONSOLE + path, data=data, headers=headers, method=method)
        try:
            with build_opener(ProxyHandler({})).open(request, timeout=timeout) as response:
                return response.status, response.read()
        except HTTPError as exc:
            return exc.code, exc.read()

    def state(self):
        code, body = self.http("GET", "/state")
        if code != 200:
            raise Fail(f"state_http_{code}")
        return json.loads(body)

    def wait_state(self, pred, timeout, what):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            try:
                st = self.state()
                if pred(st):
                    return st
            except (OSError, ValueError, Fail):
                pass
            time.sleep(0.2)
        raise Fail(f"timeout_{what}")

    # ------------------------------------------------------------ the fake car

    def car_start(self):
        env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": str(self.store / "tmp"), **self.extra_env}
        self.car = subprocess.Popen([str(self.py), "-B", "-s", "-E", str(Path(__file__).resolve()), "--car",
                                     "--key-file", str(self.S.key_path(self.store)), "--epoch",
                                     "da7ac4a1" + secrets.token_hex(4)],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=open(self.logs / "car.err", "ab"), text=True, env=env,
                                    start_new_session=True)

        def reader():
            with open(self.logs / "car.out", "a", encoding="utf-8") as out:
                for raw in self.car.stdout:
                    out.write(raw)
                    out.flush()
                    try:
                        event = json.loads(raw)
                    except ValueError:
                        continue
                    with self.car_lock:
                        self.car_events.append(event)
        threading.Thread(target=reader, daemon=True).start()

    def car_cmd(self, **cmd):
        self.car.stdin.write(json.dumps(cmd) + "\n")
        self.car.stdin.flush()

    def car_wait(self, pred, timeout, what, since=0):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            with self.car_lock:
                for event in self.car_events[since:]:
                    if pred(event):
                        return event
            if self.car.poll() is not None:
                raise Fail("car_exited")
            time.sleep(0.1)
        raise Fail(f"timeout_{what}")

    def car_stats(self):
        mark = len(self.car_events)
        self.car_cmd(op="stats")
        return self.car_wait(lambda e: e.get("event") == "stats", 10, "car_stats", since=mark)

    def connected(self):
        """The car is linked and its frames are fresh (the clock sync via HB acks works)."""
        return self.wait_state(lambda s: s.get("frame", {}).get("type") == "frame"
                               and s["frame"].get("fresh") == "fresh" and s.get("camera") == "live", 60, "car_link")

    # ------------------------------------------------------------ recording helpers

    def finish(self, next_split, next_group):
        before = self.state().get("completed_capture")
        code, body = self.http("POST", f"/input?a=FINISH&next_split={next_split}&next_group={next_group}")
        if code != 200:
            raise Fail(f"finish_http_{code}")
        st = self.wait_state(lambda s: s.get("completed_capture") not in (None, before)
                             and s.get("capture") == {"split": next_split, "group": next_group}
                             and not s.get("finishing"), 15, "seal")
        episode = st["completed_capture"]
        if not (self.store / "captures" / episode / "DONE").is_file():
            raise Fail("sealed_episode_without_DONE")
        return episode

    def record(self, group, world, split, takes, next_split, next_group):
        cap = self.state().get("capture")
        if cap != {"split": split, "group": group}:
            raise Fail(f"episode_not_ready_for_{group}")
        mark = len(self.car_events)
        self.car_cmd(op="route", name=group, world=world, takes=takes)
        done = self.car_wait(lambda e: e.get("event") in ("route_done", "route_aborted"), 120 + takes * 10,
                             f"route_{group}", since=mark)
        if done["event"] != "route_done" or done["name"] != group:
            raise Fail(f"route_{group}_aborted")
        episode = self.finish(next_split, next_group)
        manifest = json.loads((self.store / "captures" / episode / "run.json").read_text())
        if (manifest.get("schema"), manifest.get("split"), manifest.get("group")) != (1, split, group) \
                or manifest.get("device", {}).get("device") != DEVICE:
            raise Fail(f"run_json_mismatch_{group}")
        events = [json.loads(x) for x in (self.store / "captures" / episode / "events.jsonl").read_text().splitlines()]
        frames = {str(e["seq"]) for e in events if e.get("type") == "frame"}
        if not set(done["labels"]) <= frames:
            raise Fail(f"route_frames_not_in_episode_{group}")
        if not any(e.get("type") == "capture_end" for e in events):
            raise Fail("no_capture_end_event")
        return episode, done["labels"]

    def post_labels(self, episode, labels):
        body = canon({"revision": sha256(canon({})), "labels": labels})
        code, reply = self.http("POST", f"/review/{episode}/labels", body)
        return code, reply

    # ------------------------------------------------------------ watcher

    def watch_lines(self):
        path = self.logs / "watch.out"
        rows = []
        if path.is_file():
            for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
                if raw.startswith("{"):
                    try:
                        rows.append(json.loads(raw))
                    except ValueError:
                        pass
        return rows

    def watch_wait(self, pred, timeout, what, since=0):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            rows = self.watch_lines()
            for i in range(since, len(rows)):
                if pred(rows[i]):
                    return rows[i], i
            if not self.watch_alive():
                raise Fail("watcher_exited")
            time.sleep(1)
        raise Fail(f"timeout_{what}")

    def watch_alive(self):
        if self.watch_mode == "systemd":
            p = subprocess.run(["systemctl", "--user", "is-active", self.watch], capture_output=True, text=True)
            return p.stdout.strip() in ("active", "activating")
        return self.watch is not None and self.watch.poll() is None

    def probe_systemd(self):
        if not shutil.which("systemd-run"):
            return "no_systemd_run"
        code = "import socket; print(','.join(n for _, n in socket.if_nameindex()))"
        try:
            p = subprocess.run(["systemd-run", "--user", "--quiet", "--wait", "--pipe", "--collect",
                                "-p", "PrivateNetwork=yes", str(self.py), "-I", "-c", code],
                               capture_output=True, text=True, timeout=90, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as exc:
            return "probe_" + type(exc).__name__
        self.raw("systemd-run --user PrivateNetwork probe", f"rc={p.returncode}\n{p.stdout}{p.stderr}")
        if p.returncode == 0 and p.stdout.strip() == "lo":
            return None
        return f"probe_rc_{p.returncode}_{p.stdout.strip() or 'no_output'}"

    def watcher_start(self):
        S = self.S
        captured = {}

        def execve(path, argv, environ):
            captured.update(path=path, argv=list(argv), env=dict(environ))
        gate = S.station_gate
        S.station_gate = lambda root, key: None   # Stage A's acceptance record is not part of this test root
        try:
            S.run_watch(self.home, self.store, execve=execve, isolated=lambda: True)
        finally:
            S.station_gate = gate
        argv, environ = captured["argv"], captured["env"]
        if argv[2:4] != [str(self.host / "donkey_queue.py"), "--db"] or "watch" not in argv:
            raise Fail("watch_argv_unexpected")
        self.watch_env = environ
        deck = S.watch_command(Path(__file__), "0" * 64, self.store)
        cut = deck.index("--")
        props = deck[1:cut]
        props[props.index("--unit") + 1] = unit = UNIT + secrets.token_hex(4) + ".service"
        reason = self.probe_systemd()
        out, err = self.logs / "watch.out", self.logs / "watch.err"
        payload = [str(self.py), *argv[1:]]   # == argv[0] (runtime's venv python)
        if reason is None:
            command = [deck[0], *props, "-p", f"StandardOutput=append:{out}", "-p", f"StandardError=append:{err}",
                       "--", "/usr/bin/env", "-i", *[f"{k}={v}" for k, v in sorted(environ.items())], *payload]
            self.run(command, timeout=60, title="watcher unit start")
            self.watch, self.watch_mode, self.isolation = unit, "systemd", "netns"
        else:
            self.watch = subprocess.Popen(payload, env=dict(environ, **self.extra_env), stdin=subprocess.DEVNULL,
                                          stdout=open(out, "ab"), stderr=open(err, "ab"), start_new_session=True)
            self.watch_mode, self.isolation = "subprocess", "none"
            command = payload
        self.raw("watcher", f"deck unit: {' '.join(deck)}\nexec (from tinyrover_station.run_watch): {' '.join(argv)}\n"
                 f"mode={self.watch_mode} systemd_probe={reason or 'ok'}\nrun: {' '.join(command)}")
        first, _ = self.watch_wait(lambda r: r.get("status") in ("need_demonstrations", "need_holdout_routes"),
                                   120, "first_watch_status")
        props_text = [x for x in props if "=" in x and x.split("=")[0] in (
            "PrivateNetwork", "Nice", "IOSchedulingClass", "CPUQuota", "MemoryMax")]
        return dict(mode=self.watch_mode, isolation=self.isolation, systemd=reason or "ok",
                    unit_props=",".join(props_text), first_status=first["status"],
                    note="stage_a_gate_skipped_in_test_root")

    def watcher_stop(self):
        if self.watch_mode == "systemd" and self.watch:
            subprocess.run(["systemctl", "--user", "stop", self.watch], capture_output=True, timeout=60)
            subprocess.run(["systemctl", "--user", "reset-failed", self.watch], capture_output=True, timeout=20)
        elif self.watch is not None and self.watch.poll() is None:
            stop_process(self.watch)
        self.watch = None

    def jobs_in_db(self):
        db = sqlite3.connect(f"file:{self.store / 'state' / 'training.sqlite'}?mode=ro", uri=True, timeout=10)
        try:
            return [(job, json.loads(receipt) if receipt else None)
                    for job, receipt in db.execute("SELECT id, receipt FROM visual_jobs ORDER BY seq")]
        finally:
            db.close()

    # ------------------------------------------------------------ steps

    def s_recording(self):
        # The capture context (upstream capture_context.py format) is in place before the station starts, so
        # every round carries it before the watcher can see the round (as in upstream's own software loop).
        S, context = self.S, self.store / "state" / "capture-context.json"
        plain = S.station_command(self.store, self.env_state, PLACEHOLDER_BIND)
        if "--capture-context" in plain or context.exists():
            raise Fail("capture_context_without_file")
        context.write_text(json.dumps(CONTEXT))
        self.station_cmd = self.station_start()
        if self.station_cmd != plain + ["--capture-context", str(context)]:
            raise Fail("capture_context_argv_unexpected")
        self.car_start()
        self.connected()
        st = self.state()
        if st.get("capture") != {"split": "bench", "group": "bench"}:
            raise Fail("first_episode_not_bench")
        seq = str(st["frame"]["seq"])
        refused = {}
        for name, path in (("move", f"/input?a=F&seq={seq}"), ("auto", f"/input?a=AUTO&seq={seq}"),
                           ("bench_hold", "/bench?op=begin&a=F&token=" + "0" * 36)):
            code, body = self.http("POST", path)
            refused[name] = code
            self.raw(f"drive attempt {name}", f"POST {path.split('?')[0]} -> {code} {body[:80]!r}")
        if any(code != 403 for code in refused.values()):
            raise Fail(f"drive_not_refused_{refused}")
        label = None
        for _ in range(20):        # LABEL marks the newest fresh frame STOP (an /input op Home uses)
            seq = str(self.state()["frame"]["seq"])
            label, _body = self.http("POST", f"/input?a=LABEL&seq={seq}")
            if label == 200:
                break
            time.sleep(0.1)
        if label != 200:
            raise Fail("label_input_refused")
        self.episodes = {"bench": [self.finish("train", GEN1[0][0])]}
        events = (self.store / "captures" / self.episodes["bench"][0] / "events.jsonl").read_text()
        if '"type":"label"' not in events:
            raise Fail("label_event_missing")
        self.labels = {}
        chain = GEN1 + [("bench", None, "bench", None)]
        for (group, world, split, takes), (ngroup, _w, nsplit, _t) in zip(GEN1, chain[1:]):
            episode, labels = self.record(group, world, split, takes, nsplit, ngroup)
            self.episodes[group] = [episode]
            self.labels[group] = labels
        stats = self.car_stats()
        sealed = sorted(p.parent.name for p in (self.store / "captures").glob("*/DONE"))
        loose = [p.parent.name for p in (self.store / "captures").glob("*/DISCONNECTED")]
        if stats["moves"] or loose or len(sealed) != 5:
            raise Fail(f"unexpected_moves_{stats['moves']}_or_disconnected_{len(loose)}_sealed_{len(sealed)}")
        return dict(sealed=len(sealed), frames_sent=stats["frames"], hb=stats["counts"].get("HB", 0),
                    stop_cmds=stats["counts"].get("STOP", 0), move_http=refused["move"], auto_http=refused["auto"],
                    bench_hold_http=refused["bench_hold"], moves_received=stats["moves"],
                    route_frames={g: len(v) for g, v in self.labels.items()}, remote_drive="off",
                    bind="127.0.0.1:8765")

    def label_all(self, groups):
        out = {}
        for group in groups:
            episode = self.episodes[group][0]
            code, reply = self.post_labels(episode, self.labels[group])
            if code != 200:
                raise Fail(f"labels_http_{code}_{group}")
            revision = json.loads(reply)["revision"]
            on_disk = json.loads((self.store / "captures" / episode / "labels.json").read_text())
            if on_disk != self.labels[group] or revision != sha256(canon(on_disk)):
                raise Fail(f"labels_not_saved_{group}")
            out[group] = len(on_disk)
        return out

    def s_labelling(self):
        # The review list only shows sealed (DONE) episodes; Home posts labels through the station's endpoint.
        code, page = self.http("GET", "/reviews", token=False)
        listed = sum(e in page.decode("utf-8", "replace") for v in self.episodes.values() for e in v)
        bench_code, _ = self.post_labels(self.episodes["bench"][0], {})
        no_token, _ = self.http("POST", f"/review/{self.episodes['train-a'][0]}/labels",
                                canon({"revision": sha256(b"{}"), "labels": {}}), token=False)
        if code != 200 or listed != 5 or bench_code != 403 or no_token != 403:
            raise Fail(f"review_list_{code}_{listed}_bench_{bench_code}_no_token_{no_token}")
        counts = self.label_all([g for g, *_ in GEN1])
        return dict(labelled=counts, reviews_listed=listed, bench_labels_http=bench_code,
                    no_token_http=no_token, writer="station_review_endpoint")

    def s_watcher(self):
        row, i = self.watch_wait(lambda r: r.get("status") == "pending", 600, "gen1_enqueued")
        job = row["job"]
        done, j = self.watch_wait(lambda r: r.get("status") == "finished" and r.get("job") == job, 3600,
                                  "gen1_trained", since=i)
        ready, _ = self.watch_wait(lambda r: r.get("status") == "shadow_ready" and r.get("job") == job, 300,
                                   "gen1_shadow_ready", since=j)
        self.jobs["gen1"] = job
        report = json.loads((Path(ready["bundle"]) / "report.json").read_text())
        if done["decision"] != "improved":
            raise Fail(f"gen1_decision_{done['decision']}")
        new = report["by_route"]["new"]
        return dict(job=job[:12], enqueued="auto", decision=done["decision"], training=report["training"],
                    train=report["train"], eval=report["eval"],
                    new_route_correct={k: v["correct"] for k, v in new.items()},
                    shadow_ready=Path(ready["bundle"]).name[:12], mode=self.watch_mode, isolation=self.isolation)

    def s_generation2(self):
        rows = len(self.watch_lines())
        st = self.state()
        group, world, split, takes = GEN2[0]
        if st.get("capture") != {"split": "bench", "group": "bench"}:
            raise Fail("not_on_bench")
        self.episodes["bench"].append(self.finish(split, group))
        episode, labels = self.record(group, world, split, takes, "bench", "bench")
        self.episodes[group], self.labels[group] = [episode], labels
        counts = self.label_all([group])
        row, i = self.watch_wait(lambda r: r.get("status") == "pending" and r.get("job") != self.jobs["gen1"],
                                 600, "gen2_enqueued", since=rows)
        job = row["job"]
        done, _ = self.watch_wait(lambda r: r.get("status") == "finished" and r.get("job") == job, 3600,
                                  "gen2_trained", since=i)
        self.jobs["gen2"], self.gen2_receipt = job, done
        out = self.store / "outbox" / "candidate" / job
        out.parent.mkdir(parents=True, exist_ok=True)
        self.queue("export", job, "--out", out)
        self.gen2_dir = out
        return dict(job=job[:12], enqueued="auto", labelled=counts, decision=done["decision"],
                    exported="outbox/candidate/" + job[:12])

    def s_route_eval(self):
        report = json.loads((self.gen2_dir / "report.json").read_text())
        manifest = json.loads((self.gen2_dir / "manifest.json").read_text())
        train = [r for r in manifest["records"] if r["split"] == "train"]
        held = [r for r in manifest["records"] if r["split"] == "eval"]
        for key in ("group", "episode", "sha"):
            if {r[key] for r in train} & {r[key] for r in held}:
                raise Fail(f"holdout_overlap_{key}")
        if {r["group"] for r in held} != {"heldout-old", "heldout-new"} or manifest["routes"] != \
                {"old": ["heldout-old"], "new": ["heldout-new"]}:
            raise Fail("route_plan_not_the_seeded_one")
        if report["training"] != "lora_folded" or (report["reference"] or {}).get("job") != self.jobs["gen1"]:
            raise Fail("gen2_not_incremental_on_gen1")
        by = report["by_route"]
        table = {role: {name: f"{v['correct']}/{v['n']}" for name, v in by[role].items()} for role in ("old", "new")}
        self.raw("route evaluation (gen2 report by_route)", json.dumps(table, indent=1))
        return dict(old_candidate=self.jobs["gen1"][:12], new_candidate=self.jobs["gen2"][:12],
                    heldout_groups="heldout-old+heldout-new", heldout_frames=len(held), train_frames=len(train),
                    overlap="none", old_route=table["old"], new_route=table["new"],
                    missed_stop=report["results"]["donkey_cnn"]["missed_stop"], status=report["status"])

    def s_tie(self):
        decision = self.gen2_receipt["decision"]
        report = json.loads((self.gen2_dir / "report.json").read_text())
        new = report["by_route"]["new"]
        ceiling = max(v["correct"] for k, v in new.items() if k != "donkey_cnn")
        improved = [job for job, receipt in self.jobs_in_db() if receipt and receipt.get("decision") == "improved"]
        ready = sorted(p.name for p in (self.store / "state" / "shadow-ready").iterdir() if not p.name.startswith("."))
        empty = self.store / "tmp" / "empty-shadow.jsonl"
        empty.write_text("")
        refused = self.queue("approve-shadow", self.gen2_dir, "--log", empty, check=False,
                             title="approve-shadow of the tie candidate (must be refused)").returncode
        if decision != "tie_only" or new["donkey_cnn"]["correct"] != ceiling:
            raise Fail(f"gen2_decision_{decision}_cnn_{new['donkey_cnn']['correct']}_ceiling_{ceiling}")
        if improved != [self.jobs["gen1"]] or ready != [self.jobs["gen1"]] or refused == 0:
            raise Fail("old_candidate_not_kept")
        return dict(decision=decision, new_route_cnn=new["donkey_cnn"]["correct"], ceiling=ceiling,
                    promoted=improved[0][:12], shadow_ready=[r[:12] for r in ready],
                    approve_tie_rc=refused, kept="old_candidate")

    def s_capture_context(self):
        """Regression for station_command --capture-context: rounds carry the context; bench stays out."""
        captures = self.store / "captures"
        sealed = sorted(p.parent for p in captures.glob("*/DONE"))
        carried = [d.name for d in sealed if (d / "context.json").is_file()
                   and json.loads((d / "context.json").read_text()) == CONTEXT]
        if len(carried) != len(sealed):
            raise Fail(f"context_missing_in_{len(sealed) - len(carried)}_of_{len(sealed)}")
        manifest = json.loads((self.gen2_dir / "manifest.json").read_text())
        scope = sha256(canon([DEVICE, CONTEXT["profile"], CONTEXT["task"]]))
        if any(r.get("capture_context") != CONTEXT for r in manifest["records"]) or manifest["capture_scope"] != scope:
            raise Fail("manifest_without_context")
        # One more bench round while the watcher runs: sealed, with the context, and never enqueued.
        jobs_before = len(self.jobs_in_db())
        if self.state().get("capture") != {"split": "bench", "group": "bench"}:
            raise Fail("not_on_bench")
        time.sleep(1.5)
        episode = self.finish("bench", "bench")
        self.episodes["bench"].append(episode)
        if json.loads((captures / episode / "context.json").read_text()) != CONTEXT:
            raise Fail("bench_round_without_context")
        time.sleep(25)                            # the watcher polls every 10 s; let it observe twice
        check = self.upstream_json(
            "from pathlib import Path; from donkey_replay import dataset; from train import examples; "
            "d = Path(sys.argv[2]); t, h = dataset(d); "
            "print(json.dumps(dict(episodes=sorted({r['episode'] for r in t + h}), bench_rows=sum("
            "len(list(examples(d / e, include_replay=True))) for e in sys.argv[3].split(',')))))",
            captures, ",".join(self.episodes["bench"]))
        jobs_after = len(self.jobs_in_db())
        if set(self.episodes["bench"]) & set(check["episodes"]) or check["bench_rows"]:
            raise Fail(f"bench_rows_{check['bench_rows']}")
        if jobs_after != jobs_before or not self.watch_alive():
            raise Fail(f"bench_round_enqueued_jobs_{jobs_before}_{jobs_after}")
        return dict(context_fields=sorted(CONTEXT), episodes_with_context=f"{len(carried) + 1}/{len(sealed) + 1}",
                    manifest_records_with_context=len(manifest["records"]), capture_scope=scope[:12],
                    bench_rounds=len(self.episodes["bench"]), bench_rows=check["bench_rows"],
                    jobs_before=jobs_before, jobs_after=jobs_after, file_created_by_deckai=0,
                    content_loaded="at_station_start")

    def s_shadow(self):
        job = self.jobs["gen1"]
        bundle = self.store / "state" / "shadow-ready" / job
        self.car_cmd(op="cycle", world=4)       # held-out new-route images through the live station
        time.sleep(1.0)
        before = self.car_stats()
        log = self.logs / f"shadow-{job[:12]}-1.jsonl"
        with open(log, "wb") as out, open(self.logs / "shadow.err", "ab") as err:
            p = subprocess.run([str(self.py), "-B", "-s", "-E", str(self.host / "donkey_shadow.py"), str(bundle),
                                "--seconds", str(SHADOW_SECONDS), "--console", CONSOLE],
                               stdout=out, stderr=err, env=self.tool_env(), cwd=str(self.store / "tmp"),
                               timeout=SHADOW_SECONDS + 300, stdin=subprocess.DEVNULL)
        self.car_cmd(op="idle")
        after = self.car_stats()
        text = log.read_text()
        self.raw("shadow log", text)
        if p.returncode:
            raise Fail(f"shadow_rc_{p.returncode}")
        events = [json.loads(x) for x in text.splitlines() if x.strip()]
        summary = events[-1]
        actions = Counter(e["action"] for e in events if e.get("status") == "prediction")
        cmds = [json.loads(x) for f in (self.store / "captures").glob("*/events.jsonl")
                for x in f.read_text().splitlines() if '"type":"cmd"' in x]
        drive = [c for c in cmds if c.get("action") != "STOP" or c.get("source") != "human"]
        source = (self.host / "donkey_shadow.py").read_text()
        if summary.get("status") != "summary" or not summary.get("predictions") or summary.get("stream_stalled_at_end") \
                or summary.get("stalls") != summary.get("recoveries"):
            raise Fail("shadow_summary_not_clean")
        if after["moves"] or drive or after["counts"].get("STOP", 0) != before["counts"].get("STOP", 0) \
                or "POST" in source:
            raise Fail("shadow_produced_drive_output")
        self.shadow_log = log
        return dict(job=job[:12], predictions=summary["predictions"], actions=dict(actions),
                    stalls=summary["stalls"], recoveries=summary["recoveries"],
                    inference_p95_ms=summary["inference_p95_ms"], frame_age_p95_ms=summary["frame_age_upper_p95_ms"],
                    gate_280ms="held" if (summary["frame_age_upper_p95_ms"] or 999) < 280 else "exceeded",
                    drive_cmds=len(drive), moves_received=after["moves"], console="loopback_get_only")

    def s_approve_rollback(self):
        job = self.jobs["gen1"]
        bundle = self.store / "state" / "shadow-ready" / job
        initial = json.loads(self.queue("shadow-review-status").stdout.strip().splitlines()[-1])
        approved = json.loads(self.queue("approve-shadow", bundle, "--log", self.shadow_log).stdout.strip().splitlines()[-1])
        status = json.loads(self.queue("shadow-review-status").stdout.strip().splitlines()[-1])
        rolled = json.loads(self.queue("rollback-shadow").stdout.strip().splitlines()[-1])
        final = json.loads(self.queue("shadow-review-status").stdout.strip().splitlines()[-1])
        if initial.get("job") is not None or approved.get("job") != job or approved.get("operation") != "approve" \
                or status.get("job") != job:
            raise Fail("approve_not_recorded")
        if rolled.get("job") != initial.get("job") or rolled.get("operation") != "rollback" or final != rolled:
            raise Fail("rollback_not_to_previous")
        return dict(approved=job[:12], approve_seq=approved["seq"], evidence_log=approved["evidence"]["log_sha256"][:12],
                    rolled_back_to=rolled["job"] or "none(previous_state)", rollback_seq=rolled["seq"],
                    commands="approve-shadow,shadow-review-status,rollback-shadow", drive_approval_file="not_written")

    # ------------------------------------------------------------ the whole run

    def versions_block(self):
        T = self.T
        try:
            commit = subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True,
                                    timeout=10).stdout.strip() or "unknown"
            dirty = bool(subprocess.run(["git", "-C", str(REPO), "status", "--porcelain", "--untracked-files=no"],
                                        capture_output=True, text=True, timeout=20).stdout.strip())
        except OSError:
            commit, dirty = "unknown", None
        lock = self.read_pin(T.LOCK_MEMBER)
        patch = self.read_pin(T.PATCH_MEMBER).replace(b"\r\n", b"\n")
        self.versions.update(deckai_commit=commit, deckai_dirty=dirty, tinyrover_commit=T.COMMIT,
                             patch_sha256=sha256(patch), lock_sha256=sha256(lock),
                             lock_canon_sha256=sha256(T.canon(json.loads(lock))),
                             harness_python=sys.version.split()[0])

    def main(self):
        self.prepare()
        self.raw("TinyRover data chain VM harness", f"work={self.work}\nwheels_cache={self.cache}")
        self.versions_block()
        try:
            self.step("provision", self.provision)
            self.step("watcher_start", self.watcher_start, needs=("provision",))
            self.step("recording", self.s_recording, needs=("watcher_start",))
            self.step("labelling", self.s_labelling, needs=("recording",))
            self.step("watcher", self.s_watcher, needs=("labelling",))
            self.step("generation2", self.s_generation2, needs=("watcher",))
            self.step("route_eval", self.s_route_eval, needs=("generation2",))
            self.step("tie", self.s_tie, needs=("generation2",))
            self.step("capture_context", self.s_capture_context, needs=("generation2",))
            self.step("shadow", self.s_shadow, needs=("watcher",))
            self.step("approve_rollback", self.s_approve_rollback, needs=("shadow",))
        finally:
            self.shutdown()
        return self.finish_summary()

    def shutdown(self):
        if self.car and self.car.poll() is None:
            try:
                self.car_cmd(op="quit")
                self.car.wait(timeout=10)
            except (OSError, subprocess.TimeoutExpired, ValueError):
                stop_process(self.car)
        self.station_stop()
        self.watcher_stop()
        for name in ("station.out", "watch.out", "watch.err", "car.out", "car.err", "shadow.err"):
            path = self.logs / name
            if path.is_file():
                self.raw(f"raw {name}", path.read_text(encoding="utf-8", errors="replace"))

    def finish_summary(self):
        def size(path):
            return sum(p.lstat().st_size for p in path.rglob("*") if p.is_file() and not p.is_symlink()) \
                if path.exists() else 0
        ok = bool(self.steps) and all(s["rc"] == 0 for s in self.steps.values())
        summary = dict(schema=1, result="PASS" if ok else "FAIL", versions=self.versions,
                       steps={k: v for k, v in self.steps.items()},
                       watch_mode=self.watch_mode, isolation=self.isolation,
                       data="synthetic_only", drive="none (station --no-remote-drive; MOVE refused)",
                       footprint_bytes=dict(work=size(self.work), wheels_cache=size(self.cache)),
                       elapsed_s=round(time.time() - self.started, 1))
        text = self.scrub(json.dumps(summary, indent=1, sort_keys=True, default=str))
        (self.work / "datachain-summary.json").write_text(text + "\n")
        line = (f"DATACHAIN result={summary['result']} steps={sum(s['rc'] == 0 for s in self.steps.values())}/"
                f"{len(self.steps)} footprint_mib={(summary['footprint_bytes']['work'] + summary['footprint_bytes']['wheels_cache']) >> 20}"
                f" elapsed_s={summary['elapsed_s']}")
        print(line, flush=True)
        self.raw("result", line)
        return 0 if ok else 1


def stop_process(process):
    try:
        if hasattr(os, "killpg"):
            os.killpg(process.pid, signal.SIGTERM)
        else:
            process.terminate()
        process.wait(timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        try:
            os.killpg(process.pid, signal.SIGKILL) if hasattr(os, "killpg") else process.kill()
        except OSError:
            pass
        process.wait()


def guard_work(work):
    """The work dir is ours only: new, empty, or marked by an earlier run. Never the Deck's real store."""
    resolved = work.resolve()
    if str(resolved).startswith("/var/lib/deckai") or resolved in (Path.home().resolve(), Path("/")):
        raise SystemExit(f"refusing --work {resolved}: not a test-only directory")
    if resolved.exists() and any(resolved.iterdir()) and not (resolved / MARKER).is_file():
        raise SystemExit(f"refusing --work {resolved}: not empty and not made by this harness")
    resolved.mkdir(mode=0o700, parents=True, exist_ok=True)
    (resolved / MARKER).write_text("tinyrover data chain VM test root; synthetic data only\n")
    return resolved


def clean(work):
    for path in [work, *work.rglob("*")]:
        try:
            if not path.is_symlink():
                path.chmod(0o700 if path.is_dir() else 0o600)
        except OSError:
            pass
    shutil.rmtree(work)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--car"]:
        return car_main(argv[1:])
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--work", type=Path, required=True, help="test root (made by this harness)")
    p.add_argument("--wheels-cache", type=Path, required=True, help="verified wheel cache, reused across runs")
    p.add_argument("--clean", action="store_true", help="remove <work> (venv included) first; the cache stays")
    p.add_argument("--clean-only", action="store_true", help="remove <work> and exit")
    a = p.parse_args(argv)
    work = guard_work(a.work)
    if a.clean or a.clean_only:
        clean(work)
        if a.clean_only:
            print(f"DATACHAIN cleaned work={work}")
            return 0
        work = guard_work(a.work)
    cache = a.wheels_cache.resolve()
    if cache == work or work in cache.parents:
        raise SystemExit("--wheels-cache must be outside --work (--clean removes --work)")
    return Harness(work, cache).main()


if __name__ == "__main__":
    raise SystemExit(main())
