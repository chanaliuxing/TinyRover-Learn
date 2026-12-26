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

PREVIEW = """<!doctype html><html lang="zh-CN"><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>TinyRover · Mac</title>
<style>
body{max-width:900px;background:#10191e;color:#e6eff1;margin:auto;padding:4vw;font:16px system-ui}
header,section,#power{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
header,section{justify-content:space-between}
h2{font-size:22px;margin:12px 0}
b,#power{color:#65e1bc}
#power{font-weight:600;font-variant-numeric:tabular-nums;gap:8px}
#power[data-level=low]{color:#ffcf62}#power[data-level=critical]{color:#ff8178}
#power[data-level=unknown]{color:#a8b9c1}
section{color:#b9cbd2;margin:14px 0}
img{width:100%;border-radius:18px}
button{background:#1c2b32;color:inherit;border:1px solid #40535d;border-radius:10px;padding:8px 12px}
</style>
<header><h2>TinyRover · Mac</h2><span id=power data-level=unknown>电量 —</span></header>
<section><b>仅观察</b><span id=s>等待连接</span>
<button onclick="pic.style.transform=pic.style.transform?'':'rotate(180deg)'">旋转 180°</button></section>
<img hidden id=pic alt="CoreS3 实时画面">
<script>
const pic=document.getElementById('pic'), s=document.getElementById('s'), power=document.getElementById('power');
function showPower(h){
  const pct=Number(h?.get('X-Battery-Pct')??-1), valid=Number.isInteger(pct)&&pct>=0&&pct<=100;
  const charging=h?.get('X-Charging'), input=h?.get('X-Vbus');
  const state=charging==='1'?'⚡ 充电中':charging!=='0'?'充电状态未知':
    input==='1'?'已接电，未充电':input==='0'?'电池供电':'未充电';
  power.dataset.level=!valid?'unknown':pct<=10?'critical':pct<=20?'low':'normal';
  power.textContent='电量 '+(valid?pct+'%':'—')+(h?' · '+state:'');
}
let last='';
async function poll(){
  let wait=0;
  try{
    const r=await fetch('/frame?after='+last,{signal:AbortSignal.timeout(800)});
    if(!r.ok)throw Error();
    const u=URL.createObjectURL(await r.blob());
    URL.revokeObjectURL(pic.src);pic.src=u;last=r.headers.get('X-Seq');pic.hidden=false;
    showPower(r.headers);
    s.textContent=(r.headers.get('X-Mode')==='RGB'?'彩色':'灰度')+' · CoreS3  #'+last+'　'+r.headers.get('X-Action');
  }catch{
    wait=100;pic.hidden=true;showPower(null);s.textContent='等待 CoreS3 新画面';
  }
  setTimeout(poll,wait);
}
poll();
</script></html>"""


def power_headers(frame):
    battery = frame.get('battery')
    pct = -1
    if isinstance(battery, list) and len(battery) == 2:
        level, mv = battery
        if type(level) is int and 0 <= level <= 100 and type(mv) is int and mv > 0:
            pct = level
    result = {'X-Battery-Pct': str(pct)}
    for name, key in [('X-Charging', 'charging'), ('X-Vbus', 'vbus')]:
        value = frame.get(key)
        result[name] = str(value) if type(value) is int and value in (0, 1) else '-1'
    return result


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
            return web.Response(headers=h, content_type='text/html', text=PREVIEW)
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
        h.update(power_headers(f))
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
