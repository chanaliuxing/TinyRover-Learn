"""Read only fresh OTA success, then exchange public benchmark data on a fixed USB serial."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import select
import termios
import time
import tty

from serial.tools.list_ports import comports

CHUNK = 11520
READBACK = b'readback OK, waiting for reboot and RGB confirmation\n'


def frame_set():
    data = Path(__file__).resolve().parent.parent / 'data'
    rows = json.loads((data / 'manifest.json').read_text())['frames']
    if len(rows) != 38:
        raise ValueError('set size')
    result = []
    for i, r in enumerate(rows):
        rgb = (data / f'{i:03}.rgb').read_bytes()
        if r['id'] != i or len(rgb) != 230400 or hashlib.sha256(rgb).hexdigest() != r['sha256']:
            raise ValueError('input changed')
        result.append(rgb)
    return result


def port_for(mac):
    ports = [p.device for p in comports() if p.vid == 0x303a and p.pid == 0x1001
             and (p.serial_number or '').lower() == mac and p.device.startswith('/dev/cu.usbmodem')]
    if len(ports) != 1:
        raise ValueError('USB device missing or ambiguous')
    return ports[0]


class Link:
    def __init__(self, mac):
        self.mac, self.fd, self.buf = mac, None, b''
        self.connect()

    def close(self):
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
        self.fd, self.buf = None, b''

    def connect(self):
        dev = port_for(self.mac)
        self.fd = os.open(dev, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            tty.setraw(self.fd, termios.TCSANOW)
            cfg = termios.tcgetattr(self.fd)
            cfg[2] &= ~termios.HUPCL
            termios.tcsetattr(self.fd, termios.TCSANOW, cfg)
            if port_for(self.mac) != dev:
                raise ValueError('USB changed during open')
        except BaseException:
            self.close()
            raise
        print('USB attached', flush=True)

    def line(self, timeout=8):
        deadline = time.monotonic() + timeout
        while b'\n' not in self.buf:
            if time.monotonic() >= deadline:
                raise TimeoutError('USB read')
            if self.fd is None:
                try:
                    self.connect()
                except (OSError, ValueError, termios.error):
                    time.sleep(.1)
                    continue
            try:
                if not select.select([self.fd], [], [], max(0, deadline-time.monotonic()))[0]:
                    continue
                chunk = os.read(self.fd, 16384)
                if not chunk:
                    raise EOFError()
                self.buf += chunk
                if len(self.buf) > 32768:
                    self.buf = b''
            except BlockingIOError:
                continue
            except (EOFError, OSError):
                self.close()
        head, _, self.buf = self.buf.partition(b'\n')
        return head.rstrip(b'\r')

    def send(self, data):
        # Reconnect on the next read. Only the device may request a missing chunk.
        while data:
            try:
                if not select.select([], [self.fd], [], 1)[1]:
                    return
                n = os.write(self.fd, data)
                if n <= 0:
                    raise EOFError()
                data = data[n:]
            except BlockingIOError:
                continue
            except (EOFError, OSError):
                self.close()
                return


def arm(link, proof, timeout=900):
    if proof.exists() or proof.is_symlink():
        raise FileExistsError('fresh readback file required')
    print('USB ARMED, check v34 status separately before OTA', flush=True)
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if proof.is_symlink():
            raise ValueError('invalid receipt path')
        if proof.is_file():
            with proof.open('rb') as f:
                receipt = f.read(len(READBACK))
            if receipt == READBACK:
                print('READBACK OK, waiting for USB handshake', flush=True)
                return
            if not READBACK.startswith(receipt):
                raise ValueError('unexpected receipt')
        try:
            link.line(.1)  # Drain pre-test output. Never forward or persist it.
        except TimeoutError:
            pass
    raise TimeoutError('readback deadline')


MARKS = {
    b'ESP-ROM:': 'rom', b'Multicore app': 'application', b'Found 8MB PSRAM': 'psram-detected',
    b'SPI SRAM memory test OK': 'psram-tested', b'Calling app_main': 'main',
    b'Guru Meditation Error': 'panic', b'assert failed': 'assertion', b'abort()': 'abort',
    b'Brownout': 'power', b'Watchdog': 'watchdog', b'watchdog': 'watchdog',
    b'Failed to init external RAM': 'psram-failure', b'Serial/JTAG': 'usb',
    b'PSRAM chip is not connected': 'psram-line', b'PSRAM ID read error': 'psram-id',
    b'SPI SRAM memory test fail': 'psram-test-failure', b'VD38 QUAD80': 'quad-80mhz',
    b'VD38 SAFE': 'motor-low', b'VD38 DRIVER': 'driver', b'VD38 TRIAL': 'trial', b'VD38 RAM': 'ram',
}


def report(line):
    for k, name in MARKS.items():
        if k in line:
            print('stage', name, flush=True)
            break
    if line.startswith(b'VD38 ERR '):
        reason = line[9:]
        if reason not in b'driver partition trial psram-init psram-size build handshake rx sha256 rgb landmarks ack'.split():
            reason = b'unknown'
        raise RuntimeError('test failure ' + reason.decode())


def result(payload, i, gallery, rgb):
    try:
        row = json.loads(payload)
        vec = row['feature']
        boxes = row['boxes']
        if (row['id'] != i or not (0 < row['detect_ms'] <= row['ms'] < 14000)
                or not isinstance(boxes, list) or len(boxes) > 100
                or not all(isinstance(b, list) and len(b) == 6 and all(math.isfinite(x) for x in b)
                           and 0 <= b[4] <= 1 and (b[5] == -1 if i < 18 else 0 <= b[5] < 80)
                           for b in boxes)):
            raise ValueError()
        sim = None
        if vec is not None:
            if i >= 18 or not (0.95 < math.hypot(*vec) < 1.05):
                raise ValueError()
            if i < 4:
                gallery[i] = vec
            else:
                sim = [None if ref is None else sum(a*b for a,b in zip(ref,vec,strict=True)) for ref in gallery]
        item = {k:row[k] for k in ('id','ms','detect_ms','boxes')}
        item.update(sha256=hashlib.sha256(rgb).hexdigest(), similarity=sim)
        return item
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ValueError('invalid measurement') from None


def run(link, frames, out):
    end = time.monotonic() + 46
    while time.monotonic() < end:
        line = link.line(max(0, end-time.monotonic()))
        if line == b'VD38 READY':
            break
        report(line)
    else:
        raise TimeoutError('handshake')
    print('USB READY', flush=True)
    link.send(b'VD38 GO\n')
    gallery = [None] * 4
    results = []
    partial = out.with_suffix('.partial')
    i = high = 0
    end = time.monotonic() + 20
    while time.monotonic() < end:
        line = link.line(max(0, end-time.monotonic()))
        if line == b'VD38 END' and i == len(frames):
            partial.replace(out)
            print('all 38 received, check original slot with OTA status', flush=True)
            return
        if line == b'VD38 READY' and not i and not high:
            link.send(b'VD38 GO\n')
        elif line.startswith(b'VD38 GET '):
            try:
                idx, off = map(int, line[9:].split())
            except ValueError:
                continue
            if i >= len(frames) or idx != i or not max(0,high-CHUNK) <= off <= high or off >= len(frames[i]):
                raise ValueError('frame order')
            high = (off // CHUNK + 1) * CHUNK
            link.send(frames[i][off:high])
            end = time.monotonic() + 16
        elif line.startswith(b'VD38 ROW '):
            if i and not high:
                # A disconnected USB link may have lost the previous acknowledgement.
                link.send(f'ACK {i-1}\n'.encode())
                continue
            if i >= len(frames) or high != len(frames[i]):
                raise ValueError('incomplete frame')
            item = result(line[9:], i, gallery, frames[i])
            results.append(item)
            partial.write_text(json.dumps(results,allow_nan=False))
            link.send(f'ACK {i}\n'.encode())
            print('frame', i, 'ms', item['ms'], 'boxes', len(item['boxes']), flush=True)
            i += 1
            high = 0
            end = time.monotonic()+16
        else:
            report(line)
    raise TimeoutError('transfer')


if __name__ == '__main__':
    arg = argparse.ArgumentParser()
    arg.add_argument('--mac', required=True, help='USB serial matching live authenticated rover ARP')
    arg.add_argument('--run', action='store_true', help='arm before OTA, check status separately')
    arg.add_argument('--readback', type=Path, help='new, initially absent push receipt')
    arg.add_argument('--out', type=Path, default=Path('esp.json'))
    args = arg.parse_args()
    frames = frame_set()
    if args.out.exists() or args.out.with_suffix('.partial').exists():
        raise FileExistsError('output exists')
    if not args.run:
        print(port_for(args.mac.lower()), '38 frames checked')
    else:
        if not args.readback or args.readback.exists() or args.readback.is_symlink():
            arg.error('need a new --readback path')
        link = Link(args.mac.lower())
        try:
            arm(link, args.readback)
            run(link, frames, args.out)
        finally:
            link.close()
