"""In-memory protocol checks. Synthetic approvals and sensor readings, never a port."""
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from guide_trial import Trial, Grant
from guided import MS
from station import Station, sign


class Guide(IsolatedAsyncioTestCase):
    def setUp(self):
        self.t, self.seq = 10000, 0
        ws = NS(closed=False, send_bytes=AsyncMock())
        video = NS(closed=False)
        self.w = NS(ws=ws, video_ws=video, video_ready=video, video_owner=ws, pad_owner=ws,
                    last=dict(arm=12, locked=0, hit=0, tilt=0, imu_ok=1, active='STOP', mode='WEB_BENCH'),
                    hello=dict(guide=1, epoch='fixture'), session=7, run=NS(split='bench'), frames=[],
                    manual=True, moving_house=None,
                    held=lambda:False, cut=0, bench_hold=None, roam=None, teaching=None, nonstop=None,
                    key=b'synthetic', req=0, write=lambda _:None)
        self.order = Trial(self.w, 'single', 1000, self.t*MS, self)
        self.grants, self.live = [], True

    def issue(self, key):
        self.grants.append(key)
        return Grant(key, str(len(self.grants)), self.t*MS, (self.t+2000)*MS, 150, 95, 100,
                     300, 'test only', True)

    def current(self, grant):
        return self.live

    def frame(self, travelled, **overrides):
        self.t += 100
        self.seq += 1
        t, w = self.t, self.w
        w.video_seq = self.seq
        w.last_rx = w.pad_sent = t*MS
        data = dict(type='frame', session=7, epoch='fixture', mode='WEB_BENCH', active='STOP', seq=self.seq,
                    arm=w.last['arm'], id=0, ms=t, capture_us=t*1000, ingress_ns=t*MS, age_upper_ns=MS,
                    fresh='fresh', jpeg_mode='RGB', gap=0, shake=0., imu_ok=1, hit=0, tilt=0, lean=0,
                    front=[1900-travelled,t], front_status=0, rear=[140+travelled,t], rear_status=11,
                    sonar=[1900-travelled,t], imu=[[t,0,0,1,0,0,0]])
        data.update(overrides)
        w.frames.append(data)
        return self.order.frame(t*MS)

    def first(self):
        for _ in range(5):
            p = self.frame(0)
        return p

    def accepted(self, p):
        self.w.req = p.serial
        self.assertIsNone(self.order.ack(dict(type='ack',session=7, serial=p.serial, seq=p.seq,
                                             id=len(self.grants),result='accepted'), self.t*MS))

    def settle(self, p, mm, result='complete', delayed=()):
        n = len(self.grants)
        action = dict(id=n, action_seq=p.seq, start=self.t+10, duration=p.ms)
        out = self.frame(mm, active='F', mode='GUIDED', **action)
        if out:
            return out
        self.w.last['arm'] += 1
        done = dict(id=n, arm=p.arm, seq=p.seq, result=result, end=action['start']+p.ms)
        for i in range(8):
            # The picture at 11000 is settled, the sample at 10910 predates 10660+300.
            lagged = {key: [1900-mm if key == 'front' else 140+mm, self.t+10]
                      for key in delayed if i == 3}
            out = self.frame(mm, guide_done=done, end=done['end'], **action, **lagged)
            if out:
                return out
        if delayed:
            self.assertEqual((self.order.window.count, len(self.grants)), (4, n))
            return self.frame(mm, guide_done=done, end=done['end'], **action)

    def check_delay(self, *sides):
        p = self.first()
        self.accepted(p)
        proposal = self.settle(p, 100, delayed=sides)
        self.assertEqual((self.t, proposal.op, proposal.seq), (11500, 'GUIDE', 15))

    def test_front_before_settling(self):
        self.check_delay('front')

    def test_rear_before_settling(self):
        self.check_delay('rear')

    def test_both_before_settling(self):
        self.check_delay('front', 'rear')

    async def test_one_metre_ten_new_grants_with_real_signed_format(self):
        p = self.first()
        for i in range(10):
            self.assertEqual((p.op, p.arm), ('GUIDE', 12+i))
            await Station.send(self.w, p.op, dict(seq=p.seq, arm=p.arm), p.action, 'guide', p.ms, p.ttl)
            expected = f"7 {i+1} GUIDE {p.seq} {12+i} F 150 180".encode()
            self.w.ws.send_bytes.assert_awaited_with(sign(b'synthetic', expected))
            self.accepted(p)
            p = self.settle(p, (i+1)*100)
        self.assertIsNone(p)
        self.assertEqual((self.order.phase,self.order.travel), ('arrived',1000))
        self.assertEqual([k[-1] for k in self.grants], list(range(1000,0,-100)))
        self.assertEqual(len(set(k[4] for k in self.grants)),10)

    def test_no_authority_or_old_firmware(self):
        self.assertEqual(Trial(self.w,'x',1000,0).phase, 'stopped')
        self.w.hello.pop('guide')
        self.assertIsNone(self.first())
        self.assertFalse(self.grants)

    def test_touch_and_bad_completion_latch(self):
        p = self.first()
        self.accepted(p)
        self.assertEqual(self.settle(p, 100, 'touch').op, 'STOP')
        self.assertIsNone(self.frame(100))
        self.assertEqual(len(self.grants), 1)

    def test_missing_calibration_after_first(self):
        p = self.first()
        self.accepted(p)
        self.order.authority = NS(current=self.current, issue=lambda k:None)
        self.assertEqual(self.settle(p,100).op, 'STOP')
        self.assertEqual(self.order.reason,'not_authorized')

    def test_no_retry_when_short(self):
        p = self.first()
        self.accepted(p)
        self.assertEqual(self.settle(p,60).op, 'STOP')
        self.assertEqual(len(self.grants),1)
        self.assertEqual(self.order.reason,'step_mismatch')

    def test_revocation(self):
        self.first()
        self.live = False
        self.assertEqual(self.order.watchdog(self.t*MS).op, 'STOP')
        self.assertIsNone(self.frame(0))

    def test_lost_link_and_stale_frame_watchdog(self):
        self.first()
        self.w.ws.closed = True
        self.assertEqual(self.order.watchdog(self.t*MS).op, 'STOP')
        self.assertEqual(self.order.reason, 'interlock')
        self.assertIsNone(self.frame(0))

    def test_timeout_even_if_pad_fresh(self):
        self.first()
        self.w.pad_sent = self.w.last_rx = (self.t+180)*MS
        self.assertEqual(self.order.watchdog((self.t+180)*MS).op, 'STOP')
        self.assertEqual(self.order.reason, 'timeout')

    def test_lost_range_mid_pulse(self):
        p = self.first()
        self.accepted(p)
        self.assertEqual(self.frame(20, rear=[-1, self.t]).op, 'STOP')
        self.assertEqual(self.order.reason, 'sensor')

    def test_refusal_and_spent_grant(self):
        p = self.first()
        self.accepted(p)
        self.order.authority = NS(current=self.current, issue=lambda k:replace(self.issue(k), nonce="1"))
        self.assertEqual(self.settle(p,100).op, 'STOP')
        self.assertEqual(self.order.reason, 'not_authorized')

    def test_wrong_serial_ack_or_missing_completion(self):
        p = self.first()
        ack = dict(type='ack', session=7, seq=p.seq, serial=p.serial+1, id=1, result='accepted')
        self.assertEqual(self.order.ack(ack, self.t*MS).op, 'STOP')
        self.assertIsNone(self.order.ack(dict(ack, serial=p.serial), self.t*MS))

    def test_no_completion_substitute(self):
        p = self.first()
        self.accepted(p)
        action = dict(id=1, action_seq=p.seq, start=self.t+10, duration=p.ms)
        self.frame(30, active='F', mode='GUIDED', **action)
        self.w.last['arm'] += 1
        self.assertEqual(self.frame(90, why='ready', end=action['start']+p.ms, **action).op, 'STOP')
        self.assertEqual(self.order.reason, 'completion_missing')

    def test_no_crossing_remaining_or_unconfirmed_reference(self):
        self.order.target = 90
        self.assertIsNone(self.first())
        self.assertEqual(self.order.reason, 'not_authorized')

    def test_both_planes_required(self):
        self.order.authority = NS(current=self.current, issue=lambda k:replace(self.issue(k), fixed_planes=False))
        self.assertIsNone(self.first())
        self.assertEqual(self.order.reason, 'not_authorized')
