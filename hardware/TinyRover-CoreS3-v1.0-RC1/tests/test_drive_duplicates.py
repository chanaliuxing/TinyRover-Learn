"""Generated RGB and simulated clock only. No live recordings or vehicle connection."""
import asyncio
import io
import json
from unittest import mock
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from PIL import Image, ImageDraw

import drive_duplicates as D
import inspect_run
import mac_preview
import test_mac_controls as fixture


def image(change=0):
    out = io.BytesIO()
    im = Image.new("RGB", (320, 240), (115 + change, 115 + change, 115 + change))
    draw = ImageDraw.Draw(im)
    for i in range(0, 320, 32):
        draw.rectangle((i, 80, i + 15, 159), fill=(68, 75, 83))
    if change == 2:
        draw.rectangle((140, 162, 144, 200), fill=(0, 0, 0))
    im.save(out, 'JPEG')
    return out.getvalue()


def frame(seq):
    ms = seq * 80
    return dict(type='frame', seq=seq, mode='ROAM', arm=7, id=18, active='F', ms=ms, why='roam',
                fresh='fresh', gap=0, hit=0, tilt=0, hit_ms=0, tilt_ms=0, lean=0, imu_ok=1, imu_drop=0,
                front=[912, ms], rear=[891, ms], sonar=[-1, 0], front_status=0, rear_status=11, vbus=0,
                roam=dict(run=12, at=50, phase=1, steer=0, stuck=0, tight=0, why='', bumps=0, touch=0,
                          eye=[ms, 1300, 1550, 1200], legs=[[1, 1, 0, 50, 0, 0, 0]]))


class Capture(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        args = SimpleNamespace(models=self.d, shadow=None, manual_bench=True)
        self.s = mac_preview.Watch(args, b'fixture')
        self.rows = []
        self.s.ws, self.s.hello = object(), {}
        self.s.run = SimpleNamespace(d=self.d, split='bench', log=self.rows.append, pending_restore=[])
        self.s.floor = dict(floor=True, place='A', scene='room')
        self.s.roam = SimpleNamespace(arm=7, gesture=12, owner=self.s.ws, running=True, pick=0)
        self.s.tool_at = 0
        self.rgb = [image(i) for i in range(3)]
        self.seq = self.full = 0

    async def add(self, color=0, **patch):
        self.seq += 1
        m = frame(self.seq)
        m.update(patch)
        pic = self.rgb[color]
        now = 10 * D.S + m['ms'] * 1_000_000
        m['sha256'] = await self.s.record_video(self.s.run, m, pic, True, now)
        self.full += len(pic)
        self.rows.append(m)
        return m

    async def finish(self):
        self.s.save_drive(self.s.driving.protect(40 * D.S))
        await asyncio.gather(*self.s.saving)
        metrics = inspect_run.storage(self.d, self.rows)
        files = list(self.d.glob('*.jpg'))
        self.assertEqual(metrics['hash_mismatches'], 0)
        self.assertEqual(metrics['drive_duplicates_not_kept'], self.seq - len(files))
        return len(files), sum(p.stat().st_size for p in files)

    async def test_similar_sparse_eyes(self):
        await self.check_similar(4)

    async def test_similar_every_picture_judged(self):
        await self.check_similar(1)

    async def check_similar(self, interval):
        self.assertNotEqual(self.rgb[0], self.rgb[1])
        for n in range(240):
            r = frame(n + 1)['roam']
            r['eye'][0] -= n % interval * 80
            await self.add(n % 2, roam=r)
            if n % interval == 0:
                self.s.write(dict(type='roam_eye', seq=n + 1, free=[1.3, 1.55, 1.2]))
        self.assertEqual(sum(m['type'] == 'roam_eye' for m in self.rows), 240 // interval)
        count, size = await self.finish()
        self.assertGreaterEqual(count, 120)
        self.assertLess(size, .7 * self.full)
        print('Eye interval', interval, 'similar, including final restore:', self.seq, self.full, '->', count, size)
        for m in self.rows:
            if m.get('drive_duplicate'):
                self.assertEqual(m['duplicate_of'], m['seq'] - 1)
                self.assertTrue((self.d / f"{m['duplicate_of']}.jpg").is_file())

    async def test_small_obstacle_and_teaching(self):
        for n in range(120):
            await self.add(2 * (n % 2))
        self.s.teaching = object()
        for _ in range(120):
            await self.add()
        self.assertEqual(await self.finish(), (240, self.full))
        print('small obstacle + teaching:', self.seq, self.full, '->', self.seq, self.full)

    async def test_edges_and_preceding_seconds(self):
        for _ in range(60):
            await self.add()
        self.assertTrue(self.s.driving.pending)
        for _ in range(10):
            await self.add(active='B')
        await asyncio.gather(*self.s.saving)
        self.assertTrue(all((self.d / f'{n}.jpg').exists() for n in range(56, 67)))
        self.assertTrue(self.s.driving.pending)
        await self.add(active='B', rear=[203, 71 * 80])
        for _ in range(12):
            self.assertNotIn('held', await self.add(active='B'))
        await asyncio.gather(*self.s.saving)
        self.assertTrue(all((self.d / f'{n}.jpg').exists() for n in range(10, 84)))
        self.assertFalse(self.s.driving.pending)
        for _ in range(24):
            await self.add(active='B')
        self.assertTrue(self.s.driving.pending)
        self.s.write(dict(type='pad_status', mode='ROAM', imu_ok=1, active='B', hit=1))
        await asyncio.gather(*self.s.saving)
        self.assertFalse(self.s.driving.pending)
        self.assertEqual(await self.finish(), (self.seq, self.full))

    async def test_change_of_side_preserves_look_and_context(self):
        for _ in range(30):
            await self.add()
        self.assertTrue(self.s.driving.pending)
        r = frame(31)['roam']
        r['eye'] = [23 * 80, 1800, 800, 890]
        self.assertNotIn('held', await self.add(roam=r))
        await asyncio.gather(*self.s.saving)
        self.assertTrue(all((self.d / f'{n}.jpg').exists() for n in range(20, 32)))

    async def test_protected(self):
        for field, value in [('floor', None), ('floor', dict(floor=True, place='A', scene='chair')),
                             ('hello', dict(trial=1)), ('bench_hold', True), ('teaching', True),
                             ('lab', SimpleNamespace(run=True)), ('capture_context', dict(purpose='demo')),
                             ('tool_at', 10 * D.S), ('roam', None)]:
            old = getattr(self.s, field)
            setattr(self.s, field, value)
            self.assertFalse(self.s.ordinary_drive(self.s.run, frame(1), 11 * D.S), field)
            setattr(self.s, field, old)
        for patch in (dict(vbus=1), dict(mode='WEB_BENCH'), dict(lean=1), dict(gap=1), dict(tilt=1),
                      dict(imu_drop=2), dict(fresh='expired'), dict(front_status=-1), dict(front=[351, 0])):
            self.assertFalse(D.ordinary(dict(frame(4), **patch)))
        (self.d / 'kinds.json').write_text('{"exam":true}')
        for _ in range(40):
            self.assertNotIn('held', await self.add())
        self.assertEqual(await self.finish(), (40, self.full))

    def test_full_buffer_keeps_incoming_picture(self):
        d = self.s.driving
        for seq in range(1, 2 * D.LIMIT + 3):
            ref = d.record(seq, seq, self.d / f'{seq}.jpg', self.rgb[0], object(), True)
        self.assertEqual(len(d.pending), D.LIMIT)
        self.assertIsNone(ref)
        self.assertEqual(len(d.protect(5 * D.S)), D.LIMIT)

    async def test_stop_before_receipt_and_flush_on_close(self):
        run = self.s.run = mac_preview.station.Run(self.d, dict(epoch='1234', session=4), 'bench', 'test')
        run.fp = mock.Mock(wraps=run.fp)
        self.s.ws = SimpleNamespace(closed=False, send_bytes=mock.AsyncMock())
        self.s.driving.action = ('F',)
        self.s.driving.pending.append((1, 8, run.d / '8.jpg', self.rgb[0]))
        try:
            self.s.let_go()
            await self.s.send('STOP')
            self.s.ws.send_bytes.assert_awaited_once()
            self.assertEqual([json.loads(call.args[0])['type'] for call in run.fp.write.call_args_list],
                             ['floor_context', 'cmd'])
            run.log(dict(type='frame', seq=9))
            self.assertEqual(run.fp.write.call_count, 3)  # two JSON lines, one existing write
            self.s.save_drive([(run.d / '10.jpg', self.rgb[0])])
            self.assertEqual(run.fp.write.call_count, 3)
        finally:
            run.close(False)
            await asyncio.gather(*self.s.saving)
        rows = [json.loads(line) for line in (run.d / 'events.jsonl').read_text().splitlines()]
        self.assertEqual([row['seqs'] for row in rows if row['type'] == 'drive_restore'], [[8], [10]])
        self.assertEqual([r['logged_ns'] for r in rows], sorted(r['logged_ns'] for r in rows))

    async def test_missing_and_damaged(self):
        await self.add()
        two = await self.add()
        path = self.d / '2.jpg'
        path.unlink()
        for patch in ({}, dict(held=1), dict(held=1, drive_duplicate=1, duplicate_of=7)):
            with self.assertRaises(FileNotFoundError):
                inspect_run.storage(self.d, [self.rows[0], dict(two, **patch)])
        two.update(held=1, drive_duplicate=1, duplicate_of=1)
        self.assertEqual(inspect_run.storage(self.d, self.rows)['drive_duplicates_not_kept'], 1)
        self.rows.append(dict(type='drive_restore', seqs=[2]))
        with self.assertRaises(FileNotFoundError):
            inspect_run.storage(self.d, self.rows)
        path.write_bytes(b'corrupt')
        self.assertEqual(inspect_run.storage(self.d, self.rows)['hash_mismatches'], 1)


# Exercise signed split video and both kinds of readers on an ephemeral loopback port.
class Preview(fixture.DriveFixture):
    dual = True

    async def test_preview_and_tool(self):
        self.s.floor = dict(floor=True, place='A', scene='room')
        self.s.roam = SimpleNamespace(arm=7, gesture=12, owner=self.s.ws, running=True, pick=0)
        folder = self.s.run.d
        try:
            for seq in range(2, 5):
                if seq == 3:
                    self.s.driving.until = 0    # pass the initial decision window
                await self.emit(self.jpeg, **frame(seq), capture_us=seq * 80000, battery=[80, 3900])
                async with asyncio.timeout(2):
                    while self.s.video_seq != seq:
                        await asyncio.sleep(.001)
            self.assertEqual(self.s.frames[-1]['duplicate_of'], 3)
            path = folder / '4.jpg'
            self.assertFalse(path.exists())
            async with self.client.get('/frame?view=auto&after=') as response:
                self.assertEqual(await response.read(), self.jpeg)
            self.assertFalse(path.exists())
            async with self.client.get('/frame') as response:
                self.assertEqual(await response.read(), self.jpeg)
            self.assertEqual(path.read_bytes(), self.jpeg)
        finally:
            await self.video.close()
            await self.ws.close()
            async with asyncio.timeout(3):
                while self.s.run:
                    await asyncio.sleep(.01)
            await asyncio.gather(*self.s.saving)
