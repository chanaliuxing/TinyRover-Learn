"""Short, passive surveys on authenticated stationary frames. No actuator or file interface."""
import asyncio
import math
from statistics import median

import station
from approach import same, track
from drive_labels import after, capture_ms
from guided import MS, ranges, still, uint
from policy import camera_rotation

DURATION = 6000*MS
POLL = 750*MS


def summary(rows):
    """Independent device sample times. First and last groups must not overlap."""
    if not rows:
        return None
    values = [v for _,v in rows]
    first = next((i+1 for i in range(4,len(rows)) if after(rows[i][0],rows[0][0]) >= 300), None)
    last = next((i for i in range(len(rows)-5,-1,-1) if after(rows[-1][0],rows[i][0]) >= 300), None)
    enough = first is not None and last is not None and first <= last
    return dict(n=len(rows), span_ms=after(rows[-1][0],rows[0][0]),
                min_mm=math.floor(min(values)), max_mm=math.ceil(max(values)),
                median_mm=round(median(values),2), spread_mm=math.ceil(max(values)-min(values)),
                first_minus_last_mm=round(median(values[:first])-median(values[last:]),2) if enough else None)


class Survey:
    """Session-local memory, leased only by this page. The signed camera pipeline owns storage."""
    def __init__(self, w, key, mode, now):
        self.key, self.mode, self.start, self.poll = key, mode, now, now
        self.owner, self.run, self.session = w.ws, w.run, w.session
        self.epoch, self.arm = w.hello['epoch'], w.last.get('arm')
        self.video, self.previous, self.anchor, self.action = None, None, None, None
        self.samples = {k:[] for k in ('front','rear','feet')}
        self.frames = self.missing = 0
        self.state, self.vision = 'reading', 'off' if mode == 'boards' else 'waiting'

    def finish(self, reason):
        if self.state == 'reading':
            self.state = reason
            self.anchor = self.owner = self.run = self.video = None

    def active(self, w, now):
        if self.state != 'reading':
            return False
        if not self.poll <= now < self.poll+POLL:
            self.finish('expired')
        elif (w.ws is not self.owner or w.run is not self.run or self.session != w.session
              or self.epoch != w.hello.get('epoch') or self.arm != w.last.get('arm')
              or not w.guided.linked(w,now)
              or self.video and (w.video_ws is not self.video or self.video.closed)):
            self.finish('disconnected')
        elif (w.last.get('active') != 'STOP' or w.last.get('mode') not in ('LOCK','WEB_BENCH')
              or w.last.get('hit') or w.last.get('tilt') or w.last.get('imu_ok') != 1
              or w.teaching or w.roam or w.nonstop or w.bench_hold or w.moving_house
              or w.guided.owner or w.approach.owner or w.approach.braking() or w.held() or w.cut):
            self.finish('busy')
        elif now-self.start >= DURATION:
            self.finish('done' if self.frames and now-self.last < 280*MS else 'stale')
        elif self.frames and now-self.last >= 280*MS:
            self.finish('stale')
        return self.state == 'reading'

    def add(self, key, at, value):
        rows = self.samples[key]
        if rows and after(at,rows[-1][0]) == 0:
            return
        if rows and after(at,rows[-1][0]) < 0:
            self.finish('stale')
            return
        rows.append((at,value))

    def frame(self, w, f, jpeg):
        try:
            now = station.clock()
            if not self.active(w, now):
                return
            age = now-f['ingress_ns']+f['age_upper_ns']
            if (f['fresh'] != 'fresh' or f['gap'] or f['jpeg_mode'] != 'RGB'
                    or not 0 <= f['age_upper_ns'] <= age < 150*MS
                    or f['session'] != self.session or f['epoch'] != self.epoch or f['arm'] != self.arm
                    or not uint(f['id']) or self.action is not None and f['id'] != self.action
                    or w.video_owner is not self.owner or w.video_ws is not w.video_ready
                    or not w.video_ws or w.video_ws.closed or w.video_seq != f['seq']
                    or self.previous is not None and f['capture_us'] <= self.previous):
                self.finish('stale')
                return
            if now-age < self.start:
                return
            if still(f) or not 0 <= f['shake'] < .04 or f['imu_drop'] or not 0 <= after(f['ms'],f['imu'][-1][0])*MS+age < 120*MS:
                self.finish('unstable')
                return
            self.video, self.previous, self.action = w.video_ws, f['capture_us'], f['id']
            self.frames += 1
            self.last = now-age
            valid, reason = ranges(f, age, now)
            for key, (mm, deadline) in valid.items():
                if now-age-after(f['ms'],f[key][1])*MS < self.start:
                    reason = 'prior'
                    continue
                if key == 'front' and deadline-now <= 120*MS:  # same <100 ms as TOF1
                    continue
                self.add(key,f[key][1],mm)
            if reason or 'front' not in valid or valid['front'][1]-now <= 120*MS:
                self.missing += 1
            if self.mode != 'feet' or self.state != 'reading':
                return
            g = w.guided
            if g.model != 'ready':
                self.vision = 'model'
            elif g.job is None or g.job.done():
                # Same private pipe. The normal observer also waits for job.done().
                g.job = asyncio.create_task(self.detect(w, jpeg, capture_ms(f), self.last+150*MS))
        except Exception:
            self.finish('invalid')

    async def detect(self, w, jpeg, at, deadline):
        try:
            if not self.active(w, station.clock()):
                return
            rotation = camera_rotation(w.hello)
            found = await w.guided.worker.ask(bytes([rotation//180])+jpeg)
            if found is None:
                raise RuntimeError()
            point = await asyncio.to_thread(track, found, jpeg, rotation)
            now = station.clock()
            if not self.active(w, now):
                return
            if now >= deadline:
                self.vision = 'stale'
                return
            if self.anchor and not same(point, self.anchor):
                self.finish('changed')
                return
            self.anchor = point
            self.vision = 'measured'
            self.add('feet', at, point[2]['projected_mm'])
        except ValueError:
            self.vision = 'uncertain'
            if self.anchor:
                self.finish('changed')
        except Exception:
            self.vision = 'model'
            self.finish('invalid')

    def report(self):
        return dict(state=self.state, mode=self.mode, frames=self.frames, invalid_pairs=self.missing,
                    vision=self.vision, **{k:summary(v) for k,v in self.samples.items()})
