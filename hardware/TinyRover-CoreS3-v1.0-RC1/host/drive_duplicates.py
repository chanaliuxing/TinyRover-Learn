"""Thin only visually stable, confirmed room driving. Never change the live picture or the telemetry."""
import io
from collections import deque

from PIL import Image, ImageChops, ImageStat

from photo_kinds import NEAR_MM
from standing import BACK, S

PRE = 900_000_000      # Roam::eyeFresh = 700 ms plus transmission
EDGE = 450_000_000
ANCHOR = 180_000_000
LIMIT = 96       # validated JPEG < 65,000 bytes. At capacity keep new pictures on disk.


def compare(folder, jpeg, previous):
    """Worker only. A local change (even a small obstacle) vetoes a low average difference."""
    for name in ('kinds.json', 'labels.json', 'TEACHING'):
        try:
            (folder / name).lstat()
        except FileNotFoundError:
            continue
        except OSError:
            return None, False
        return None, False
    with Image.open(io.BytesIO(jpeg)) as image:
        thumb = image.resize((80, 60), Image.Resampling.BOX)
    if previous is None:
        return thumb, False
    diff = ImageChops.difference(previous, thumb)
    same = max(high for low, high in diff.getextrema()) <= 16 and max(ImageStat.Stat(diff).mean) <= 1.5
    return thumb, same


def ordinary(row):
    """Gate.h status codes. Uncertain readings, close objects and manoeuvres get full rate."""
    try:
        r = row['roam']
        if (row['mode'] != 'ROAM' or row['active'] not in ('F', 'FL', 'FR', 'B', 'BL', 'BR', 'STOP')
                or row['why'] != 'roam' or row['vbus'] != 0 or row['imu_ok'] != 1
                or row['hit'] or row['tilt'] or row['lean'] or row['imu_drop']
                or r['tight'] or r['stuck'] or r['why'] or not r['run'] or not r['legs']
                or r.get('pick') or row.get('gap') or row.get('fresh') != 'fresh'):
            return False
        for side, valid, empty in (('front', 0, (2, 7)), ('rear', 11, (4, 6, 9))):
            mm, stamp = row[side]
            status = row[side + '_status']
            if ((row['ms'] - stamp) & 0xffffffff) >= 220:
                return False
            if not (mm > NEAR_MM[side] and status == valid or mm <= 0 and status in empty):
                return False
        return not 0 < row['sonar'][0] <= NEAR_MM['front']
    except (KeyError, TypeError, ValueError, IndexError):
        return False


class Driving:
    def __init__(self):
        self.pending = deque()
        self.anchor = self.action = self.marks = None
        self.until = 0

    def protect(self, now):
        """Also invalidates any comparison still running in a worker."""
        out = [(path, jpeg) for _, _, path, jpeg in self.pending]
        self.pending.clear()
        self.anchor = self.action = self.marks = None
        self.until = now + S
        return out

    def edge(self, now, seq):
        self.anchor = None
        self.until = max(self.until, now + EDGE)
        out = []
        while self.pending and (now - self.pending[-1][0] <= PRE or seq - self.pending[-1][1] <= 2):
            _, _, path, jpeg = self.pending.pop()
            out.append((path, jpeg))
        return out

    def notice(self, row, now, seq):
        """The control link can see a hazard or change of action before the camera."""
        if self.action is None:
            return []
        if row['type'] in ('state', 'pad_status'):
            if (row.get('mode') != 'ROAM' or row.get('locked') or row.get('hit') or row.get('tilt')
                    or row.get('lean') or row.get('imu_ok') != 1 or row.get('vbus')
                    or row.get('imu_drop') or row.get('why', 'roam') != 'roam'):
                return self.protect(now)
            if row['type'] == 'state':
                return self.before(dict(row, fresh='fresh', seq=seq), now)
            if row.get('active') != self.action[0]:
                return self.edge(now, seq)
        return []

    def before(self, row, now):
        """Called on the event loop before every candidate. Keep the last two views at a decision."""
        if not ordinary(row):
            return self.protect(now)
        r = row['roam']
        try:
            # Follow the look actually applied by Roam::side, not every worker response.
            # A change preserves its source picture, which may be older than this frame.
            at, left, middle, right = r['eye']
            recent = ((row['ms'] - at) & 0xffffffff) < 700 and middle >= 0
            if recent and middle <= NEAR_MM['front']:
                return self.protect(now)
            side = 0
            if recent and middle < 1500 and max(left, right) >= middle + 100:
                side = 1 if left >= right else 2
            marks = row['hit_ms'], row['tilt_ms'], r['bumps'], r['touch']
            action = (row['active'], row['arm'], row['id'], r['run'], r['at'], r['phase'], r['steer'],
                      r['legs'][-1][0], r['legs'][-1][4], recent, side, row['front_status'], row['rear_status'])
        except (TypeError, IndexError, KeyError, ValueError):
            return self.protect(now)
        if self.marks is not None and marks != self.marks:
            return self.protect(now)
        self.marks = marks
        if action != self.action:
            self.action = action
            return self.edge(now, row['seq'])
        return []

    def record(self, now, seq, path, jpeg, thumb, same):
        """Return the retained reference seq when deferring a duplicate. No two consecutive omissions."""
        while self.pending and now - self.pending[0][0] > BACK:
            self.pending.popleft()
        if (same and self.anchor and now >= self.until and now - self.anchor[0] < ANCHOR
                and seq == self.anchor[1] + 1 and len(self.pending) < LIMIT):
            self.pending.append((now, seq, path, jpeg))
            return self.anchor[1]
        self.anchor = (now, seq, thumb) if thumb is not None else None
