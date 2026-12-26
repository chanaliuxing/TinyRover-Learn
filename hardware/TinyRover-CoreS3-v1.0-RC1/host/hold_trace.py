"""Bounded evidence for one press. Read-only: nothing here can drive or extend a hold."""
import socket
import struct
import sys
from collections import deque

FLUSH_NS = 400_000_000   # keep listening for late ACKs after the press ended


def tcp_counters(sock):
    """Kernel view of the control socket, or None where it is not available.

    unacked   bytes the rover's TCP has not acknowledged yet
    resent    packets retransmitted since the connection opened
    A stall with resent increasing is the network. A stall with unacked at zero
    means the rover's TCP already had the bytes and its application was late.
    """
    if sys.platform != "darwin" or sock is None:
        return None
    try:
        # struct tcp_connection_info, <netinet/tcp.h>
        raw = sock.getsockopt(socket.IPPROTO_TCP, 0x106, 112)
        if len(raw) < 112:
            return None
        return dict(unacked=struct.unpack_from("=I", raw, 32)[0],
                    srtt_ms=struct.unpack_from("=I", raw, 44)[0],
                    resent=struct.unpack_from("=Q", raw, 104)[0])
    except (OSError, struct.error, AttributeError):
        return None


class HoldTrace:
    def __init__(self, hold, session, now, tcp):
        self.hold, self.session, self.begin = hold, session, now
        self.ended = None
        self.sent = 0
        self.rows = deque(maxlen=32)   # serial, sent, unacked, rover rx_us, ack, result
        self.first_tcp = self.last_tcp = tcp
        self.last_send = self.last_rx = None
        self.max_send_gap = self.max_rx_gap = 0

    def send(self, serial, now, tcp):
        self.sent += 1
        if self.last_send is not None:
            self.max_send_gap = max(self.max_send_gap, now-self.last_send)
        self.last_send = now
        self.last_tcp = tcp or self.last_tcp
        self.rows.append([serial, now, tcp and tcp["unacked"], None, None, None])

    def ack(self, m, now):
        for row in reversed(self.rows):
            if row[0] == m.get("serial"):
                if row[4] is not None:
                    return
                row[3:] = [m.get("rx_us"), now, m.get("result")]
                break
        else:
            return
        rx = m.get("rx_us")
        if type(rx) is int:
            if self.last_rx is not None:
                self.max_rx_gap = max(self.max_rx_gap, rx-self.last_rx)
            self.last_rx = rx

    def summary(self, tcp):
        last, first = tcp or self.last_tcp, self.first_tcp
        ms = lambda t: None if t is None else round((t-self.begin)/1e6, 1)
        return dict(type="hold_trace", session=self.session, gesture=self.hold.gesture,
                    action=self.hold.action, sent=self.sent, held_ms=ms(self.ended),
                    max_send_gap_ms=round(self.max_send_gap/1e6, 1),
                    max_rover_rx_gap_ms=round(self.max_rx_gap/1e3, 1),
                    resent=last["resent"]-first["resent"] if last and first else None,
                    srtt_ms=last and last["srtt_ms"],
                    columns=["serial", "sent_ms", "unacked", "rover_rx_us", "ack_ms", "result"],
                    rows=[[r[0], ms(r[1]), r[2], r[3], ms(r[4]), r[5]] for r in self.rows])
