"""A rover moves between two real console programs and always ends with one that works. Loopback only.

The rover here is small, but its decisions are the firmware's own HostPolicy.h and OtaPolicy.h."""
import asyncio
import ctypes
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer

import test_mac_controls as fixture
from test_mac_controls import Watch, station

FIRMWARE = Path(__file__).resolve().parents[1] / "firmware/cores3/TinyRover"
SHIM = """#include "%s/HostPolicy.h"
#include "%s/OtaPolicy.h"
static hostSwitch::Record r; static trUpdate::Health h;
extern "C" {
int boot(unsigned first){h={};return hostSwitch::boot(r,first).trial;}
int ask(unsigned ip){return hostSwitch::ask(r,ip);}
int lost(unsigned ms){return hostSwitch::lost(r,ms);}
void proved(){hostSwitch::proved(r);}
unsigned active(){return r.active;} unsigned other(){return r.other;} unsigned trying(){return r.trying;}
void ack(unsigned now,unsigned tag,unsigned seq){h.ack(now,tag,seq);}
int decide(unsigned elapsed,unsigned now,unsigned tag){return trUpdate::decide(elapsed,h.ready(now,tag,true));}
}"""
MAC, DECK, NOBODY = 0x0A000080, 0x0A00000B, 0x0A000063
WAIT, ACCEPT, ROLLBACK = 0, 1, 2
text = lambda ip: ".".join(str(ip >> n & 255) for n in (24, 16, 8, 0))


class Rover:
    def __init__(self, folder, urls, jpeg):
        source, lib = Path(folder) / "p.cpp", Path(folder) / "p.so"
        source.write_text(SHIM % (FIRMWARE, FIRMWARE))
        subprocess.run([os.environ.get("CXX", "c++"), "-std=c++17", "-shared", "-fPIC", str(source), "-o", str(lib)], check=True)
        self.p, self.urls, self.jpeg = ctypes.CDLL(str(lib)), urls, jpeg
        for name in ("active", "other", "trying"):
            getattr(self.p, name).restype = ctypes.c_uint
        self.key, self.session, self.skip, self.starts, self.locked = b"fixture-only", 0, 0, [], False

    now = staticmethod(lambda: int(time.monotonic() * 1000) & 0xffffffff)

    async def live(self):
        async with aiohttp.ClientSession() as self.http:
            while True:
                self.trial = bool(self.p.boot(MAC))
                self.locked, self.began, self.skip = self.trial, self.now(), 0
                self.host = self.p.trying() if self.trial else self.p.active()
                self.starts.append((self.host, self.trial))
                self.again = asyncio.Event()
                jobs = [asyncio.create_task(j) for j in (self.connect(), self.judge())]
                await self.again.wait()
                for j in jobs:
                    j.cancel()
                await asyncio.gather(*jobs, return_exceptions=True)
                await asyncio.sleep(.1)

    async def judge(self):
        while True:
            await asyncio.sleep(.05)
            if self.trial:
                state = self.p.decide(self.now() - self.began + self.skip, self.now(), self.session)
                if state == ACCEPT:
                    self.p.proved()
                if state != WAIT:
                    return self.again.set()

    async def connect(self):
        while True:
            self.session += 1
            url = self.urls.get(self.host)
            try:
                if url:
                    await self.talk(url)
            except (aiohttp.ClientError, ConnectionError, RuntimeError):
                pass
            await asyncio.sleep(.2)

    async def talk(self, url):
        async with self.http.ws_connect(url + "/rover") as ws:
            say = lambda peer, pic=b"", **m: peer.send_bytes(station.sign(self.key, json.dumps(
                dict(m, epoch="0123456789ABCDEF", session=self.session)).encode() + b"\n" + pic))
            await say(ws, type="hello", device="SIM", v=1, video_hint=1, video_channel=1, roam=2,
                      other=text(self.p.other()), **({"trial": 1} if self.trial else {}))
            pictures = None
            try:
                async for m in ws:
                    if m.type != aiohttp.WSMsgType.BINARY or station.sign(self.key, m.data[32:]) != m.data:
                        break
                    _, serial, op, seq, key, _, a, b = m.data[32:].decode().split()
                    if op == "HB":
                        pictures = pictures or asyncio.create_task(self.pictures(url, say))
                        if self.trial and int(seq):
                            self.p.ack(self.now(), self.session, int(seq))
                        await say(ws, type="ack", serial=int(serial), result="hb", seq=0, rx_us=1,
                                  pad=dict(mode="WEB_BENCH", active="STOP", arm=7, imu_ok=1, hit=0, tilt=0,
                                           locked=int(self.locked), ms=self.now()))
                    elif op == "HOST":
                        yes = not self.locked and self.p.ask(int(a))
                        await say(ws, type="ack", serial=int(serial), result="accepted" if yes else "invalid", seq=int(seq), rx_us=1, id=1)
                        if yes:
                            self.again.set()
            finally:
                if pictures:
                    pictures.cancel()

    async def pictures(self, url, say):
        async with self.http.ws_connect(url + "/video") as ws:
            for seq in range(1, 100000):
                await say(ws, self.jpeg, type="frame", seq=seq, capture_us=seq * 60000, arm=7, mode="WEB_BENCH", active="STOP",
                          id=3, imu_ok=1, hit=0, tilt=0, front=[800, seq * 60], rear=[800, seq * 60], sonar=[-1, 0], ms=seq * 60,
                          imu=[[seq * 60, 0, 0, 1, 0, 0, 0]], why="", start=65, end=260, battery=[42, 3900], charging=1, vbus=1)
                await asyncio.sleep(.15)


class HostSwitch(unittest.IsolatedAsyncioTestCase):
    async def console(self, name, key=b"fixture-only"):
        root = Path(self.tmp.name) / name
        s = Watch(SimpleNamespace(data=root, group="sim", split="bench", models=root / "inactive", shadow=None, teacher=None,
                                  manual_bench=True, allow_drive=False, manual_hold=False, no_remote_drive=False), key)
        s.timing = lambda m, now: dict(fresh="fresh", age_upper_ns=1000000)
        app = web.Application()
        app.router.add_get("/rover", s.accept)
        app.router.add_get("/video", s.accept_video)
        server = TestServer(app)
        await server.start_server()
        self.addAsyncCleanup(server.close)
        watch = asyncio.create_task(s.watchdog())
        self.addCleanup(watch.cancel)
        return s, str(server.make_url("")).rstrip("/")

    async def asyncSetUp(self):
        import io
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        image = io.BytesIO()
        fixture.Image.new("RGB", (320, 240), (20, 80, 190)).save(image, "JPEG")
        self.mac, mac = await self.console("mac")
        self.deck, deck = await self.console("deck")
        self.rover = Rover(self.tmp.name, {MAC: mac, DECK: deck}, image.getvalue())
        life = asyncio.create_task(self.rover.live())
        self.addCleanup(life.cancel)
        await self.home(self.mac)

    async def until(self, true, seconds):
        for _ in range(int(seconds * 50)):
            if true():
                return
            await asyncio.sleep(.02)
        self.fail(f"starts {self.rover.starts}")

    async def home(self, s, seconds=4):
        """This console has the rover, standing and free to drive."""
        await self.until(lambda: s.ws and s.last.get("locked") == 0 and not s.hello.get("trial")
                         and not s.blocked(station.clock(), sight=True), seconds)

    async def move(self, s, ip):
        self.assertIsNone(await s.move(text(ip), station.clock()))

    async def test_there_and_back(self):
        await self.move(self.mac, DECK)
        await self.until(lambda: self.deck.last.get("locked") == 1, 4)
        self.assertEqual(self.deck.blocked(station.clock(), sight=True), "locked")      # no driving on trial
        await self.home(self.deck, 14)
        self.assertEqual(self.deck.hello["other"], text(MAC))
        self.assertIsNone(self.mac.ws)
        await self.move(self.deck, MAC)
        await self.home(self.mac, 14)
        self.assertEqual(self.rover.starts, [(MAC, False), (DECK, True), (DECK, False), (MAC, True), (MAC, False)])

    async def fails(self, ip):
        await self.move(self.mac, ip)
        await self.until(lambda: self.rover.starts[-1] == (ip, True), 2)
        await asyncio.sleep(7)                                  # longer than a good host needs
        self.assertEqual(self.rover.starts[-1], (ip, True))
        self.rover.skip = 60000                                 # the rest of its minute
        await self.home(self.mac)

    async def test_nobody_there(self):
        await self.fails(NOBODY)

    async def test_a_computer_with_another_key(self):
        self.stranger, self.rover.urls[NOBODY] = await self.console("stranger", b"another")
        await self.fails(NOBODY)

    async def test_the_new_computer_dies_during_the_trial(self):
        await self.move(self.mac, DECK)
        await self.until(lambda: self.deck.ws and self.deck.frames, 4)
        await asyncio.sleep(2)
        del self.rover.urls[DECK]
        await self.deck.ws.close()
        await asyncio.sleep(5)
        self.rover.skip = 60000
        await self.home(self.mac)

    async def test_power_cut_during_the_trial(self):
        await self.move(self.mac, DECK)
        await self.until(lambda: self.deck.ws, 4)
        self.rover.again.set()
        await self.home(self.mac)
        self.assertEqual(self.rover.p.trying(), 0)


if __name__ == "__main__":
    unittest.main()
