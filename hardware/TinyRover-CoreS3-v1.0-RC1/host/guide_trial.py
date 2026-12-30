"""Non-dispatching GUIDE decisions for independent review. Never mounted by Watch.

Call on the authenticated Watch snapshot stream, matching ACK and a monotonic
watchdog. A result is *not* a permit to send. No real authority, calibration,
reference confirmation or output path is provided in this repository.
"""
from dataclasses import dataclass

from drive_labels import after, capture_ms
from guided import MS, Windows, still, ranges, uint


@dataclass(frozen=True)
class Grant:
    """A separate, revocable calibration and reference attestation for ONE new frame."""
    key: tuple          # order, session, epoch, arm, frame, remaining_mm
    nonce: str
    issued: int
    expires: int
    pulse_ms: int
    minimum_mm: int
    maximum_mm: int
    settle_ms: int
    calibration: str
    fixed_planes: bool


@dataclass(frozen=True)
class Proposal:
    """Same payload fields as Station.send, no socket, credentials or transmission."""
    session: int
    serial: int
    op: str
    seq: int = 0
    arm: int = 0
    action: str = 'STOP'
    ms: int = 120
    ttl: int = 280


class Trial:
    """Straight fixed-plane test only. No tracking evidence exists for a person."""
    def __init__(self, watch, token, target_mm, now, authority=None):
        self.w, self.token, self.target, self.authority = watch, token, target_mm, authority
        self.owner, self.run, self.video = watch.ws, watch.run, watch.video_ws
        self.session, self.epoch, self.arm = watch.session, watch.hello['epoch'], watch.last['arm']
        self.created, self.deadline = now, now + 180*MS
        self.window, self.used = Windows(), set()
        self.phase, self.reason = 'baseline', ''
        self.origin = self.position = self.travel = None
        self.previous = self.grant = self.pending = self.end = self.baseline_id = None
        self.previous_capture = self.first_still = None
        if not (authority and token and uint(target_mm) and 30 < target_mm <= 1000):
            self.phase, self.reason = 'stopped', 'not_authorized'

    def stop(self, why='cancelled'):
        if self.phase in ('stopped', 'arrived'):
            return
        self.phase, self.reason = 'stopped', why
        if self.pending is not None:
            return Proposal(self.session, self.w.req+1, 'STOP')

    def watchdog(self, now):
        if self.phase in ('stopped', 'arrived'):
            return
        w = self.w
        try:
            if (type(w.hello.get('guide')) is not int or w.hello['guide'] != 1 or w.hello.get('trial')
                    or not w.manual or not w.run or w.run.split != 'bench' or not uint(w.session) or not w.session
                    or not self.owner or w.ws is not self.owner or self.owner.closed or w.run is not self.run
                    or not self.video or self.video.closed or w.video_ready is not self.video
                    or w.video_ws is not self.video or w.video_owner is not self.owner or w.pad_owner is not self.owner
                    or w.session != self.session or w.hello['epoch'] != self.epoch
                    or not 0 < w.pad_sent <= w.last_rx <= now
                    or not 0 <= now-w.pad_sent < 170*MS or not 0 <= now-w.last_rx < 120*MS
                    or w.last['locked'] or w.last['hit'] or w.last['tilt'] or not w.last['imu_ok']
                    or w.last['mode'] not in ('WEB_BENCH', 'LOCK', 'GUIDED')
                    or w.last['active'] != ('F' if w.last['mode'] == 'GUIDED' else 'STOP')
                    or w.held() or w.cut or w.bench_hold or w.roam or w.teaching or w.nonstop or w.moving_house):
                return self.stop('interlock')
            if not self.created <= now < min(self.deadline, self.created+30_000*MS):
                return self.stop('timeout')
            if not self.pending and now-self.created >= 3000*MS:
                return self.stop('expired_request')
            if self.grant and (not self.grant.issued <= now < self.grant.expires
                               or self.authority.current(self.grant) is not True):
                return self.stop('revoked')
        except Exception:
            return self.stop('unavailable')

    def ack(self, receipt, now):
        decision = self.watchdog(now)
        if self.phase != 'ack':
            return decision
        p = self.pending
        if (not isinstance(receipt, dict) or receipt.get('type') != 'ack' or receipt.get('result') != 'accepted'
                or any(not uint(receipt.get(k)) or receipt[k] != v for k, v in
                       (('session', self.session), ('serial', p.serial), ('seq', p.seq), ('id', self.action_id)))):
            return self.stop('ack')
        self.phase = 'moving'

    def frame(self, now):
        decision = self.watchdog(now)
        if self.phase in ('stopped', 'arrived'):
            return decision
        try:
            return self._frame(self.w.frames[-1], now)
        except Exception:
            return self.stop('invalid_frame')

    def _frame(self, f, now):
        w = self.w
        age = now - f['ingress_ns'] + f['age_upper_ns']
        if (f['type'] != 'frame' or f['session'] != self.session or f['epoch'] != self.epoch or f['fresh'] != 'fresh'
                or f['gap'] or f['jpeg_mode'] != 'RGB' or not uint(f['seq']) or not f['seq']
                or w.video_seq != f['seq'] or not uint(f['arm']) or not uint(f['id'])
                or type(f['capture_us']) is not int or not uint(f['ms'])
                or self.previous_capture is not None and f['capture_us'] <= self.previous_capture
                or not 0 <= f['age_upper_ns'] <= age < 120*MS or now-age < self.created
                or self.previous is not None and f['seq'] != self.previous+1):
            return self.stop('stale')
        self.previous_capture = f['capture_us']
        self.previous = f['seq']
        self.deadline = now-age+180*MS
        valid, reason = ranges(f, age, now)
        sonar, at = f['sonar']
        if (reason or not uint(sonar) or not uint(at) or not 800 <= sonar <= 4500
                or not 0 <= after(f['ms'], at) or after(f['ms'], at)*MS+age >= 350*MS
                or valid['front'][0] < 800 or valid['front'][1]-now <= 100*MS
                or f['hit'] or f['tilt'] or f['lean'] or not f['imu_ok']):
            return self.stop('sensor')
        if self.phase == 'ack':
            return self.stop('unconfirmed')
        if self.pending:
            p = self.pending
            if (f['id'] != self.action_id or f['action_seq'] != p.seq or f['duration'] != p.ms
                    or not uint(f['start']) or not 0 <= after(f['start'], self.capture) < p.ttl):
                return self.stop('action')
            if self.phase == 'moving':
                if (f['mode'] != 'GUIDED' or f['active'] != 'F' or f['arm'] != self.arm
                        or not 0 <= after(f['ms'], f['start']) < p.ms):
                    return self.stop('motion_missing')
                self.began, self.phase = f['start'], 'completion'
                return
            if (self.phase == 'completion' and f['mode'] == 'GUIDED' and f['active'] == 'F'
                    and f['arm'] == self.arm and f['start'] == self.began
                    and 0 <= after(f['ms'], self.began) < p.ms):
                return
            done = f.get('guide_done', {})
            if (not uint(f['end']) or f['start'] != self.began or f['active'] != 'STOP'
                    or after(f['ms'], f['end']) < 0
                    or not all(uint(done.get(k)) for k in ('id', 'arm', 'seq', 'end'))
                    or f['arm'] != (self.arm+1) % 2**32 or f['mode'] not in ('LOCK', 'WEB_BENCH')
                    or done != dict(id=self.action_id, arm=self.arm, seq=p.seq, end=f['end'], result='complete')
                    or not p.ms <= after(f['end'], self.began) <= p.ms+20
                    or self.end is not None and f['end'] != self.end):
                return self.stop('completion_missing')
            self.end, self.phase = f['end'], 'settling'
            # A new picture can still carry either sensor's pre-settle value.
            stamps = capture_ms(f), f['front'][1], f['rear'][1]
            if f['mode'] == 'LOCK' or any(after(at, self.end) < self.grant.settle_ms for at in stamps):
                return
        elif self.baseline_id is None:
            self.baseline_id = f['id']
        elif f['id'] != self.baseline_id:
            return self.stop('unexpected_action')
        if (f['mode'] != 'WEB_BENCH' or f['arm'] != w.last['arm'] or w.last['mode'] != 'WEB_BENCH'
                or w.last['active'] != 'STOP' or not self.pending and f['arm'] != self.arm
                or still(f) or not 0 <= f['shake'] < .04):
            return self.stop('not_still')
        if self.first_still is None:
            self.first_still = capture_ms(f)
        if self.window.add(f, 0):
            return self.stop('unstable')
        if not self.window.origin:
            return
        if after(capture_ms(f), self.first_still) < 300:
            return self.stop('unsettled')
        point = self.window.origin
        if self.origin is None:
            self.origin = point
        else:
            a, b = self.position[0]-point[0], point[1]-self.position[1]
            if not all(self.grant.minimum_mm <= x <= self.grant.maximum_mm for x in (a,b)):
                return self.stop('step_mismatch')
        self.position = point
        a, b = self.origin[0]-point[0], point[1]-self.origin[1]
        if abs(a-b) > 30:
            return self.stop('disagreement')
        self.travel = (a+b)/2
        remaining = self.target-self.travel
        if max(abs(self.target-a), abs(self.target-b)) <= 30:
            self.phase = 'arrived'
            return
        if (remaining <= 0 or self.window.minimum_front-remaining < 800
                or self.window.maximum_rear+remaining > 1200):
            return self.stop('insufficient_range')
        key = (self.token, self.session, self.epoch, f['arm'], f['seq'], remaining)
        grant = self.authority.issue(key)
        if (not isinstance(grant, Grant) or grant.key != key or not grant.nonce or grant.nonce in self.used
                or not isinstance(grant.calibration, str) or not grant.calibration or grant.fixed_planes is not True
                or self.grant and self.grant.calibration != grant.calibration
                or not all(uint(n) for n in (grant.pulse_ms, grant.minimum_mm, grant.maximum_mm, grant.settle_ms))
                or not 50 <= grant.pulse_ms <= 180
                or not 0 < grant.minimum_mm <= grant.maximum_mm <= self.target-max(a,b)
                or not uint(w.req+1) or w.req+1 == 0
                or not 300 <= grant.settle_ms <= 3000 or not self.created <= grant.issued <= now < grant.expires
                or self.authority.current(grant) is not True):
            return self.stop('not_authorized')
        self.used.add(grant.nonce)
        self.first_still = None
        self.arm, self.capture, self.action_id = f['arm'], capture_ms(f), (f['id']+1) % 2**32
        self.grant, self.phase, self.window, self.end = grant, 'ack', Windows(), None
        self.pending = Proposal(self.session, w.req+1, 'GUIDE', f['seq'], self.arm, 'F', grant.pulse_ms, 180)
        return self.pending
