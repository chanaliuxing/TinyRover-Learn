"""Local Watch integration. Synthetic signed QVGA only, no port, key file or real vehicle."""
import asyncio
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import numpy as np
from PIL import Image
from aiohttp import web
from multidict import MultiDict

from guided import Guided, MS
from guided_person import decode
from mac_preview import Watch, station

ONE = [['person', .91, 100, 20, 175, 100]]


class Observe(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.time = 10000*MS
        self.now = lambda: self.time
        mock = patch('station.clock', self.now)
        mock.start()
        self.addCleanup(mock.stop)
        root = Path(tmp.name)
        w = self.w = Watch(NS(models=root, shadow=None, manual_bench=True), b'demo')
        self.g = w.guided = Guided(self.now)
        w.preview, w.session, w.home_proof = 1234, 7, root/'fixture'
        w.home_proof.write_bytes(b'x'*64)
        w.pad_owner = w.ws = NS(closed=False)
        w.last_rx = w.pad_sent = self.time
        w.last = dict(arm=8, active='STOP', mode='WEB_BENCH')
        w.hello = dict(video_channel=1, video_hint=1, epoch='1'*16, ota='42')
        w.run = NS(split='bench', d=root)
        w.write = Mock()
        w.send = AsyncMock(side_effect=AssertionError("read only"))
        self.addCleanup(w.send.assert_not_called)
        self.req = NS(host="127.0.0.1:1234", path='/guided', method='POST', can_read_body=False,
                      headers={'X-Home':'x'*64})
        self.query = dict(intent='forward', token=str(uuid4()), issued_ns=str(self.time), stamp=str(self.time),
                          session='7', arm='8', distance_mm='1000')
        buff = io.BytesIO()
        Image.new("RGB", (320, 240), "grey").save(buff, "JPEG")
        self.jpeg = buff.getvalue()

    async def post(self, **updates):
        q = dict(self.query, **updates)
        if q['intent'] != 'forward':
            q.pop('distance_mm', None)
        self.req.query = q
        response = await self.w.on_the_deck(self.req)
        self.assertEqual(response.status, 409)
        data = json.loads(response.text)
        self.assertFalse(data['executed'])
        return data['reason']

    def status(self):
        return self.g.status(self.w, self.time)

    def packet(self, i, **update):
        self.time += 75*MS
        self.w.last_rx = self.w.pad_sent = self.time
        at = self.time//MS
        payload = dict(type='frame', session=7, arm=8, seq=i, epoch='1'*16, ms=at, capture_us=at*1000,
                       mode='WEB_BENCH', active='STOP', imu_ok=1, hit=0, tilt=0, lean=0,
                       front=[1900, at], rear=[150, at], front_status=0, rear_status=11, sonar=[-1, 0],
                       imu=[[at, 0, 0, 1, 0, 0, 0]], fresh='fresh', jpeg_mode='RGB', age_upper_ns=2*MS,
                       ingress_ns=self.time, gap=0)
        payload.update(update)
        return payload

    def push(self, i, **update):
        w = self.w
        if not w.video_ws:
            w.video_owner = w.ws
            w.video_ready = w.video_ws = NS(closed=False)
        self.g.frame(w, self.packet(i, **update), self.jpeg)

    async def test_authenticated_video_path(self):
        w = self.w
        original = w.home_seen, w.pad_polled, w.used_at, w.view_at, w.req
        self.assertEqual(await self.post(), 'firmware_unsupported')
        self.assertEqual(w.video_period(self.time), 75)
        self.assertEqual(original, (w.home_seen, w.pad_polled, w.used_at, w.view_at, w.req))
        w.clock_samples.append((0, 0, self.time))
        seq = 0
        async def receive(timeout):
            nonlocal seq
            seq += 1
            if seq == 11:
                req = NS(**dict(vars(self.req), path='/state', method='GET'))
                state = json.loads((await w.on_the_deck(req)).text)['guided']
                self.assertEqual((state['distance_mm'], state['samples']), (1000., 10))
                self.assertFalse(state['reference_confirmed'])
                self.assertFalse(state['executed'])
                return NS(type=station.WSMsgType.CLOSE)
            delta = 0 if seq <= 5 else 1000
            m = self.packet(seq)
            m['front'][0] -= delta
            m['rear'][0] += delta
            for k in ('age_upper_ns', 'ingress_ns', 'fresh', 'jpeg_mode', 'gap'):
                m.pop(k)
            return NS(type=station.WSMsgType.BINARY, data=station.sign(w.key, json.dumps(m).encode()+b'\n'+self.jpeg))

        async def record(run, m, jpeg, keep, now):
            return w.save_video(run.d, m['seq'], jpeg, False)
        w.record_video = record
        video = NS(closed=False, prepare=AsyncMock(), receive=receive, close=AsyncMock())
        with patch.object(web, 'WebSocketResponse', return_value=video):
            await w.accept_video(NS(headers={}))
        self.assertEqual(seq, 11)
        self.assertEqual(self.status()['reason'], 'disconnected')
        self.assertIsNone(self.status()['distance_mm'])
        self.assertFalse(list(w.run.d.glob('*.jpg')))

    async def test_proof_binding_expiry_replay_and_stop(self):
        for headers in ({}, {'X-Home':'wrong'}, {'X-Home':'x'*64, 'Origin':'null'}):
            with patch.object(self.req, 'headers', headers), self.assertRaises(web.HTTPForbidden):
                await self.post()
        for change in (dict(issued_ns=str(self.time-3000*MS)), dict(stamp=str(self.time-200*MS)),
                       dict(session='2'), dict(arm='4')):
            self.assertEqual(await self.post(**change), 'expired_request')
        self.assertEqual(await self.post(distance_mm='1001'), 'invalid')
        self.assertEqual(await self.post(extra='motion'), 'invalid')
        q = MultiDict(self.query)
        q.add('distance_mm','1')
        self.assertEqual(self.g.request(self.w, q, self.time), 'invalid')
        self.w.hello['guide'] = 1
        self.assertEqual(await self.post(), 'not_authorized')
        self.assertEqual(await self.post(), 'replay')
        self.assertEqual(await self.post(intent='stop', token=str(uuid4())), 'invalid')
        self.assertEqual(await self.post(intent='stop', token=str(uuid4()), target_token=str(uuid4())), 'target_mismatch')
        self.assertEqual(self.status()['state'], 'observing')
        self.assertEqual(await self.post(intent='stop', token=str(uuid4()), target_token=self.query['token']), 'cancelled')
        self.assertEqual(self.status()['reason'], 'cancelled')
        self.assertEqual(await self.post(token=str(uuid4())), 'not_authorized')
        self.assertEqual(await self.post(intent='stop', token=str(uuid4()), target_token=self.query['token']), 'target_mismatch')
        self.assertEqual(self.status()['state'], 'observing')

    async def test_bad_feedback_latches(self):
        for reason, change in [('range_invalid', dict(rear=[-1,0])), ('range_invalid', dict(front_status=7)),
                               ('obstacle', dict(front=[770,10075])), ('obstacle', dict(sonar=[100,10075])),
                               ('range_stale',dict(rear=[100,9780])), ('stale',dict(gap=1)), ('imu',dict(imu=[])),
                               ('not_still',dict(active='F')), ('stale',dict(age_upper_ns=280*MS))]:
            self.time = 10000*MS
            self.w.last_rx = self.w.pad_sent = self.time
            await self.post(token=str(uuid4()))
            self.push(1, **change)
            self.push(2)
            self.assertEqual(self.status()['reason'], reason)
            self.assertEqual(self.status()['state'], 'stopped')

    async def test_no_model_still_measures_and_rejects_out_of_range(self):
        await self.post(intent='come')
        self.assertEqual(self.status()['reason'], 'model_missing')
        await self.post(token=str(uuid4()))
        for i in range(5):
            self.push(i+1, rear=[201, self.time//MS+75])
        self.assertEqual(self.status()['reason'], 'insufficient_range')

    async def test_repeated_readings_and_age(self):
        await self.post()
        self.push(1)
        self.push(2, rear=[150,10075])
        self.assertEqual(self.status()['samples'], 1)
        self.time += 280*MS
        self.assertEqual(self.status()['reason'], 'stale')

    async def test_unstable_or_disagreeing_reference_fails(self):
        for reason, shift in [('unstable', 1), ('disagreement', 5)]:
            self.time = 10000*MS
            self.w.last_rx = self.w.pad_sent = self.time
            await self.post(token=str(uuid4()))
            for i in range(10):
                self.push(i+1, front=[1900-100*(i>=shift), self.time//MS+75])
            self.assertEqual(self.status()['reason'], reason)
            self.assertIsNone(self.status()['distance_mm'])

    async def test_pending_picture_cannot_renew_four_second_window(self):
        await self.post()
        self.time += 4000*MS
        self.push(1)
        self.assertEqual(self.status()['reason'], 'expired')

    async def test_link_age_rest_only_until_first_video(self):
        self.w.last_rx = self.w.pad_sent = self.time-1100*MS
        self.assertFalse(self.g.linked(self.w, self.time))
        self.w.rest_ws, self.w.last['rest'] = self.w.ws, 1
        self.assertTrue(self.g.linked(self.w, self.time))
        self.assertFalse(self.g.linked(self.w, self.time+200*MS))
        await self.post()
        self.push(1)
        self.w.pad_sent = self.w.last_rx = self.time-300*MS
        self.assertEqual(self.status()['reason'], 'disconnected')

    async def test_camera_independent_of_bad_rear_and_lost_person(self):
        self.g.worker = NS(ask=AsyncMock(side_effect=[ONE, []]))
        self.g.model = 'ready'
        await self.post(intent='come')
        self.push(1, rear=[-1,10075], rear_status=7)
        await self.g.job
        status = self.status()
        self.assertIsNotNone(status['person'])
        self.assertNotEqual(status['person']['metres'], 1.9)
        self.assertEqual((status['front_mm'], status['rear_mm'], status['range_reason']), (1900,None,'range_invalid'))
        self.push(2)
        await self.g.job
        self.assertEqual(self.status()['reason'], 'person_uncertain')
        self.assertIsNone(self.status()['person'])

    async def test_rest_wake_arm_change_requires_another_request(self):
        self.w.rest_ws, self.w.last['rest'] = self.w.ws, 1
        self.w.last_rx = self.w.pad_sent = self.time-1100*MS
        await self.post()
        self.w.last['arm'] += 1
        self.push(1, arm=9)
        self.assertEqual(self.status()['reason'], 'disconnected')
        self.assertEqual(self.status()['samples'], 0)
        self.assertEqual(await self.post(arm='9'), 'replay')
        self.assertEqual(await self.post(arm='9', token=str(uuid4())), 'firmware_unsupported')
        self.push(2, arm=9)
        self.assertEqual(self.status()['samples'], 1)

    async def test_never_accept_late_results_after_takeover(self):
        wait = asyncio.Event()
        async def detect(data):
            await wait.wait()
            return ONE
        self.g.worker, self.g.model = NS(ask=detect), 'ready'
        await self.post(intent='come')
        self.push(1)
        await asyncio.sleep(0)
        self.w.ws = NS(closed=False)
        wait.set()
        await self.g.job
        self.assertEqual(self.status()['reason'], 'disconnected')
        self.assertIsNone(self.status()['person'])

    def test_decode_preserves_ambiguity(self):
        raw = np.zeros((1,84,2100), np.float32)
        raw[0,:5,0] = [40,100,50,80,.9]
        raw[0,:5,1] = [41,100,50,80,.8]
        raw[0,:5,2] = [100,100,50,80,.3]
        got = decode(raw)
        self.assertEqual(len(got), 2)
        self.assertEqual(got[0][2:], (15.,20.,65.,100.))
