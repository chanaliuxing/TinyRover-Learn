"""Read-only Home observations. No actuator interface, even with guide:1."""
import asyncio
from collections import deque
import math
from pathlib import Path
import re
from statistics import median
import sys

from drive_labels import after, capture_ms
from policy import camera_rotation
from station import FRAME_MAX_AGE_NS, clock

MS = 1_000_000
WINDOW = 4000*MS
TOKEN = re.compile('[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')


def uint(x):
    return type(x) is int and 0 <= x <= 0xffffffff


def still(m):
    """Require fresh inertial data and a reported stationary rover."""
    now = m['ms']
    if not uint(now) or not 0 <= after(now, capture_ms(m)) < 150:
        return 'clock'
    if (m['mode'] not in ('LOCK', 'WEB_BENCH') or m['active'] != 'STOP' or m['imu_ok'] != 1
            or m['hit'] or m['tilt'] or m['lean']):
        return 'not_still'
    imu = m['imu']
    if not imu or not uint(imu[-1][0]) or not 0 <= after(now, imu[-1][0]) <= 45:
        return 'imu'
    for at, ax, ay, az, gx, gy, gz in imu:
        if (not uint(at) or not .94 <= math.hypot(ax, ay, az) <= 1.06
                or not math.hypot(gx, gy, gz) <= 5):
            return 'not_still'


def ranges(m, age, now):
    valid, reason = {}, ''
    for key, status, lo, hi in (('front', 0, 40, 2000), ('rear', 11, 30, 1200)):
        pair = m.get(key)
        if not isinstance(pair, list) or len(pair) != 2:
            reason = 'range_invalid'
            continue
        mm, at = pair
        code = m.get(key+'_status')
        if not uint(code) or code != status or not uint(mm) or not lo <= mm <= hi or not uint(at):
            reason = 'range_invalid'
            continue
        elapsed = after(m['ms'], at)
        deadline = now + 220*MS - age - elapsed*MS
        if elapsed < 0 or deadline <= now:
            reason = 'range_stale'
            continue
        valid[key] = (mm, deadline)
    if not reason and abs(after(m['front'][1], m['rear'][1])) > 100:
        reason = 'range_skew'
    return valid, reason


def obstacle(m, valid):
    sonar, at = m['sonar']
    return (('front' in valid and valid['front'][0] < 800)
            or (uint(sonar) and 0 < sonar < 800 and uint(at) and 0 <= after(m['ms'], at) < 350))


class Windows:
    """Consecutive stationary windows. Conditional two-plane displacement only."""
    def __init__(self):
        self.origin = self.previous = self.distance = None
        self.points = []
        self.count = 0
        self.until = 0
        self.minimum_front = self.maximum_rear = None

    def add(self, m, target):
        stamps = (m['front'][1], m['rear'][1])
        if self.previous:
            changes = [after(a, b) for a, b in zip(stamps, self.previous)]
            if min(changes) < 0:
                return 'range_reversed'
            if not min(changes):
                return  # Repeated timestamps are not new evidence.
        self.previous = stamps
        self.count += 1
        self.points.append((m['front'][0], m['rear'][0]))
        if len(self.points) < 5:
            return
        columns = list(zip(*self.points))
        self.points.clear()
        if any(max(c)-min(c) > 30 for c in columns):
            return 'unstable'
        self.minimum_front, self.maximum_rear = min(columns[0]), max(columns[1])
        front, rear = map(median, columns)
        if self.origin is None:
            if target and (min(columns[0])-target < 800 or max(columns[1])+target > 1200):
                return 'insufficient_range'
            self.origin = front, rear
        else:
            a, b = self.origin[0]-front, rear-self.origin[1]
            if abs(a-b) > 45:
                return 'disagreement'
            self.distance = (a+b)/2


class Guided:
    """One observer, confined to Watch's event loop. Only the subprocess sees JPEG bytes."""
    def __init__(self, now=clock):
        self.now = now
        self.model, self.worker, self.job = 'missing', None, None
        self.recent = deque(maxlen=512)
        self.owner = self.reason = self.token = self.person = None
        self.anchor = None
        self.changed = False
        self.windows = Windows()
        self.valid, self.range_reason = {}, ''

    async def load(self, path):
        try:
            if not path.is_file():
                return
            self.model = 'loading'
            from spotter import Spotter
            self.worker = Spotter(sys.executable)
            self.worker.command = [sys.executable, '-B', str(Path(__file__).with_name('guided_person.py')), str(path)]
            await self.worker.start()
            self.model = 'ready' if self.worker.ready else 'failed'
        except Exception:
            self.model = 'failed'

    def stop(self, reason):
        if self.owner is not None:
            self.owner = self.video = self.run = self.person = None
            self.anchor = None
            self.changed = False
            self.windows.distance = None
            if reason in ('invalid_frame', 'disconnected', 'stale', 'expired', 'cancelled', 'busy', 'not_still'):
                self.valid.clear()
            self.reason = reason

    def linked(self, w, now):
        """May request observation only. Resting video has a one-second HB period."""
        resting = (w.rest_ws is w.ws and w.last.get('rest') == 1
                   and (self.owner is None or self.deadline is None))
        return bool(w.ws and not w.ws.closed and w.run and w.split_video() and w.pad_owner is w.ws
                    and uint(w.session) and w.session and uint(w.last.get('arm'))
                    and 0 < w.pad_sent <= w.last_rx <= now and w.last_rx-w.pad_sent < 200*MS
                    and now-w.pad_sent < (1300 if resting else 300)*MS)

    def check(self, w, now):
        if self.owner is None:
            return False
        if (not self.linked(w, now) or w.ws is not self.owner or w.run is not self.run or self.session != w.session
                or self.arm != w.last.get('arm') or self.epoch != w.hello.get('epoch')
                or self.video is not None and (w.video_ws is not self.video or self.video.closed)):
            self.stop('disconnected')
        elif w.roam or w.nonstop or w.bench_hold or w.teaching or w.last.get('active') != 'STOP':
            self.stop('busy')
        elif not self.start <= now < self.start + WINDOW:
            self.stop('expired')
        elif self.deadline and now >= self.deadline:
            self.stop('stale')
        elif self.person and now >= self.person_deadline:
            self.stop('person_stale')
        return self.owner is not None

    def status(self, w, now):
        active = self.check(w, now)

        def reading(key):
            value, until = self.valid.get(key, (None, 0))
            if (now < until and self.session == w.session and self.epoch == w.hello.get('epoch')
                    and self.arm == w.last.get('arm') and w.ws and not w.ws.closed):
                return value
        front, rear = reading('front'), reading('rear')
        return dict(executed=False, token=self.token, state='observing' if active else 'stopped' if self.reason else 'idle',
                    reason=self.reason or '', model=self.model, person=self.person, front_mm=front, rear_mm=rear,
                    range_reason=self.range_reason,
                    distance_mm=self.windows.distance if front and rear and now < self.windows.until else None,
                    samples=self.windows.count, reference_confirmed=False)

    def request(self, w, q, now):
        intent = q.get('intent')
        fields = {'token', 'issued_ns', 'stamp', 'session', 'arm', 'intent'}
        if intent == 'forward':
            fields.add('distance_mm')
        if intent == 'stop':
            fields.add('target_token')
        if (len(q) != len(fields) or set(q) != fields or intent not in ('forward', 'come', 'stop')
                or not TOKEN.fullmatch(q['token']) or intent == 'stop' and not TOKEN.fullmatch(q['target_token'])
                or any(not re.fullmatch('[0-9]{1,20}', q[k]) for k in fields-{'token','target_token','intent'})):
            return 'invalid'
        target = int(q.get('distance_mm', 0))
        if intent == 'forward' and not 1 <= target <= 1000:
            return 'invalid'
        if (not 0 <= now-int(q['issued_ns']) < 3000*MS or not 0 <= now-int(q['stamp']) < 200*MS
                or q['session'] != str(w.session) or q['arm'] != str(w.last.get('arm'))):
            return 'expired_request'
        if any(token == q['token'] for _, token in self.recent):
            return 'replay'
        if intent == 'stop' and (not self.check(w, now) or self.token != q['target_token']):
            return 'target_mismatch'
        if len(self.recent) == self.recent.maxlen and now-self.recent[0][0] < 3000*MS:
            if intent != 'stop':
                return 'busy'
        else:
            self.recent.append((now, q['token']))
        if intent == 'stop':
            self.stop('cancelled')
            return 'cancelled'
        if self.check(w, now):
            return 'busy'
        if not self.linked(w, now):
            return 'disconnected'
        self.owner, self.run, self.session = w.ws, w.run, w.session
        self.arm, self.epoch = w.last['arm'], w.hello['epoch']
        self.token, self.intent, self.target = q['token'], intent, target
        self.start, self.video, self.deadline = now, w.video_ws, None
        self.reason, self.windows = None, Windows()
        self.valid, self.range_reason = {}, ''
        if intent == 'come' and self.model != 'ready':
            self.stop('model_'+self.model)
        self.check(w, now)
        capability = w.hello.get('guide')
        return 'not_authorized' if type(capability) is int and capability in (1,2) else 'firmware_unsupported'

    def frame(self, w, m, jpeg):
        try:
            now = self.now()
            if not self.check(w, now):
                return
            age = now-m['ingress_ns']+m['age_upper_ns']
            if (m['fresh'] != 'fresh' or m['gap'] or m['jpeg_mode'] != 'RGB'
                    or m['session'] != self.session or m['arm'] != self.arm or m['epoch'] != self.epoch
                    or w.video_owner is not self.owner or w.video_ws is not w.video_ready
                    or not w.video_ws or w.video_ws.closed or not 0 <= m['age_upper_ns'] <= age < FRAME_MAX_AGE_NS):
                self.stop('stale')
                return
            if now-age < self.start:  # discard a frame already in flight when the request arrived
                return
            self.video = w.video_ws
            self.deadline = now-age+FRAME_MAX_AGE_NS
            if not self.linked(w, now):
                self.stop('disconnected')
                return
            reason = still(m)
            if reason:
                self.stop(reason)
                return
            self.valid, reason = ranges(m, age, now)
            if obstacle(m, self.valid):
                self.stop('obstacle')
                return
            # One invalid reference ends the distance trial, not the independent camera check.
            if not self.range_reason:
                before = self.windows.count
                self.range_reason = reason or self.windows.add(m, self.target) or ''
                if self.windows.count > before and not self.windows.points:
                    self.windows.until = min(end for _, end in self.valid.values())
            if self.range_reason:
                self.windows.distance = None
                if self.intent == 'forward':
                    self.stop(self.range_reason)
                    return
            if self.intent == 'come' and (self.job is None or self.job.done()):
                self.job = asyncio.create_task(self.detect(w, self.windows, jpeg, self.deadline, m))
        except Exception:
            self.stop('invalid_frame')

    async def detect(self, w, generation, jpeg, deadline, frame):
        try:
            from spotter import HIDDEN_ROW, SURE, place
            if self.windows is not generation or not self.check(w, self.now()):
                return
            rotation = int(camera_rotation(w.hello) == 180)
            found = await self.worker.ask(bytes([rotation])+jpeg)
            if self.windows is not generation or not self.check(w, self.now()):
                return
            if self.now() >= deadline:
                self.stop('person_stale')
            elif found is None:
                self.model = 'failed'
                self.stop('model_failed')
            elif len(found) != 1 or found[0][1] < SURE or found[0][5] >= HIDDEN_ROW:
                self.stop('person_uncertain')
            else:
                point = place(found[0])  # never pass the laser as a person's distance
                previous = self.person
                if (point['by'] != 'feet' or previous and
                        (abs(point['degrees'] - previous['degrees']) > 8
                         or abs(point['metres'] - previous['metres']) > .30)):
                    self.stop('person_uncertain')
                else:
                    self.person = dict(degrees=point['degrees'], metres=point['metres'])
                    self.person_deadline = deadline
                    if w.approach.profile:
                        from approach import track, same
                        try:
                            anchor = await asyncio.to_thread(track, found, jpeg, rotation)
                        except ValueError:
                            if self.windows is generation:
                                self.changed = True
                            return
                        if self.windows is generation and self.check(w, self.now()):
                            if self.anchor and (self.anchor[0]['seq']+1 != frame['seq']
                                                or not same(self.anchor[1], anchor)):
                                self.changed = True
                            self.anchor = frame, anchor
        except Exception:
            if self.windows is generation:
                self.stop('model_failed')
