import host,contextlib,io,tempfile,pathlib,json,unittest
class Fake:
    def __init__(self,frames):
        self.frames=frames
        self.lines=self.records()
    def records(self):
        yield b'VD36 READY'
        yield b'VD36 READY'
        for i,rgb in enumerate(self.frames):
            for off in range(0,len(rgb),11520):
                self.expected=rgb[off:off+11520]
                yield f'GET {i} {off}'.encode()
            yield json.dumps(dict(id=i,detect_ms=2,ms=3,boxes=[],feature=([1.,0.] if i<18 and i!=2 else None))).encode()
        yield b'VD36 END'
    def line(self,*a): return next(self.lines)
    def send(self,data):
        if data!=getattr(self,'expected',b'G'): raise ValueError('chunk')
class Protocol(unittest.TestCase):
    def test_transfer(self):
        frames=host.frame_set()
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
            p=pathlib.Path(d)/'out.json'
            host.run(Fake(frames),frames,p)
            rows=json.loads(p.read_text())
            self.assertEqual(len(rows),38)
            self.assertEqual(rows[5]['similarity'],[1.,1.,None,1.])
            self.assertNotIn('feature',p.read_text())
    def test_bad_order(self):
        frames=host.frame_set()
        link=Fake(frames)
        link.lines=iter([b'VD36 READY',b'GET 1 0'])
        with self.assertRaisesRegex(ValueError,'order'):host.run(link,frames,None)
if __name__=='__main__': unittest.main()
