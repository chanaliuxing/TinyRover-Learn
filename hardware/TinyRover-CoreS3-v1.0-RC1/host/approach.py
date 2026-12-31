"""Home-only, single supervised straight approach. No approved calibrations shipped."""
import asyncio
from dataclasses import dataclass
import hashlib
import io
import json
import math
import re
import time
import uuid

import station
from drive_labels import after, capture_ms
from guided import MS, still, uint
from policy import camera_rotation

APPROVED = frozenset()
LEASE = 300*MS


@dataclass(frozen=True)
class Calibration:
    vehicle: str
    firmware: int
    ota: str
    guide_hw: str
    upright: int
    mirror: int
    rotation: int
    measured_at: int
    expires_at: int
    pulse_ms: int
    max_travel_mm: int  # includes coasting under worst approved conditions
    settle_ms: int
    feet_error_mm: int  # bound for this mount and model on the approved flat floor
    progress_noise_mm: int  # measured upper bound on stationary inter-window drift of either sensor
    evidence_sha256: str

    def valid(self):
        return (re.fullmatch('Rover-[0-9A-F]{4}', self.vehicle)
                and re.fullmatch('TR-MAC-RGB-OTA:[1-9][0-9]{0,8}:[0-9a-f]{24}', self.ota)
                and self.guide_hw == 'tof1' and re.fullmatch('[0-9a-f]{64}', self.evidence_sha256)
                and all(type(v) is int for k, v in vars(self).items()
                        if k not in ('vehicle','ota','guide_hw','evidence_sha256'))
                and self.firmware > 42 and self.ota.split(":")[1] == str(self.firmware)
                and self.upright == 1 and 0 < self.mirror < 255 and not self.mirror & 1 and self.rotation in (0, 180)
                and self.measured_at <= time.time() < self.expires_at <= self.measured_at + 30*86400
                and self.pulse_ms == 150 and 0 < self.max_travel_mm <= 150
                and 8 <= self.progress_noise_mm < self.max_travel_mm
                and 300 <= self.settle_ms <= 2000 and 0 < self.feet_error_mm <= 300)

    def matches(self, h):
        return (self.valid() and h.get('device') == self.vehicle and h.get('ota') == self.ota
                and h.get('guide_hw') == self.guide_hw and camera_rotation(h) == self.rotation
                and all(uint(h.get(k)) and h[k] == v for k, v in
                        [('guide',2), ('v',1), ('trial',0), ('camera',1),
                         ('upright',self.upright), ('mirror',self.mirror)]))


def track(found, jpeg, rotation):
    """Approximate ground contact only. Never substitute a laser return for the person's range."""
    from PIL import Image
    from depth_view import EYE, PITCH, FOCAL
    from spotter import place
    if not found or len(found) != 1:
        raise ValueError('person_count')
    name, score, x, y, r, b = found[0]
    if (name != 'person' or not .75 <= score <= 1 or not 2 <= x <= r-22 <= 296
            or not 0 <= y <= b-40 < 190 or not .25 <= (r-x)/(b-y) <= 1.8):
        raise ValueError('person_uncertain')
    point = place(found[0])
    if point['by'] != 'feet' or abs(point['degrees']) > 5 or not 0 < point['metres'] <= 2.0:
        raise ValueError('not_ahead')
    # Retain the detector's fractional row for deltas. A rounded row can jump 4 cm
    # at one boundary and report no change anywhere else inside that pixel.
    projected = 1000*EYE/math.tan(PITCH+math.atan((b-120)/FOCAL))
    safe_mm = min(round(point['metres']*1000), math.floor(projected))
    with Image.open(io.BytesIO(jpeg), formats=['JPEG']) as im:
        if im.size != (320, 240) or im.mode != 'RGB':
            raise ValueError('image')
        if rotation:
            im = im.transpose(Image.Transpose.ROTATE_180)
        patch = im.crop((x+.16*(r-x), y+.1*(b-y), r-.16*(r-x), b-.1*(b-y)))
        colours = patch.resize((4, 4), Image.Resampling.BOX).tobytes()
    return (x, y, r, b), colours, dict(degrees=point['degrees'], metres=safe_mm/1000,
                                      row_metres=point['metres'], projected_mm=projected)


def same(a, b, anchor=False):
    (x,y,r,t), colour, p = a
    (u,v,s,z), sample, q = b
    area = max(0,min(r,s)-max(x,u))*max(0,min(t,z)-max(y,v))
    diff = [abs(i-j) for i,j in zip(colour, sample)]
    return (sum(diff) <= 20*len(diff) and max(diff) <= 65 and abs(p['degrees']-q['degrees']) <= 3
            and (anchor or area >= .70*((r-x)*(t-y)+(s-u)*(z-v)-area)
                 and abs(p['row_metres']-q['row_metres']) <= .25
                 and abs(p['projected_mm']-q['projected_mm']) <= 250))


def sensors(f, now, seen):
    age = now-f['ingress_ns']+f['age_upper_ns']
    front, at = f['front']
    sonar, st = f['sonar']
    imu = f['imu'][-1]
    def fresh(t, limit):
        return uint(t) and 0 <= after(f['ms'], t) and after(f['ms'], t)*MS+age < limit*MS
    if not (0 <= f['age_upper_ns'] <= age < 150*MS and uint(f['ms'])
            and 0 <= after(f['ms'], capture_ms(f)) < 150
            and uint(front) and 1000 <= front <= 2000 and fresh(at, 100)
            and all(uint(f[k]) and f[k] == v for k,v in
                    [('imu_ok',1),('hit',0),('lean',0),('tilt',0),('front_status',0),
                     ('imu_drop',0),('vbus',0),('charging',0)])
            and len(imu) == 7 and fresh(imu[0],120) and .8 <= math.hypot(*imu[1:4]) <= 1.2
            and all(math.isfinite(v) for v in (*imu[4:], f['shake']))
            and uint(f['sonar_seen']) and f['sonar_seen'] in (0, 1)
            and (uint(sonar) and 1000 <= sonar <= 4500 and fresh(st,350)
                 if f['sonar_seen'] else not seen and [sonar, st] == [-1,0])):
        raise ValueError('sensor')


def token(s):
    return str(uuid.UUID(s)) == s and uuid.UUID(s).version == 4


class Approach:
    def __init__(self, w):
        self.w = w
        self.profile = self.digest = self.owner = self.job = self.token = self.person = None
        self.state, self.reason, self.steps = 'idle', '', 0
        self.used = set()
        self.stopping = None
        self.barrier = None
        self.incoming = None

    def load(self, path):
        self.profile = self.digest = None
        try:
            if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 65536:
                return
            raw = path.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            if digest in APPROVED:
                config = Calibration(**json.loads(raw))
                if config.valid():
                    self.profile, self.digest = config, digest
        except (OSError, ValueError, TypeError):
            pass

    def idle(self):
        if not self.owner:
            self.state, self.reason, self.steps = 'idle', '', 0
            self.person = self.token = None

    def interlock(self, now):
        w = self.w
        return (self.profile and self.digest in APPROVED and self.profile.matches(w.hello)
                and w.manual and w.home_proof and w.run_file and not w.held() and not w.cut and w.charged()
                and w.guided.linked(w, now) and w.run.split == 'bench' and not w.hello.get('trial')
                and w.hello['session'] == w.session and w.video_ws and not w.video_ws.closed
                and w.video_ws is w.video_ready and w.video_owner is w.ws
                and now-w.pad_sent < 170*MS and now-w.last_rx < 120*MS
                and not any((w.roam, w.nonstop, w.bench_hold, w.teaching, w.moving_house, w.lab and w.lab.run))
                and not any(w.last[k] for k in ('locked','hit','tilt','rest')) and w.last['imu_ok'] == 1
                and w.last['mode'] in ('WEB_BENCH','GUIDED','LOCK')
                and w.last['active'] == ('F' if w.last['mode'] == 'GUIDED' else 'STOP'))

    def ready(self, now):
        w, g = self.w, self.w.guided
        try:
            if (self.owner or self.incoming or not self.interlock(now) or w.blocked(now) or not g.check(w, now)
                    or g.intent != 'come' or not g.person or g.model != 'ready'
                    or g.changed or not g.anchor or g.anchor[0] is not w.frames[-1]
                    or not g.job.done() or self.job and not self.job.done()
                    or self.braking()):
                return False
            f = w.frames[-1]
            sensors(f, now, False)
            return bool(f['mode'] == 'WEB_BENCH' and uint(f['id']) and not still(f)
                        and g.anchor[1][2]['metres']*1000 > self.margin())
        except Exception:
            return False

    def margin(self):
        return 1000 + self.profile.feet_error_mm + self.profile.max_travel_mm

    def status(self, now):
        c = self.profile
        self.check(now)
        person = self.person and {k:self.person[k] for k in ('degrees','metres')}
        return dict(v=1, ready=self.ready(now), state=self.state, token=self.token,
                    reason=self.reason, steps=self.steps, person=person,
                    observation=self.w.guided.token if not self.owner else self.observation,
                    calibration=self.digest, vehicle=c and c.vehicle, guide=2 if c else None,
                    guide_hw=c and c.guide_hw, firmware=c and int(c.ota.split(':')[1]),
                    measured_at=c and c.measured_at, expires_at=c and c.expires_at)

    def request(self, q, now):
        w, g = self.w, self.w.guided
        self.check(now)
        try:
            op, key = q['op'], q['token']
            if not token(key) or len(q) != len(set(q)):
                if op == 'hold' and key == self.token:
                    self.stop('replay')
                return False
            if op == 'stop':
                self.used.add(key)  # also veto a delayed start
                if self.owner and key == self.token:
                    self.stop('cancelled')
                return set(q) == {'op','token'}
            fields = {'op','token','session','issued_ns'}
            fields.update({'seq'} if op == 'hold' else {'stamp','arm','intent','observation','nonce'})
            numbers = fields - {'op','token','intent','nonce','observation'}
            if (set(q) != fields or any(not re.fullmatch('[0-9]{1,20}', q[k]) for k in numbers)
                    or q['session'] != str(w.session) or not 0 <= now-int(q['issued_ns']) < LEASE):
                if op == 'hold' and key == self.token:
                    self.stop('stale')
                return False
            issued = int(q['issued_ns'])
            if op == 'hold':
                if not self.owner or key != self.token:
                    return False
                if int(q['seq']) <= self.seq or issued <= self.issued:
                    self.stop('replay')
                    return False
                self.seq, self.issued = int(q['seq']), issued
                return True
            if (op != 'start' or q['intent'] != 'come' or not re.fullmatch('[0-9a-f]{32}', q['nonce'])
                    or key in self.used or q['nonce'] in self.used or key == q['observation']):
                return False
            self.used.update((key,q['nonce']))
            if (not self.ready(now) or q['observation'] != g.token or q['arm'] != str(g.arm)
                    or not g.start <= int(q['stamp']) <= issued or now-int(q['stamp']) >= 200*MS
                    or issued <= w.paused_at):
                return False
            self.owner, self.video, self.run = w.ws, w.video_ws, w.run
            self.session, self.epoch, self.arm = w.session, g.epoch, g.arm
            self.token, self.observation = key, g.token
            self.created, self.issued, self.seq, self.last_hold = now, issued, 0, 0
            self.previous, self.origin = g.anchor
            self.target, self.person = self.origin, self.origin[2]
            self.action, self.seen = self.previous['id'], self.previous['sonar_seen']
            self.window, self.steps, self.pending = [], 0, None
            self.state, self.reason, self.serial = 'tracking', '', None
            self.deadline = self.previous['ingress_ns'] - self.previous['age_upper_ns'] + 150*MS
            g.stop('taken_over')
            w.kick.set()
            return True
        except (KeyError, ValueError, TypeError, AttributeError):
            return False

    def stop(self, reason, send=True):
        if not self.owner:
            return
        owner, self.owner = self.owner, None
        self.state, self.reason = 'stopped', reason
        self.origin = self.target = self.person = self.previous = None
        self.barrier = owner
        self.stop_id, self.confirmed = None, False
        if send:
            self.stopping = asyncio.create_task(self.emergency(owner))

    def braking(self):
        return bool(self.stopping and not self.stopping.done()
                    or self.barrier is not None and self.w.ws is self.barrier)

    def stopping_now(self):
        if self.barrier and self.w.ws is self.barrier:
            self.stop_id, self.confirmed = self.w.req+1, False

    def stop_feedback(self, m, now):
        """Require signed STOP receipt and a later fresh stationary heartbeat before another driver."""
        w = self.w
        if (w.ws is not self.barrier or not self.stop_id or m.get('session') != self.session
                or m.get('type') != 'ack' or not uint(m.get('serial'))):
            return
        if m['serial'] == self.stop_id and m.get('result') == 'stop':
            self.confirmed = True
        elif (self.confirmed and m.get('result') == 'hb' and m['serial'] == w.pad_serial > self.stop_id
              and w.pad_owner is self.barrier and 0 <= now-w.pad_sent < 170*MS
              and w.last.get('active') == 'STOP' and w.last.get('mode') == 'WEB_BENCH'
              and uint(w.last.get('arm')) and w.last['arm'] != self.arm):
            self.barrier = None
            w.paused_at = now

    async def emergency(self, owner):
        if self.w.ws is owner and not owner.closed:
            try:
                await self.w.send('STOP')
            except Exception:
                await owner.close()

    def check(self, now):
        if not self.owner:
            return False
        w = self.w
        try:
            if (not self.interlock(now) or w.ws is not self.owner or w.video_ws is not self.video
                    or w.run is not self.run or w.session != self.session or w.hello['epoch'] != self.epoch
                    or (w.last['arm'], w.last['mode']) not in self.allowed()):
                self.stop('interlock')
            elif not self.created <= now < min(self.issued+LEASE, self.deadline, self.created+15_000*MS):
                self.stop('timeout')
            elif self.pending and self.end is None and now-self.sent >= (120 if not self.accepted else 350)*MS:
                self.stop('receipt_timeout')
        except Exception:
            self.stop('interlock')
        return bool(self.owner)

    def allowed(self):
        pairs = {(self.arm, 'WEB_BENCH')}
        if self.pending:
            pairs.add((self.arm, 'GUIDED'))
            pairs.update(((self.arm+1)%2**32, mode) for mode in ('LOCK','WEB_BENCH'))
        return pairs

    def ack(self, m, now):
        if not self.check(now) or m.get('result') == 'hb' and m.get('serial') != self.serial:
            return
        if (not self.pending or self.accepted or m.get('type') != 'ack' or m.get('result') != 'accepted'
                or type(m.get('rx_us')) is not int or not 0 <= m['rx_us']-self.pending['capture_us'] < 150000
                or any(not uint(m.get(k)) or m[k] != value for k,value in
                       [('session',self.session), ('seq',self.pending['seq']),
                        ('serial',self.serial), ('id',self.action)])):
            self.stop('ack')
            return
        self.accepted = True
        self.received = (m['rx_us']//1000)%2**32

    def notice(self, m):
        if not self.owner:
            return
        if ((m.get('arm'), m.get('mode')) not in self.allowed()
                or m.get('active') != ('F' if m.get('mode') == 'GUIDED' else 'STOP')
                or m.get('hit') or m.get('tilt') or m.get('imu_ok') != 1 or m.get('lean')
                or m.get('locked') or m.get('rest')):
            self.stop('interlock')
        elif m['type'] == 'state':
            try:
                now = station.clock()
                sensors(dict(m, capture_us=m['ms']*1000, ingress_ns=now, age_upper_ns=0), now, self.seen)
                self.seen = m['sonar_seen']
                if self.pending and m.get('guide_done', {}).get('result', 'complete') != 'complete':
                    self.stop('completion')
            except Exception:
                self.stop('sensor')

    def ingress(self, m, now):
        """Veto a pending decision or a sensor fault before awaiting video storage."""
        if (m.get('fresh') != 'fresh' or m.get('gap') or self.job and not self.job.done()
                or m.get('id') != self.action):
            self.stop('stale')
            return
        try:
            sensors(dict(m, ingress_ns=now), now, self.seen)
            self.notice(m)
            if self.pending and m.get('guide_done', {}).get('result', 'complete') != 'complete':
                self.stop('completion')
        except Exception:
            self.stop('sensor')

    def frame(self, f, jpeg):
        now = station.clock()
        if not self.check(now):
            return
        try:
            if (self.job and not self.job.done() or not uint(f['seq']) or f['seq'] != self.previous['seq']+1
                    or f['session'] != self.session or f['epoch'] != self.epoch or f['gap']
                    or f['fresh'] != 'fresh' or f['jpeg_mode'] != 'RGB' or f['type'] != 'frame'
                    or not uint(f['arm']) or not uint(f['id']) or type(f['capture_us']) is not int
                    or f['capture_us'] <= self.previous['capture_us'] or self.w.video_seq != f['seq']):
                self.stop('stale')
                return
            sensors(f, now, self.seen)
            self.seen = f['sonar_seen']
            self.deadline = f['ingress_ns'] - f['age_upper_ns'] + 150*MS
            self.previous = f
            if not self.motion(f):
                self.stop('completion')
                return
            self.job = asyncio.create_task(self.detect(self.token, f, jpeg))
        except Exception:
            self.stop('sensor')

    def motion(self, f):
        if f['id'] != self.action:
            return False
        if not self.pending:
            return f['mode'] == 'WEB_BENCH' and f['active'] == 'STOP' and f['arm'] == self.arm
        if (not self.accepted or f['action_seq'] != self.pending['seq'] or f['duration'] != 150
                or not uint(f['start']) or not 0 <= after(f['start'], capture_ms(self.pending)) < 150
                or not 0 <= after(f['start'], self.received) <= 50
                or self.began is not None and self.began != f['start']):
            return False
        if f['mode'] == 'GUIDED':
            self.began = f['start']
            return (self.end is None and f['active'] == 'F' and f['arm'] == self.arm
                    and 0 <= after(f['ms'], self.began) < 150 and 'guide_done' not in f)
        done = f.get('guide_done', {})
        if (self.began is None or f['mode'] not in ('LOCK','WEB_BENCH') or f['active'] != 'STOP'
                or f['arm'] != (self.arm+1)%2**32 or not uint(f['end']) or after(f['ms'],f['end']) < 0
                or not 150 <= after(f['end'],self.began) <= 170
                or not all(uint(done.get(k)) for k in ('id','arm','seq','end'))
                or done != dict(result='complete', id=self.action, seq=self.pending['seq'],
                                arm=self.arm, end=f['end'])
                or self.end is not None and f['end'] != self.end):
            return False
        self.end, self.state = f['end'], 'settling'
        return True

    async def detect(self, key, f, jpeg):
        w = self.w
        try:
            rotation = self.profile.rotation
            found = await w.guided.worker.ask(bytes([rotation//180])+jpeg)
            point = await asyncio.to_thread(track, found, jpeg, rotation)
            if self.token != key or not self.check(station.clock()):
                return
            sensors(f, station.clock(), self.seen)
            if not same(point, self.target) or not same(point, self.origin, anchor=True):
                self.stop('changed')
                return
            self.target, self.person = point, point[2]
            mm = round(self.person['metres']*1000)
            if mm <= 1000+self.profile.feet_error_mm and self.state == 'moving':
                self.stop('near')
                return
            if self.stationary(f, mm):
                await w._approach_step(self, f)
        except Exception as exc:
            if key == self.token:
                reason = str(exc)
                self.stop(reason if reason in ('person_count','person_uncertain','not_ahead',
                                               'sensor','stale','changed') else 'failed')

    def stationary(self, f, mm):
        if self.state == 'moving' or f['ingress_ns']-f['age_upper_ns'] < self.created:
            return False
        if self.pending:
            times = [capture_ms(f), f['front'][1], *(s[0] for s in f['imu'])]
            if self.seen:
                times.append(f['sonar'][1])
            if f['mode'] == 'LOCK' or any(after(t,self.end) < self.profile.settle_ms for t in times):
                return False
        if still(f) or not 0 <= f['shake'] < .04 or self.w.last['arm'] != f['arm']:
            self.stop('unstable')
            return False
        stamps = (f['front'][1], f['imu'][-1][0])
        if self.window and any(after(t,old) <= 0 for t,old in zip(stamps,self.samples)):
            self.stop('stale')
            return False
        self.samples = stamps
        self.window.append((capture_ms(f), f['front'][0], mm,
                            self.person['projected_mm'], self.person['row_metres']))
        if len(self.window) < 5 or after(capture_ms(f),self.window[0][0]) < 300:
            return False
        _, ranges, feet, projected, rows = zip(*self.window)
        if (max(ranges)-min(ranges) > 8 or max(feet)-min(feet) > 60
                or max(projected)-min(projected) > 60 or round(1000*(max(rows)-min(rows))) > 60):
            self.stop('unstable')
            return False
        if self.pending:
            self.steps += 1
            self.arm, self.pending = f['arm'], None
            # Compare disjoint settled windows. Both independent changes must clear
            # measured noise even for their closest pair of samples. Never sum travel.
            feet_min, front_min, feet_max, front_max = self.before
            vision = feet_min - max(projected)
            laser = front_min - max(ranges)
            noise = self.profile.progress_noise_mm
            if (min(vision, laser) <= noise or abs(vision-laser) > noise
                    or max(feet_max-min(projected), front_max-min(ranges)) > self.profile.max_travel_mm):
                self.stop('no_progress')
                return False
            if max(feet) <= self.margin() and min(feet) >= 1000+self.profile.feet_error_mm:
                self.state, self.owner = 'arrived', None
                self.target = self.origin = self.previous = None
                return False
        if (min(feet) <= self.margin() or min(ranges) < 1000+self.profile.max_travel_mm
                or self.seen and f['sonar'][0] < 1000+self.profile.max_travel_mm):
            self.stop('near')
            return False
        if self.steps >= 8 or self.seq <= self.last_hold:
            self.stop('limit')
            return False
        self.before = min(projected), min(ranges), max(projected), max(ranges)
        return True

    def consume(self, f, now):
        """Only the current detector task may consume its newest frame once."""
        w = self.w
        if (not self.check(now) or self.incoming or self.job is not asyncio.current_task() or f is not self.previous
                or f is not w.frames[-1] or f['seq'] != w.video_seq or self.pending or w.blocked(now)
                or self.issued < now-150*MS or not self.window or self.seen != f['sonar_seen']):
            raise ValueError('stale')
        sensors(f, now, self.seen)
        self.last_hold = self.seq
        self.window, self.state, self.pending = [], 'moving', f
        self.accepted, self.began, self.end = False, None, None
        self.sent, self.serial, self.action = now, w.req+1, (self.action+1)%2**32

    def before_sign(self, cmd, now):
        if (not self.check(now) or self.job is not asyncio.current_task() or not self.pending
                or self.pending is not self.w.frames[-1] or cmd['serial'] != self.serial
                or cmd['seq'] != self.pending['seq'] or self.w.blocked(now)
                or now-self.issued >= 150*MS):
            raise ValueError('stale')
        sensors(self.pending, now, self.seen)
