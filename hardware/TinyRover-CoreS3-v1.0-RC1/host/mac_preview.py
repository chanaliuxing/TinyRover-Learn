"""Read-only local RGB monitor. No relay or drive endpoints."""
import argparse
import asyncio
import hashlib
import os
from pathlib import Path
from types import SimpleNamespace

from aiohttp import web
import station
from rover_ota import pairing

base = Path(__file__).resolve().parents[1]

class Watch(station.Station):
    def __init__(self, args, key):
        super().__init__(args, key)
        self.arrival = asyncio.Event()

    def write(self, obj):
        super().write(obj)
        if obj.get("type") == "frame":
            event, self.arrival = self.arrival, asyncio.Event()
            event.set()

    async def send(self, what, frame=None, action="STOP", src="human"):
        if what not in ("STOP","HB") or action!="STOP": raise PermissionError()
        return await super().send(what,frame,action,src)
    async def dashboard(self,req):
        if req.host not in (f"127.0.0.1:{self.preview}",f"localhost:{self.preview}") or req.method!="GET": raise web.HTTPForbidden()
        h={'Cache-Control':'no-store','X-Frame-Options':'DENY','Content-Security-Policy':"default-src 'self';img-src 'self' blob:;script-src 'unsafe-inline';style-src 'unsafe-inline';frame-ancestors 'none'"}
        if req.path=='/':
            return web.Response(headers=h,content_type='text/html',text="""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width"><title>TinyRover · Mac</title><style>body{max-width:900px;background:#10191e;color:#ddd;margin:auto;padding:4vw;font:18px system-ui}b{color:#65e1bc}img{width:100%;border-radius:18px}button{float:right;padding:8px}</style><button onclick="pic.style.transform=pic.style.transform?'':'rotate(180deg)'">旋转 180°</button><h2>TinyRover · Mac</h2><b>仅观察</b>　<span id=s>等待连接</span><p><img hidden id=pic></p><script>let last='';async function poll(){let wait=0;try{let r=await fetch('/frame?after='+last,{signal:AbortSignal.timeout(800)});if(!r.ok)throw Error();let u=URL.createObjectURL(await r.blob());URL.revokeObjectURL(pic.src);pic.src=u;last=r.headers.get('X-Seq');pic.hidden=false;s.textContent=(r.headers.get('X-Mode')==='RGB'?'彩色':'灰度')+' · CoreS3  #'+r.headers.get('X-Seq')+'　'+r.headers.get('X-Action')}catch{wait=100;pic.hidden=true;s.textContent='等待 CoreS3 新画面'}setTimeout(poll,wait)}poll()</script>""")
        if req.path!='/frame':raise web.HTTPNotFound()
        if self.frames and req.query.get("after") == str(self.frames[-1]["seq"]):
            try:
                await asyncio.wait_for(self.arrival.wait(), timeout=0.5)
            except asyncio.TimeoutError:
                raise web.HTTPServiceUnavailable()
        if not self.frames or not self.pic or station.clock()-self.frames[-1]['ingress_ns']>500000000:raise web.HTTPServiceUnavailable()
        f=self.frames[-1]
        if hashlib.sha256(self.pic).hexdigest()!=f['sha256']:raise web.HTTPServiceUnavailable()
        if not self.run or not (self.run.d / f"{f['seq']}.jpg").is_file():raise web.HTTPServiceUnavailable()
        h.update({'X-Mode':f['jpeg_mode'],'X-Seq':str(f['seq']),'X-Action':'STOP' if f.get('active')=='STOP' else 'CHECK'})
        return web.Response(body=self.pic,content_type='image/jpeg',headers=h)

async def run(key,ip,port=8765,preview=18788):
    args=SimpleNamespace(data=base/'captures',group='static',models=base/'inactive',shadow=None,teacher=None,allow_drive=False,no_remote_drive=True,manual_hold=False,split='bench')
    s=Watch(args,key)
    s.preview=preview
    for addr,p,path,cb in [(ip,port,'/rover',s.accept),('127.0.0.1',preview,'/{path:.*}',s.dashboard)]:
        app=web.Application()
        app.router.add_get(path,cb)
        runner=web.AppRunner(app,access_log=None)
        await runner.setup()
        await web.TCPSite(runner,addr,p).start()
    await asyncio.Event().wait()
if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", required=True, help="local LAN IPv4 of this Mac")
    parser.add_argument("--pair-key", required=True, type=Path)
    parser.add_argument("--data", required=True, type=Path)
    args = parser.parse_args()
    base = args.data
    asyncio.run(run(pairing(args.pair_key), args.bind))
