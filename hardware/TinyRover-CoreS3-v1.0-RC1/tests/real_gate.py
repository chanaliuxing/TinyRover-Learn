"""The firmware's own Gate.h behind a simulated control link. Loopback only."""
import asyncio
import ctypes
import os
import json
import subprocess
import time
from pathlib import Path

GATE = Path(__file__).resolve().parents[1] / "firmware/cores3/TinyRover/Gate.h"
SHIM = """#include "%s"
#define TR_ROAM_TEST
#define TR_ROAM_PROFILE 1U
inline void loadRoamProfile(Roam::Settings&) {}
#include "RoamWire.h"
static Gate g; static Data d;
extern "C" {
void setup(unsigned arm){g=Gate();g.arm=arm;d.ok=true;d.az=1;}
void beat(unsigned t){g.beat(t);}
void tick(unsigned t){d.imuAt=t;g.tick(t,d);}
const char* hold(unsigned k,unsigned s,const char*a,unsigned t){return g.holdWeb(k,s,actionOf(a),t,d);}
const char* step(unsigned k,unsigned s,const char*a,unsigned ms,unsigned seen,unsigned t){return g.stepWeb(k,s,actionOf(a),ms,seen,t,d);}
const char* roam(unsigned k,unsigned s,unsigned ms,unsigned seen,unsigned t,const char*a){
return roamCommand(g,d,t,k,s,a,ms,seen,7);}
const char* telemetry(){static char buf[1280];auto n=appendRoam(buf,sizeof(buf),g);buf[n]=0;return buf;}
const char* roam_why(){return g.roamWhy;}
void range(int f,int r,unsigned t){d.front=Distance(f,t);d.rear=Distance(r,t);d.frontStatus=f>0?0:7;d.rearStatus=r>0?11:6;}
const char* rel(unsigned k,unsigned s,unsigned t){return g.releaseWeb(k,s,t);}
void halt(unsigned t){g.stop(t,"stop");}
const char* active(){return acts[g.moving];} const char* mode(){return names[g.mode];}
const char* why(){return g.why;} unsigned arm(){return g.arm;} unsigned number(){return g.number;}
}"""


def build(folder):
    src, lib = Path(folder) / "gate.cpp", Path(folder) / "gate.so"
    src.write_text(SHIM % GATE)
    subprocess.run([os.environ.get("CXX", "c++"), "-std=c++17", "-I", str(GATE.parent), "-shared", "-fPIC", str(src), "-o", str(lib)], check=True)
    return lib


def load(folder):
    return bind(build(folder))


def bind(lib):
    g = ctypes.CDLL(str(lib))
    for name in ("hold", "step", "rel", "active", "mode", "why", "roam", "roam_why", "telemetry"):
        getattr(g, name).restype = ctypes.c_char_p
    return g


class RealRover:
    """In-order control link. Every `every`-th packet is lost and repaired, as TCP
    does, one round trip after three later packets arrive."""

    def __init__(self, fixture, one_way=.02, every=0):
        self.t, self.one_way, self.every = fixture, one_way, every
        self.g = load(fixture.tmp.name)
        self.g.setup(7)
        self.count = self.losses = 0
        self.ops = {}
        self.commands = []
        self.dead = False
        self.queue = asyncio.Queue()
        self.stops = []          # (action, reason, ms since last HOLD reached the Gate, monotonic s)
        self.last_hold = 0

    ms = staticmethod(lambda: int(time.monotonic() * 1000) & 0xffffffff)

    async def receive(self):
        held, later = [], 0
        while True:
            raw = await self.t.ws.receive_bytes()
            due = time.monotonic() + self.one_way
            cmd = raw[32:].decode().split()
            self.count += 1
            if held or self.dead:
                held.append(cmd)
                later += 1
                if later >= 3 and not self.dead:
                    for x in held:
                        self.queue.put_nowait((due + 2 * self.one_way, x))
                    held, later = [], 0
            elif self.every and self.count % self.every == 0:
                self.losses += 1
                held, later = [cmd], 0
            else:
                self.queue.put_nowait((due, cmd))

    async def apply(self):
        while True:
            due, cmd = await self.queue.get()
            await asyncio.sleep(max(0, due - time.monotonic()))
            _, serial, op, seq, key, action = cmd[:6]
            now, rx = self.ms(), int(time.monotonic() * 1e6)
            self.ops[op] = self.ops.get(op, 0) + 1
            if op == "HB":
                self.g.beat(now)
                extra = {}
                raw = self.g.telemetry()
                if raw:
                    extra = json.loads(b"{" + raw[1:] + b"}")
                    extra.update(getattr(self.t, "ranges", {}))
                await self.t.pad_ack(cmd, arm=self.g.arm(), mode=self.g.mode().decode(),
                                     active=self.g.active().decode(), ms=now, **extra)
                continue
            if op == "HOLD":
                result = self.g.hold(int(key), int(seq), action.encode(), now)
                self.last_hold = now
            elif op == "STEP":
                result = self.g.step(int(key), int(seq), action.encode(), int(cmd[6]), int(cmd[7]), now)
            elif op == "ROAM":
                self.commands.append((action,int(cmd[6])))
                result = self.g.roam(int(key), int(seq), int(cmd[6]), int(cmd[7]), now, action.encode())
            elif op == "REL":
                result = self.g.rel(int(key), int(seq), now)
            else:
                self.g.halt(now)
                result = b"stop"
            await self.t.emit(type="ack", serial=int(serial), seq=int(seq), id=self.g.number(),
                              rx_us=rx, result=result.decode())

    async def safety(self):
        moving = b"STOP"
        while True:
            now = self.ms()
            self.g.tick(now)
            active = self.g.active()
            if moving != b"STOP" and active == b"STOP":
                self.stops.append((moving.decode(), self.g.why().decode(), now - self.last_hold, time.monotonic()))
            moving = active
            await asyncio.sleep(.003)
