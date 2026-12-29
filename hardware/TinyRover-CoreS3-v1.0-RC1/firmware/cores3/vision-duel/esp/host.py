"""Consume one pending trial's USB results. Never flashes, signs, or resets the rover."""
import argparse, hashlib, json, math, os, select, subprocess, termios, time, tty
from pathlib import Path
from serial.tools.list_ports import comports

def frame_set():
    data=Path(__file__).resolve().parent.parent/'data'
    rows=json.loads((data/'manifest.json').read_text())['frames']
    if len(rows)!=38: raise ValueError('set size')
    result=[]
    for i,r in enumerate(rows):
        rgb=(data/f'{i:03}.rgb').read_bytes()
        if r['id']!=i or len(rgb)!=230400 or hashlib.sha256(rgb).hexdigest()!=r['sha256']:
            raise ValueError('input changed')
        result.append(rgb)
    return result

def port_for(mac):
    ports=[p.device for p in comports() if p.vid==0x303a and p.pid==0x1001
           and (p.serial_number or '').lower()==mac and p.device.startswith('/dev/cu.usbmodem')]
    if len(ports)!=1: raise ValueError('USB device missing or ambiguous')
    return ports[0]

class Link:
    def __init__(self, fd):
        self.fd,self.buf=fd,b''
    def line(self, timeout=8):
        deadline=time.monotonic()+timeout
        while b'\n' not in self.buf:
            if len(self.buf)>16384 or not select.select([self.fd],[],[],max(0,deadline-time.monotonic()))[0]:
                raise TimeoutError('USB read')
            chunk=os.read(self.fd,16384)
            if not chunk: raise EOFError('port closed')
            self.buf+=chunk
        head,_,self.buf=self.buf.partition(b'\n')
        if head.startswith(b'ERR '): raise RuntimeError('test rejected frame or transfer')
        return head.rstrip(b'\r')
    def send(self,data):
        while data:
            if not select.select([],[self.fd],[],2)[1]: raise TimeoutError('USB write')
            n=os.write(self.fd,data)
            if n<=0: raise EOFError('USB write')
            data=data[n:]

def run(link,frames,out):
    end=time.monotonic()+28
    while time.monotonic()<end:
        if link.line(max(0,end-time.monotonic()))==b'VD36 READY': break
    else: raise TimeoutError('handshake')
    link.send(b'G')
    gallery=[None]*4
    results=[]
    for i,rgb in enumerate(frames):
        for off in range(0,len(rgb),11520):
            req=link.line()
            while not i and not off and req==b'VD36 READY': req=link.line()
            if req!=f'GET {i} {off}'.encode(): raise ValueError('frame order')
            link.send(rgb[off:off+11520])
        row=json.loads(link.line(14))
        vec=row.pop('feature')
        if row['id']!=i or not (0 < row['detect_ms']<=row['ms']<14000):
            raise ValueError('invalid measurement')
        sim=None
        if vec is not None:
            if i>=18 or not (0.95<math.hypot(*vec)<1.05): raise ValueError('feature')
            if i<4: gallery[i]=vec
            else: sim=[None if ref is None else sum(a*b for a,b in zip(ref,vec,strict=True)) for ref in gallery]
        item={k:row[k] for k in ('id','ms','detect_ms','boxes')}
        item.update(sha256=hashlib.sha256(rgb).hexdigest(),similarity=sim)
        results.append(item)
        partial=out.with_suffix('.partial')
        partial.write_text(json.dumps(results,allow_nan=False))
        print('frame',i,'ms',row['ms'],'boxes',len(row['boxes']),flush=True)
    if link.line()!=b'VD36 END': raise ValueError('missing completion')
    partial.replace(out)
    print('all 38 received, check original slot with OTA status',flush=True)

if __name__=='__main__':
    arg=argparse.ArgumentParser()
    arg.add_argument('--mac',required=True,help='USB serial matching live authenticated rover ARP')
    arg.add_argument('--run',action='store_true',help='only after OTA readback/reboot')
    arg.add_argument('--out',type=Path,default=Path('esp.json'))
    args=arg.parse_args()
    frames=frame_set()
    if args.out.exists() or args.out.with_suffix('.partial').exists(): raise FileExistsError('output exists')
    dev=port_for(args.mac.lower())
    print(dev,'38 frames checked',flush=True)
    if args.run:
        fd=os.open(dev,os.O_RDWR|os.O_NOCTTY|os.O_NONBLOCK)
        try:
            tty.setraw(fd,termios.TCSANOW)
            cfg=termios.tcgetattr(fd)
            cfg[2]&=~termios.HUPCL
            termios.tcsetattr(fd,termios.TCSANOW,cfg)
            run(Link(fd),frames,args.out)
        finally: os.close(fd)
