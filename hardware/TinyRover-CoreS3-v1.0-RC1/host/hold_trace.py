"""Bounded evidence for one press. Read-only: nothing here can drive or extend a hold."""
import socket
import struct
import sys
from collections import deque

FLUSH_NS = 400_000_000   # keep listening for late ACKs after the press ended


def tcp_counters(sock):
    """Kernel view of the control socket, or None where it is not available.

    Sampled only when a press begins and after it ended, never while sending: a
    kernel call on the renewal path could itself delay a renewal.
    """
    if sys.platform != "darwin" or sock is None:
        return None
    try:
        # struct tcp_connection_info, <netinet/tcp.h>
        raw = sock.getsockopt(socket.IPPROTO_TCP, 0x106, 112)
        if len(raw) < 112:
            return None
        return dict(srtt_ms=struct.unpack_from("=I", raw, 44)[0],
                    resent=struct.unpack_from("=Q", raw, 104)[0])
    except (OSError, struct.error, AttributeError):
        return None


class HoldTrace:
    def __init__(self, hold, session, now, tcp):
        self.hold, self.session, self.begin = hold, session, now
        self.ended = None
        self.sent = 0
        self.rows = deque(maxlen=32)   # serial, sent, rover rx_us, ack, result
        self.first_tcp = tcp
        self.host_late = 0
        self.last_send = self.last_rx = None
        self.max_send_gap = self.max_rx_gap = 0

    def send(self, serial, now):
        self.sent += 1
        if self.last_send is not None:
            self.max_send_gap = max(self.max_send_gap, now-self.last_send)
        self.last_send = now
        self.rows.append([serial, now, None, None, None])

    def ack(self, m, now):
        for row in reversed(self.rows):
            if row[0] == m.get("serial"):
                if row[3] is not None:
                    return
                row[2:] = [m.get("rx_us"), now, m.get("result")]
                break
        else:
            return
        rx = m.get("rx_us")
        if type(rx) is int:
            if self.last_rx is not None:
                self.max_rx_gap = max(self.max_rx_gap, rx-self.last_rx)
            self.last_rx = rx

    def summary(self, tcp):
        last, first = tcp, self.first_tcp
        ms = lambda t: None if t is None else round((t-self.begin)/1e6, 1)
        return dict(type="hold_trace", session=self.session, gesture=self.hold.gesture,
                    action=self.hold.action, sent=self.sent, held_ms=ms(self.ended),
                    max_send_gap_ms=round(self.max_send_gap/1e6, 1),
                    max_rover_rx_gap_ms=round(self.max_rx_gap/1e3, 1),
                    resent=last["resent"]-first["resent"] if last and first else None,
                    max_host_late_ms=round(self.host_late/1e6, 1),
                    srtt_ms=last and last["srtt_ms"],
                    columns=["serial", "sent_ms", "rover_rx_us", "ack_ms", "result"],
                    rows=[[r[0], ms(r[1]), r[2], ms(r[3]), r[4]] for r in self.rows])
