"""Numeric observations of firmware 34 on the existing link. No audio, storage, commands or readiness verdict."""
from weakref import ref

MS = 1_000_000
# Link.h: 210 ms between reports, 2000 ms at rest. Diagnostic only, never a control deadline.
STALE = 3000 * MS


class VoiceHealth:
    def __init__(self):
        self.owner = None

    def observe(self, ws, row, now):
        """Only authenticated frame/state metadata, after session checks. Keep no row or socket alive."""
        if row["type"] == "pad_status":    # already matched heartbeat replies, never a voice sample
            if self.owner is not None and self.owner() is ws:
                if self.ack_at is not None:
                    self.ack_gap = max(self.ack_gap or 0, now - self.ack_at)
                self.ack_at = now
            return
        # The video path can await JPEG validation and storage. Its receive clock
        # was recorded before that wait. Never revive a window that expired meanwhile.
        received = row.get("ingress_ns") if row["type"] == "frame" else now
        if (type(received) is not int or received < 0 or not 0 <= now - received < STALE
                or self.owner is not None and self.owner() is ws and received < self.last):
            self.owner = None
            return
        voice, ram, tick = row.get("voice"), row.get("ram"), row.get("ms")
        if not (type(voice) is int and 0 <= voice <= 5 and type(tick) is int and 0 <= tick < 2**32
                and isinstance(ram, list) and len(ram) == 3
                and all(type(v) is int and 0 <= v < 2**32 for v in ram)):
            self.owner = None
            return
        if (self.owner is None or self.owner() is not ws or voice != self.voice
                or not 0 <= now - self.last < STALE
                or not 0 < (tick - self.tick) % (2**32) < STALE // MS):
            self.owner, self.voice, self.start = ref(ws), voice, received
            self.count = self.frames = self.max_gap = 0
            self.frame_at = self.frame_gap = self.ack_at = self.ack_gap = None
            self.min_free, _, self.min_block = ram
        else:
            self.max_gap = max(self.max_gap, received - self.last)
        self.last, self.tick, self.ram = received, tick, tuple(ram)
        self.min_free = min(self.min_free, ram[0])
        self.min_block = min(self.min_block, ram[2])
        self.count += 1
        if row["type"] == "frame":
            if self.frame_at is not None:
                self.frame_gap = max(self.frame_gap or 0, received - self.frame_at)
            self.frame_at = received
            self.frames += 1

    def summary(self, ws, now):
        if (ws is None or ws.closed or self.owner is None or self.owner() is not ws
                or not 0 <= now - self.last < STALE):
            return None
        return dict(voice=self.voice, ram=self.ram, min_free=self.min_free, min_block=self.min_block,
                    span_ms=(self.last - self.start) // MS, age_ms=(now - self.last) // MS,
                    samples=self.count, max_gap_ms=self.max_gap // MS, frames=self.frames,
                    ack_age_ms=None if self.ack_at is None else (now - self.ack_at) // MS,
                    max_ack_gap_ms=None if self.ack_gap is None else self.ack_gap // MS,
                    max_frame_gap_ms=None if self.frame_gap is None else self.frame_gap // MS)
