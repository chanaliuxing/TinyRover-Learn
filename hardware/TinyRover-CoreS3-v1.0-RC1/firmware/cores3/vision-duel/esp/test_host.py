import contextlib
import io
import json
import os
import pathlib
import tempfile
import unittest
from unittest.mock import patch
import host


class Fake:
    def __init__(self, frames):
        self.frames = frames
        self.lines = self.records()
        self.expected = b'VD38 GO\n'

    def records(self):
        yield b'unrelated secret'
        yield b'VD38 SAFE'
        yield b'VD38 READY'
        for i, rgb in enumerate(self.frames):
            for off in range(0, len(rgb), host.CHUNK):
                self.expected = rgb[off:off+host.CHUNK]
                yield f'VD38 GET {i} {off}'.encode()
                if i == 1 and off == 0:
                    self.expected = rgb[100:host.CHUNK]
                    yield b'VD38 GET 1 100'
            self.expected = f'ACK {i}\n'.encode()
            row = dict(id=i, detect_ms=2, ms=3, boxes=[], feature=([1., 0.] if i<18 and i!=2 else None))
            yield b'VD38 ROW '+json.dumps(row).encode()
            if i == 0:
                yield b'VD38 ROW '+json.dumps(row).encode()
        yield b'VD38 END'

    def line(self,*a):
        return next(self.lines)

    def send(self,data):
        if data != self.expected:
            raise ValueError('chunk')


class Protocol(unittest.TestCase):
    def test_transfer(self):
        frames=host.frame_set()
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()) as log:
            p=pathlib.Path(d)/'out.json'
            host.run(Fake(frames),frames,p)
            rows=json.loads(p.read_text())
            self.assertEqual(len(rows),38)
            self.assertEqual(rows[5]['similarity'],[1.,1.,None,1.])
            self.assertNotIn('feature',p.read_text())
            self.assertNotIn('secret',log.getvalue())

    def test_bad_order(self):
        frames=host.frame_set()
        link=Fake(frames)
        link.lines=iter([b'VD38 READY',b'VD38 GET 1 0'])
        with self.assertRaisesRegex(ValueError,'order'):
            host.run(link,frames,pathlib.Path('unused'))

    def test_receipt(self):
        with tempfile.TemporaryDirectory() as d:
            proof=pathlib.Path(d)/'receipt'
            class Link:
                def line(self,timeout):
                    proof.write_bytes(host.READBACK)
                    return b'VD38 READY'
            host.arm(Link(),proof,1)
            with self.assertRaises(FileExistsError):
                host.arm(Link(),proof,1)

    def test_wrong_receipt(self):
        with tempfile.TemporaryDirectory() as d:
            proof=pathlib.Path(d)/'receipt'
            class Link:
                def line(self,timeout):
                    proof.write_bytes(b'failure')
            with self.assertRaisesRegex(ValueError,'receipt'):
                host.arm(Link(),proof,1)

    def test_reconnect_same_identity(self):
        # Pseudo terminals only, no device access.
        a,b=os.openpty()
        c,d=os.openpty()
        try:
            tty1,tty2=os.ttyname(b),os.ttyname(d)
            with patch.object(host,'port_for',side_effect=[tty1,tty1,tty2,tty2]) as lookup:
                link=host.Link('test')
                try:
                    os.close(a)
                    a=None
                    os.write(c,b'VD38 READY\n')
                    self.assertEqual(link.line(1),b'VD38 READY')
                    self.assertEqual([v.args for v in lookup.call_args_list],[('test',)]*4)
                finally:
                    link.close()
        finally:
            for fd in [a,b,c,d]:
                if fd is not None:
                    os.close(fd)

    def test_quad_diagnostics(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            host.report(b'PSRAM ID read error: secret')
            host.report(b'SPI SRAM memory test fail. secret')
            host.report(b'VD38 QUAD80')
            self.assertEqual(out.getvalue(),'stage psram-id\nstage psram-test-failure\nstage quad-80mhz\n')
            for failure in ('psram-init','psram-size'):
                with self.assertRaisesRegex(RuntimeError,failure):
                    host.report(b'VD38 ERR '+failure.encode())

    def test_diagnostics(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            host.report(b'Guru Meditation Error plus secret')
            self.assertEqual(out.getvalue(),'stage panic\n')
            with self.assertRaisesRegex(RuntimeError,'unknown'):
                host.report(b'VD38 ERR secret')

if __name__=='__main__':
    unittest.main()
