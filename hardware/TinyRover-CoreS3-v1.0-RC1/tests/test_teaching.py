"""Only signed loopback fixture streams. The UI writes the same events the Deck indexes."""
import asyncio
import io
import json
import os
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import skipUnless

from PIL import Image
from test_mac_controls import DriveFixture, station
import experience
import tidy


class Teach(DriveFixture):
    dual, hello_extra = True, dict(roam=1, step=300)
    tab = 'aabbcc00'

    async def emit(self, pic=b'', **row):
        if row['type'] == 'hello':
            row['device'] = 'Rover-fixture'
        await super().emit(pic, **row)

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.s.lab = None
        self.ops = []
        self.mute, self.front = False, 900
        self.arm, self.action, self.mode = 7, 'STOP', 'WEB_BENCH'
        self.start = self.end = self.run_at = self.motion_id = 0
        image = io.BytesIO()
        Image.linear_gradient("L").resize((320, 240)).convert("RGB").save(image, "JPEG")
        self.jpeg = image.getvalue()
        self.jobs = [asyncio.create_task(job()) for job in (self.device, self.sensor, self.s.watchdog)]
        self.closed = asyncio.Event()
        run = self.s.run
        close = run.close

        def finished(complete):
            close(complete)
            self.closed.set()

        run.close = finished
        self.addAsyncCleanup(self.close_stream)
        await self.wait_pad('ready')

    async def close_stream(self):
        # A WebSocket close can return before the server has fsynced the run.
        # Wait for Run.close itself, even when no floor marker will be written.
        for job in self.jobs:
            job.cancel()
        await asyncio.gather(*self.jobs, return_exceptions=True)
        await self.video.close()
        await self.ws.close()
        await asyncio.wait_for(self.closed.wait(), 3)
        await asyncio.gather(*tuple(self.s.saving))

    @staticmethod
    def ms():
        return (station.clock() // 1_000_000) & 0xffffffff

    async def device(self):
        while True:
            cmd = (await self.ws.receive_bytes())[32:].decode().split()
            _, serial, op, seq, _, action = cmd[:6]
            now = self.ms()
            if op == 'HB':
                await self.pad_ack(cmd, arm=self.arm, mode=self.mode, active=self.action, ms=now)
                continue
            self.ops.append(op)
            if op == 'ROAM':
                self.action, self.mode, self.run_at = 'F', 'ROAM', now
                result = 'roaming'
            elif op == 'HOLD':
                result = 'holding' if self.action != 'STOP' else 'accepted'
                if result == 'accepted':
                    self.motion_id += 1  # Gate assigns a new id on beginHold, including after STOP
                    self.start = now
                self.action = action
            else:
                self.end = now
                self.action, self.mode = 'STOP', 'WEB_BENCH'
                result = 'stop' if op == 'STOP' else 'released'
                if op == 'STOP':
                    self.arm += 1
                    if self.mute:
                        continue
            await self.emit(type='ack', serial=int(serial), seq=int(seq), id=self.motion_id, rx_us=now*1000, result=result)

    async def sensor(self):
        while True:
            self.seq += 1
            now = self.ms()
            await self.emit(self.jpeg, type='frame', seq=self.seq, mode=self.mode, active=self.action,
                            arm=self.arm, ms=now, capture_us=now*1000, id=self.motion_id, start=self.start, end=self.end,
                            imu_ok=1, hit=0, tilt=0, vbus=0, why='released', front=[self.front, now],
                            rear=[900, now], sonar=[-1, 0], front_status=0, rear_status=11, imu=[],
                            battery=[70, 3890], roam=dict(run=int(self.mode=='ROAM'), at=self.run_at, legs=[]))
            await asyncio.sleep(.035)

    async def pad(self):
        async with self.client.get('/pad?tab='+self.tab) as reply:
            return reply.headers

    async def wait_pad(self, stage):
        """Poll only the page status. A control request is never retried."""
        async with asyncio.timeout(2):
            while True:
                h = await self.pad()
                frame = self.s.frames[-1]
                if stage == 'ready':
                    # Wait for both simulated streams to replace the inherited
                    # USB image and bootstrap pad (which has no device clock).
                    if (h['X-Drive'] == h['X-Roam'] == 'ready' and frame.get('vbus') == 0
                            and 'ms' in self.s.last):
                        return h
                elif stage == 'run':
                    if h['X-Roam'] == 'run' and frame['mode'] == 'ROAM' and frame['roam']['run']:
                        return h
                elif h['X-Teaching'] == stage and h['X-Drive'] == 'ready':
                    return h
                await asyncio.sleep(.03)

    async def lesson(self, op, **extra):
        return await self.post(op, **dict(dict(token=str(uuid.uuid4()), tab=self.tab, arm=self.arm, floor='1',
                                              place='B', scene='chair', ms='120000'), **extra))

    async def verify(self, kind):
        folder = self.s.run.d
        self.assertTrue((folder/'TEACHING').exists())
        self.assertEqual(tidy.delete(folder.parent, []), (0, 0))
        self.assertTrue(all(k in ('labelled', 'unknown') for k in tidy.sorted_out(folder)))
        await self.close_stream()
        self.assertTrue((folder/'EXPERIENCE_CLOSED').is_file())
        self.assertFalse((folder/'DONE').exists())
        counts = experience.collect(folder.parent, folder.parent.parent/'index')
        given = [json.loads(line) for line in (folder/'events.jsonl').read_text().splitlines()]
        self.assertEqual(counts[kind], 1, (counts, self.ops, [(e['type'],e.get('why'),e.get('result')) for e in given if e['type'] not in ('pad_status','frame')]))

    async def test_real_requests_write_confirmed_takeover(self):
        self.assertEqual(await self.lesson('roam', on='1'), 200, self.refused)
        await self.wait_pad('run')
        self.assertEqual(await self.lesson('takeover'), 202, self.refused)
        self.assertEqual(await self.lesson('begin'), 409)
        h = await self.wait_pad('takeover')
        self.assertEqual(h['X-Teaching'], 'takeover')
        self.assertEqual(self.ops[-1], 'STOP')
        self.assertFalse(self.s.nonstop or self.s.roam)
        token = str(uuid.uuid4())
        how = dict(token=token, lesson=h['X-Lesson'])
        await asyncio.sleep(.1)
        self.assertEqual(await self.lesson('begin', **dict(how, tab='12345678')), 409)
        self.assertEqual(await self.lesson('begin', **how), 200)
        for _ in range(4):
            self.assertEqual(await self.lesson('hold', **how), 200)
            await asyncio.sleep(.035)
        self.assertEqual(await self.lesson('release', **how), 200)
        await asyncio.sleep(.14)
        self.assertEqual(await self.lesson('finish_teaching'), 200)
        self.assertEqual(await self.lesson('hold', **how), 409)
        self.assertEqual(await self.lesson('begin', lesson=how['lesson']), 409)
        self.assertIsNone(self.s.floor)
        await asyncio.sleep(.12)
        self.assertEqual(self.ops[-1], 'STOP')
        await self.verify('takeover')

    async def test_ack_missing_and_leave_cannot_drive(self):
        self.assertEqual(await self.lesson('demo', floor='0'), 409)
        self.mute = True
        self.assertEqual(await self.lesson('demo'), 202)
        await asyncio.sleep(.35)
        self.assertEqual((await self.pad())['X-Teaching'], 'waiting')
        self.assertEqual(await self.lesson('begin'), 409)
        self.assertEqual(await self.lesson('leave'), 200)
        self.assertIsNone(self.s.teaching)
        self.assertNotIn('HOLD', self.ops)

    async def test_teaching_range_protection(self):
        self.assertEqual(await self.lesson('demo'), 202, self.refused)
        h = await self.wait_pad('demo')
        self.assertEqual(h['X-Teaching'], 'demo')
        how = dict(token=str(uuid.uuid4()), lesson=h['X-Lesson'])
        self.assertEqual(await self.lesson('begin', **how), 200)
        self.assertEqual(await self.lesson('hold', **how), 200)
        self.front = 300
        await asyncio.sleep(.09)
        self.assertIsNone(self.s.bench_hold)
        self.assertEqual(self.ops[-1], 'REL')
        self.assertEqual(await self.lesson('begin', lesson=h['X-Lesson']), 409)

    async def test_failed_home_start_does_not_leave_a_location(self):
        self.s.home_seen = station.clock()
        q = dict(floor='1', place='A', scene='room', session='9', arm='7', token=str(uuid.uuid4()),
                 stamp=str(station.clock()))
        self.s.frames[-1]['battery'] = [1]
        self.assertEqual(await self.s.drive_from_home(SimpleNamespace(query=q), station.clock()), 'low_battery')
        self.assertIsNone(self.s.floor)
        self.assertNotIn('ROAM', self.ops)

    @skipUnless(os.getenv('TEACH_BROWSER'), 'set TEACH_BROWSER to Python with Playwright')
    async def test_browser(self):
        assert self.client.port not in (18788, 8787, 8765)
        process = await asyncio.create_subprocess_exec(os.environ['TEACH_BROWSER'], '-B',
            str(Path(__file__).with_name('teaching_browser.py')), str(self.client.make_url('/')))
        self.assertEqual(await process.wait(), 0)
        await self.verify('demo')
