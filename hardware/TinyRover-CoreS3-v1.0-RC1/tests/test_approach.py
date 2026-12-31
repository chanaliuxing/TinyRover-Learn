"""No sockets. Synthetic signed Watch frames, in-memory control wire and a fake person detector."""
import asyncio
import hashlib
import io
import json
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from aiohttp import web
from PIL import Image
from multidict import MultiDict

import approach
import test_guided
from mac_preview import station
from guided import MS

ONE = [['person', .91, 135, 0, 185, 93]]


class TestApproach(unittest.IsolatedAsyncioTestCase):
    packet = test_guided.Observe.packet
    post = test_guided.Observe.post

    def setUp(self):
        test_guided.Observe.setUp(self)
        w = self.w
        del w.send, w.write
        w.run.log = Mock()
        w.ws.send_bytes = AsyncMock()
        w.run_file = w.home_proof
        self.a = w.approach
        self.cal = dict(vehicle='Rover-0000', firmware=99999, ota='TR-MAC-RGB-OTA:99999:'+'a'*24,
                        measured_at=int(time.time())-1, expires_at=int(time.time())+60, rotation=180,
                        mirror=16, upright=1, guide_hw='tof1', pulse_ms=150, max_travel_mm=45,
                        feet_error_mm=220, progress_noise_mm=8, settle_ms=300, evidence_sha256='0'*64)
        self.path = w.run.d/'test.json'
        self.path.write_text(json.dumps(self.cal))
        w.hello.update(v=1, device=self.cal['vehicle'], ota=self.cal['ota'], trial=0, camera=1, mirror=16,
                       guide_hw='tof1', session=7, upright=1, guide=2)
        w.last.update(hit=0, tilt=0, locked=0, imu_ok=1, rest=0)
        w.video_owner = w.ws
        w.video_ready = w.video_ws = NS(closed=False)
        self.g.worker, self.g.model = NS(ask=AsyncMock(return_value=ONE)), 'ready'
        self.key, self.n = str(uuid4()), 0
        self.load()

    def load(self):
        digest = hashlib.sha256(self.path.read_bytes()).hexdigest()
        mock = patch.object(approach, 'APPROVED', {digest})
        mock.start()
        self.addCleanup(mock.stop)
        self.a.load(self.path)

    async def api(self, op='start', code=200, **changes):
        q = dict(op=op, token=self.key)
        if op != 'stop':
            q.update(issued_ns=str(self.time), session='7')
        if op == 'start':
            q.update(intent='come', observation=self.g.token, nonce=uuid4().hex, arm='8', stamp=str(self.time))
        elif op == 'hold':
            q['seq'] = str(self.n)
        q.update(changes)
        req = NS(**dict(vars(self.req), path='/approach', query=MultiDict(q)))
        response = await self.w.on_the_deck(req)
        self.assertEqual(response.status, code, response.text)
        return json.loads(response.text)

    def make(self, **update):
        self.n += 1
        f = self.packet(self.n, battery=[80,4000],vbus=0,charging=0,imu_drop=0,id=4,sonar_seen=0,shake=.01)
        f['front'][0] = 1290
        f.update(update)
        return f

    async def push(self, jpeg=None, **update):
        w = self.w
        f = self.make(**update)
        w.frames.append(f)
        w.video_seq = self.n
        if self.a.owner:
            await self.api('hold')
            self.a.frame(f, jpeg or self.jpeg)
            if self.a.job:
                await self.a.job
        elif self.g.owner:
            self.g.frame(w, f, self.jpeg)
            await self.g.job
        await asyncio.sleep(0)

    async def start(self):
        self.assertEqual(await self.post(intent='come'), 'not_authorized')
        await self.push()
        self.assertTrue(self.a.ready(self.time))
        self.assertEqual((await self.api())['state'], 'tracking')

    def wire(self):
        result = []
        for call in self.w.ws.send_bytes.await_args_list:
            data = call.args[0]
            self.assertEqual(station.sign(self.w.key, data[32:]), data)
            result.append(data[32:].decode())
        return result

    async def launched(self):
        await self.start()
        for _ in range(5):
            await self.push()
        self.assertEqual(self.wire(), ['7 1 GUIDE 6 8 FTOF 150 150'], self.a.reason)
        self.ack = dict(type='ack',session=7,serial=1,id=5,result='accepted',seq=6,rx_us=self.time//1000)
        self.move = dict(id=5,action_seq=6,duration=150,start=self.time//MS,active='F',mode='GUIDED')

    async def test_full_receipt_and_fresh_feet(self):
        await self.launched()
        self.w.on_ack(self.ack,self.time)
        await self.push(**self.move)
        end = self.move['start']+150
        self.w.last.update(arm=9)
        done = dict(self.move, end=end, active='STOP', mode='WEB_BENCH', arm=9,
                    guide_done=dict(id=5,arm=8,seq=6,result='complete',end=end))
        self.g.worker.ask.return_value = [['person',.91,135,0,185,93.7]]
        for _ in range(8):
            await self.push(**done, front=[1258,self.time//MS+75])
            self.assertEqual(self.a.state, 'settling', self.a.reason)
        await self.push(**done, front=[1258,self.time//MS+75])
        self.assertEqual((self.a.state,self.a.steps), ('arrived',1))
        self.assertEqual(len(self.wire()), 1)
        await self.api('hold',409)
        await self.api('start',409)

    async def test_abort_not_complete(self):
        await self.launched()
        self.w.on_ack(self.ack,self.time)
        await self.push(**self.move)
        end = self.move['start']+150
        await self.push(**dict(self.move,end=end,active='STOP',mode='WEB_BENCH',arm=9,
                               guide_done=dict(id=5,arm=8,seq=6,result='touch',end=end)))
        self.assertEqual(self.a.reason, 'completion')
        self.assertIn(' STOP ', self.wire()[-1])

    async def test_wrong_ack_and_prevention(self):
        await self.launched()
        self.w.on_ack(dict(self.ack,seq=4),self.time)
        await asyncio.sleep(0)
        self.assertEqual(self.a.reason,'ack')
        self.assertIn(' STOP ', self.wire()[-1])
        with self.assertRaises(PermissionError):
            await self.w.send('GUIDE',self.w.frames[-1],'FTOF',ms=150,ttl=150)

    async def test_no_profile_no_legacy_firmware(self):
        await self.post(intent='come')
        await self.push()
        for change in [dict(guide=1),dict(guide_hw='other'),dict(ota='42'),dict(device='SIM'),
                       dict(mirror=1),dict(session=6),dict(trial=1)]:
            with patch.dict(self.w.hello, change):
                self.assertFalse(self.a.ready(self.time))
        with patch.object(approach,'APPROVED',frozenset()):
            self.a.load(self.path)
            self.assertIsNone(self.a.profile)
            await self.api(code=409)
        self.assertEqual(self.wire(), [])

    async def test_precancel_and_proof(self):
        await self.post(intent='come')
        await self.push()
        with patch.object(self.req,'headers',{}), self.assertRaises(web.HTTPForbidden):
            await self.api()
        await self.api('stop')
        await self.api(code=409)
        self.assertFalse(self.a.owner)
        self.assertEqual(self.wire(), [])

    async def test_cancel(self):
        await self.launched()
        await self.api('stop')
        await asyncio.sleep(0)
        self.assertEqual(self.a.reason,'cancelled')
        self.assertIn(' STOP ', self.wire()[-1])

    async def test_person_lost(self):
        await self.start()
        self.g.worker.ask.return_value = []
        await self.push()
        self.assertEqual(self.a.reason,'person_count')

    async def test_second_person(self):
        await self.start()
        self.g.worker.ask.return_value = ONE*2
        await self.push()
        self.assertEqual(self.a.reason,'person_count')

    async def test_colour_change(self):
        await self.start()
        out = io.BytesIO()
        Image.new('RGB',(320,240),'red').save(out,'JPEG')
        await self.push(jpeg=out.getvalue())
        self.assertEqual(self.a.reason,'changed')

    async def test_sensor(self):
        await self.start()
        await self.push(front=[999,self.time//MS])
        self.assertEqual(self.a.reason,'sensor')
        self.assertIn(' STOP ',self.wire()[0])

    async def test_expired(self):
        await self.start()
        self.time += 301*MS
        self.w.pad_sent = self.w.last_rx = self.time
        await self.api('hold',409)
        self.assertEqual(self.a.reason,'timeout')

    async def test_vision_and_sensor_bounds(self):
        for box in [[.74,135,0,185,93],[.9,165,0,215,93],[.9,135,20,185,239]]:
            with self.assertRaises(ValueError):
                approach.track([['person',*box]],self.jpeg,0)
        for change in [dict(sonar_seen=1),dict(sonar_seen=None),dict(sonar=[500,0]),dict(front_status=1),
                       dict(front=[1200,0]),dict(imu_ok=0),dict(vbus=1),dict(age_upper_ns=150*MS)]:
            with self.assertRaises(ValueError):
                f = self.make(**change)
                approach.sensors(f,self.time,False)
        with self.assertRaises(ValueError):
            approach.sensors(self.make(),self.time,True)

    async def test_authenticated_video_cut(self):
        w = self.w
        w.video_ready = w.video_ws = w.video_owner = None
        w.clock_samples.append((0,0,self.time))
        await self.post(intent='come')
        async def receive(timeout):
            if self.n == 1:
                await self.g.job
                await self.api()
            elif self.n > 1:
                await self.a.job
            if self.n == 6:
                self.assertEqual(self.wire(), ['7 1 GUIDE 6 8 FTOF 150 150'])
                return NS(type=station.WSMsgType.CLOSE)
            f = self.make()
            if self.n > 1:
                await self.api('hold')
            for k in ('age_upper_ns','ingress_ns','fresh','jpeg_mode','gap'):
                del f[k]
            data = station.sign(w.key, json.dumps(f).encode()+b'\n'+self.jpeg)
            return NS(type=station.WSMsgType.BINARY,data=data)
        w.record_video = AsyncMock(return_value='synthetic')
        video = NS(closed=False,prepare=AsyncMock(),receive=receive,close=AsyncMock())
        with patch.object(web,'WebSocketResponse',return_value=video):
            await w.accept_video(NS(headers={}))
        await asyncio.sleep(0)
        self.assertEqual(self.a.reason,'disconnected')
        self.assertIn(' STOP ', self.wire()[-1])

    async def test_second_step_uses_post_settle_new_ranges(self):
        await self.launched()
        self.w.on_ack(self.ack,self.time)
        await self.push(**self.move)
        end = self.move['start']+150
        self.w.last.update(arm=9)
        done = dict(self.move, end=end, active='STOP', mode='WEB_BENCH', arm=9,
                    guide_done=dict(id=5,arm=8,seq=6,result='complete',end=end))
        self.g.worker.ask.return_value = [['person',.91,135,0,185,93.5]]
        for i in range(9):
            if i == 4:
                await self.push(**done, front=[1267,end+299])
            else:
                await self.push(**done, front=[1267,self.time//MS+75])
            self.assertEqual(len(self.wire()), 1)
        await self.push(**done, front=[1267,self.time//MS+75])
        self.assertEqual(self.wire()[1], '7 2 GUIDE 17 9 FTOF 150 150')
        await self.push(**done)
        self.assertIn(' STOP ', self.wire()[-1])
        self.assertEqual(len(self.wire()), 3)

    async def test_pre_sign_log_stall(self):
        await self.start()
        def stall(row):
            if row.get('source') == 'approach':
                self.time += 115*MS
        self.w.run.log.side_effect = stall
        for _ in range(5):
            await self.push()
        self.assertEqual(self.a.state,'stopped')
        self.assertEqual(len(self.wire()),1)
        self.assertIn(' STOP ', self.wire()[0])

    async def test_replayed_hold_and_no_resume(self):
        await self.start()
        await self.push()
        await self.api('hold',409)
        self.assertEqual(self.a.reason,'replay')
        self.time += MS
        await self.api('hold',409,seq='10')
        self.assertFalse(self.a.owner)

    async def test_hb_or_session_loss(self):
        await self.start()
        self.w.session = 8
        self.a.check(self.time)
        self.assertEqual(self.a.reason,'interlock')

    async def test_loss_of_supervision(self):
        await self.start()
        self.w.run_file.unlink()
        self.a.check(self.time)
        self.assertEqual(self.a.reason,'interlock')

    async def test_freshness_while_busy(self):
        await self.start()
        blocker = asyncio.Event()
        async def slow(_):
            await blocker.wait()
            return ONE
        self.g.worker.ask.side_effect = slow
        f = self.make()
        self.w.frames.append(f)
        self.w.video_seq = self.n
        self.a.frame(f,self.jpeg)
        await asyncio.sleep(0)
        self.a.ingress(self.make(),self.time)
        blocker.set()
        await self.a.job
        await asyncio.sleep(0)
        self.assertEqual(self.a.reason,'stale')
        self.assertEqual(len(self.wire()),1)
        self.assertIn(' STOP ',self.wire()[0])

    async def test_no_start_with_tampered_or_expired_calibration(self):
        self.path.write_text(json.dumps(dict(self.cal, expires_at=int(time.time())-1)))
        self.load()
        self.assertIsNone(self.a.profile)
        self.path.write_text(json.dumps(self.cal))
        self.load()
        self.assertIsNotNone(self.a.profile)
        self.path.write_text(json.dumps(dict(self.cal, max_travel_mm=1)))
        self.a.load(self.path)
        self.assertIsNone(self.a.profile)

    async def test_no_progress_refuses_second_step(self):
        await self.launched()
        self.w.on_ack(self.ack,self.time)
        await self.push(**self.move)
        end = self.move['start']+150
        self.w.last.update(arm=9)
        done = dict(self.move, end=end, active='STOP', mode='WEB_BENCH', arm=9,
                    guide_done=dict(id=5,arm=8,seq=6,result='complete',end=end))
        for _ in range(9):
            await self.push(**done)
        self.assertEqual(self.a.reason,'no_progress')
        self.assertEqual(len(self.wire()),2)
        self.assertIn(' STOP ',self.wire()[-1])

    async def test_pad_and_frame_drop(self):
        await self.start()
        self.w.write(dict(type='pad_status', mode='WEB_BENCH', active='STOP',arm=8,hit=1,tilt=0,imu_ok=1))
        self.assertEqual(self.a.reason,'interlock')

    async def test_overshoot(self):
        await self.launched()
        self.w.on_ack(self.ack,self.time)
        self.g.worker.ask.return_value = [['person', .95, 135, 0, 185, 98]]
        await self.push(**self.move)
        self.assertEqual(self.a.reason,'near')
        self.assertIn(' STOP ', self.wire()[-1])

    async def test_hold_wrong_session(self):
        await self.start()
        self.time += 10*MS
        await self.api('hold',409,session='8')
        self.assertEqual(self.a.reason,'stale')
        self.assertFalse(self.a.owner)

    async def test_gap(self):
        await self.start()
        await self.push(gap=1)
        self.assertEqual(self.a.reason,'stale')
        self.assertIn(' STOP ',self.wire()[-1])

    def manual(self, op, token):
        return NS(host='localhost', headers={'X-Station':self.w.ui, 'Origin':'http://localhost'},
                  query=dict(op=op,token=token,session='7',arm='8',a='F',stamp=str(self.time),ms='150'))

    async def test_manual_begin_and_two_holds_cannot_overtake_stop(self):
        await self.start()
        token = str(uuid4())
        for op in ('begin','hold','hold'):
            with self.assertRaises(web.HTTPConflict):
                await self.w.control(self.manual(op,token))
            self.assertIn(token,self.w.retired)
            self.assertIsNone(self.w.bench_hold)
        self.assertEqual(self.wire(),[])
        await self.a.stopping
        self.assertEqual(self.wire(),['7 1 STOP 0 0 STOP 120 280'])
        self.assertTrue(self.a.braking())

    async def test_step_roam_drive_and_wire_while_stop_blocked(self):
        await self.start()
        gate = asyncio.Event()
        async def stall(data):
            await gate.wait()
        self.w.ws.send_bytes.side_effect = stall
        try:
            for op in ('step','roam','takeover','host'):
                token = str(uuid4())
                with self.assertRaises(web.HTTPConflict):
                    await self.w.control(self.manual(op,token))
                self.assertIn(token,self.w.retired)
                await asyncio.sleep(0)
            self.assertEqual(len(self.wire()),1)
            self.assertIn(' STOP ',self.wire()[0])
            for what in ('STEP','ROAM','EYE','HOLD','HOST','REL'):
                with self.assertRaises(PermissionError):
                    await self.w.send(what,dict(seq=1,arm=8),'F')
            self.assertEqual(len(self.wire()),1)
        finally:
            gate.set()
            await self.a.stopping

    async def test_home_drive_requires_new_gesture_after_stop_ack_and_pad(self):
        await self.start()
        token = str(uuid4())
        req = NS(**dict(vars(self.req), path='/drive', query=self.manual('roam',token).query))
        self.assertEqual((await self.w.on_the_deck(req)).status,409)
        self.assertIn(token,self.w.retired)
        await self.a.stopping
        self.assertTrue(self.a.braking())
        self.assertEqual(len(self.wire()),1)
        self.w.on_ack(dict(type='ack',session=7,id=4,seq=0,serial=1,result='stop'),self.time)
        self.assertTrue(self.a.braking())
        await self.w.send('HB')
        self.w.on_ack(dict(type='ack',session=7,id=4,seq=0,serial=2,result='hb',rx_us=self.time//1000,
                           pad=dict(self.w.last,arm=9)),self.time)
        self.assertFalse(self.a.braking())
        self.time += MS
        req.query.update(stamp=str(self.time), arm='9')
        self.assertEqual((await self.w.on_the_deck(req)).status,409)
        self.assertEqual([r.split()[2] for r in self.wire()],['STOP','HB'])

    async def test_direct_stop_reentry_retires_pending_hold(self):
        await self.start()
        await self.w.send('STOP')
        self.assertTrue(self.a.braking())
        token = str(uuid4())
        self.w.bench_hold = NS(token=token)
        with self.assertRaises(PermissionError):
            await self.w.send('HOLD',dict(seq=1,arm=8),'F')
        self.assertIsNone(self.w.bench_hold)
        self.assertIn(token,self.w.retired)
        self.assertEqual(len(self.wire()),1)

    async def reject_progress(self, bottom, delta, start=93):
        self.g.worker.ask.return_value = [['person',.91,135,0,185,start]]
        await self.launched()
        self.w.on_ack(self.ack,self.time)
        await self.push(**self.move)
        end = self.move['start']+150
        self.w.last.update(arm=9)
        done = dict(self.move, end=end, active='STOP', mode='WEB_BENCH', arm=9,
                    guide_done=dict(id=5,arm=8,seq=6,result='complete',end=end))
        self.g.worker.ask.return_value = [['person',.91,135,0,185,bottom]]
        for _ in range(9):
            await self.push(**done, front=[1290-delta,self.time//MS+75])
        self.assertEqual(self.a.reason,'no_progress')
        self.assertEqual([r.split()[2] for r in self.wire()],['GUIDE','STOP'])

    async def test_same_row_laser_unchanged(self):
        await self.reject_progress(93.5, 0)

    async def test_laser_reversed(self):
        await self.reject_progress(93.5, -23)

    async def test_progress_noise_bound(self):
        await self.reject_progress(93.15, 8)

    async def test_cross_row_jitter_not_a_step(self):
        await self.reject_progress(93.001, 20, start=92.999)

    async def test_sources_disagree(self):
        await self.reject_progress(93.5, 40)

    async def test_travel_limit(self):
        await self.reject_progress(94.1, 50)

    def test_safety_distance_and_noise_calibration(self):
        def at(bottom):
            return approach.track([['person',.91,135,0,185,bottom]],self.jpeg,0)[2]
        a,b = at(93),at(93.5)
        self.assertEqual(a['row_metres'], b['row_metres'])
        self.assertAlmostEqual(a['projected_mm']-b['projected_mm'],23.377,places=2)
        self.assertEqual(a['metres'],1.29)
        self.assertEqual(b['metres'],1.269)
        for noise in (0,7,45,True):
            self.assertFalse(approach.Calibration(**dict(self.cal,progress_noise_mm=noise)).valid())
        old = dict(self.cal)
        del old['progress_noise_mm']
        self.path.write_text(json.dumps(old))
        self.load()
        self.assertIsNone(self.a.profile)
