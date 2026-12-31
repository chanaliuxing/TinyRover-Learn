"""Synthetic signed frames and in-memory requests only. Never connect to a controller."""
import json
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
from guided import MS
from mac_preview import station
from measurement import summary
import test_guided
from web_login import COOKIE


class Stationary(IsolatedAsyncioTestCase):
    packet = test_guided.Observe.packet

    def setUp(self):
        test_guided.Observe.setUp(self)
        w = self.w
        w.last.update(hit=0, tilt=0, imu_ok=1)
        w.lan_host = 'example.test'
        w.login = NS(refresh=Mock(), valid=lambda x:x=='test', page=lambda *args:'login')
        self.req = NS(host=w.lan_host, path='/measure.json', method='GET', query={}, can_read_body=False,
                      cookies={COOKIE:'test'}, headers={'X-Survey':'boards','X-Window':'e'*32})
        self.g.worker = NS(ask=AsyncMock(return_value=[['person',.95,135,0,185,93.5]]))
        self.g.model = 'ready'

    async def read(self):
        result = await self.w.from_lan(self.req)
        self.assertEqual(result.status,200)
        return json.loads(result.text)

    async def push(self, i, **changes):
        w = self.w
        w.video_owner = w.ws
        if not w.video_ws:
            w.video_ready = w.video_ws = NS(closed=False)
        f = self.packet(i, id=4, shake=.01, imu_drop=0)
        f.update(changes)
        w.video_seq = i
        w.survey.frame(w,f,self.jpeg)
        if self.g.job:
            await self.g.job

    async def test_auth_and_no_action(self):
        w = self.w
        with patch.object(self.req,'cookies',{}), self.assertRaises(web.HTTPUnauthorized):
            await self.read()
        self.assertIsNone(w.survey)
        with patch.object(self.req,'headers',{}), self.assertRaises(web.HTTPBadRequest):
            await self.read()
        with patch.object(self.req,'path','/measure'):
            page = (await w.from_lan(self.req)).text
            for word in ('/bench','/frame','/approach','/drive','X-Station',w.ui):
                self.assertNotIn(word,page)
            self.assertIn('只读',page)
        self.assertIsNone(w.survey)
        with patch.object(self.req,'method','POST'), self.assertRaises(web.HTTPForbidden):
            await self.read()

    async def test_signed_watch_full_boards(self):
        w = self.w
        w.clock_samples.append((0,0,self.time))
        self.assertEqual((await self.read())['state'],'reading')
        original = w.used_at, w.home_seen, w.pad_polled, w.req
        i = 0
        async def receive(timeout):
            nonlocal i
            i += 1
            if i % 5 == 1:
                result = await self.read()
                if i == 81:
                    self.assertEqual(result['state'],'done')
                    self.assertEqual(result['front']['n'],79)
                    self.assertEqual(result['rear']['n'],79)
                    self.assertEqual(result['rear']['spread_mm'],2)
                    self.assertEqual(result['front']['first_minus_last_mm'],3)
                    self.assertEqual(result['invalid_pairs'],0)
                    for word in ('epoch','token','identity','jpeg','session','device','image','serial','nonce','e'*32):
                        self.assertNotIn(word,json.dumps(result))
                    return NS(type=station.WSMsgType.CLOSE)
                self.assertEqual(result['state'],'reading')
            if i > 81:
                self.fail('survey missing its deadline')
            w.clock_samples.append((0,0,self.time))
            f = self.packet(i,id=5,shake=0.,imu_drop=0)
            f['rear'][0] += i%3
            if i>40:
                f['front'][0] -= 3
            for key in ('age_upper_ns','ingress_ns','fresh','jpeg_mode','gap'):
                f.pop(key)
            return NS(type=station.WSMsgType.BINARY,
                      data=station.sign(w.key,json.dumps(f).encode()+b'\n'+self.jpeg))
        video = NS(closed=False,prepare=AsyncMock(),receive=receive,close=AsyncMock())
        w.record_video = AsyncMock(return_value='test')
        with patch.object(web,'WebSocketResponse',return_value=video):
            await w.accept_video(NS(headers={}))
        self.assertEqual(i,81)
        self.g.worker.ask.assert_not_called()
        self.assertEqual(original,(w.used_at,w.home_seen,w.pad_polled,w.req))

    async def test_foot_projection_independent_of_rear(self):
        self.req.headers['X-Survey']='feet'
        await self.read()
        await self.push(1,rear_status=0)
        data = await self.read()
        self.assertEqual(data['feet']['median_mm'],1269.78)
        self.assertIsNone(data['rear'])
        self.assertEqual(data['invalid_pairs'],1)
        self.g.worker.ask.return_value *= 2
        await self.push(2)
        self.assertEqual((await self.read())['state'],'changed')
        self.assertIsNone(self.w.survey.anchor)

    async def test_expiry_and_collision(self):
        await self.read()
        with patch.dict(self.req.headers,{'X-Window':'a'*32}), self.assertRaises(web.HTTPConflict):
            await self.read()
        self.time += 750*MS
        self.assertEqual((await self.read())['state'],'expired')

    async def test_sensor_validity_and_freshness(self):
        await self.read()
        await self.push(1)
        at = self.time//MS
        await self.push(2, front=[1500,at], rear=[180,at])
        await self.push(3, front=[1500,at], rear_status=0)
        data = await self.read()
        self.assertEqual((data['front']['n'],data['rear']['n']),(1,1))
        self.assertEqual(data['invalid_pairs'],1)
        await self.push(4,age_upper_ns=150*MS)
        self.assertEqual((await self.read())['state'],'stale')

    async def test_move(self):
        await self.read()
        await self.push(1,active='F')
        self.assertEqual((await self.read())['state'],'unstable')

    async def test_session_loss(self):
        await self.read()
        await self.push(1)
        self.w.session += 1
        self.assertEqual((await self.read())['state'],'disconnected')

    async def test_model_missing(self):
        self.req.headers['X-Survey']='feet'
        self.g.model='missing'
        await self.read()
        await self.push(1)
        self.assertEqual((await self.read())['vision'],'model')
        self.assertIsNone((await self.read())['feet'])

    def test_time_wrap_and_sample_count(self):
        rows = [((2**32-99+75*i)%2**32,1100+i/10) for i in range(10)]
        self.assertEqual(summary(rows)['span_ms'],675)
        self.assertIsNone(summary(rows[:-1])['first_minus_last_mm'])
        self.assertEqual(summary(rows)['first_minus_last_mm'],-.5)

    async def test_reject_pre_window_sample_and_busy(self):
        await self.read()
        await self.push(1, front=[1234,self.time//MS])
        data = await self.read()
        self.assertIsNone(data['front'])
        self.assertEqual(data['rear']['n'],1)
        self.w.teaching = NS()
        self.assertEqual((await self.read())['state'],'busy')

    async def test_delayed_vision_never_reopens_finished_window(self):
        import asyncio
        wait = asyncio.Event()
        async def delayed(_):
            await wait.wait()
            return [['person',.9,135,0,185,92]]
        self.g.worker.ask.side_effect = delayed
        self.req.headers['X-Survey']='feet'
        await self.read()
        waiter = asyncio.create_task(self.push(1))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.w.survey.finish('busy')
        wait.set()
        await waiter
        self.assertIsNone((await self.read())['feet'])
        self.assertIsNone(self.w.survey.anchor)
