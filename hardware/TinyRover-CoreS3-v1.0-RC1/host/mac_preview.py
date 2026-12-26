"""Local RGB monitor. Optional manual bench controls, never model driving."""
from collections import deque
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
    showPower(r.headers);window.driveFrame?.(r.headers);
    s.textContent=(r.headers.get('X-Mode')==='RGB'?'彩色':'灰度')+' · CoreS3  #'+last+'　'+r.headers.get('X-Action');
  }catch{
    wait=100;pic.hidden=true;showPower(null);window.driveFrame?.(null);s.textContent='等待 CoreS3 新画面';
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
        self.manual = getattr(args, 'manual_bench', False)
        self.lab = None
        self.page = PREVIEW
        self.retired = deque(maxlen=512)
        if self.manual:
            controls = Path(__file__).with_name('mac_controls.html').read_text()
            self.page = PREVIEW.replace('<b>仅观察</b>', '<b>台架遥控</b>').replace(
                '<img hidden id=pic alt="CoreS3 实时画面">', controls.replace('TOKEN_HERE', self.ui))

    def enable_learning(self, root, python, demo=None):
        from mac_learning import Learning
        self.lab = Learning(root, python, demo)
        panel=Path(__file__).with_name('mac_learning.html').read_text().replace('TOKEN_HERE',self.ui)
        self.page=self.page.replace('</html>',panel+'</html>')

    async def accept(self, req):
        try:
            return await super().accept(req)
        finally:
            if self.lab and not self.run:
                self.lab.abort()

    def write(self, obj):
        super().write(obj)
        if self.lab and self.run:
            self.lab.ingest(self.run,obj,self.pic)
        if obj.get("type") == "frame":
            event, self.arrival = self.arrival, asyncio.Event()
            event.set()

    async def send(self, what, frame=None, action="STOP", src="human"):
        if what in ('STOP', 'HB') and action == 'STOP':
            return await super().send(what, frame, action, src)
        if not self.manual or src != 'human' or what not in ('REL', 'HOLD'):
            raise PermissionError()
        # HOLD.seq identifies a gesture, not a camera frame. Keep it separate from
        # single-pulse training labels. Firmware ACKs and RGB frames carry action id.
        self.write(dict(type='drive_hold' if what == 'HOLD' else 'drive_end',
                        session=self.session, serial=self.req+1, source=src,
                        why="released" if what=="REL" else "hold",
                        gesture=frame['seq'], arm=frame['arm'], action=action,
                        frame_seq=self.frames[-1]['seq'] if self.frames else None))
        return await super().send(what, frame, action, src)

    def on_ack(self, m, now):
        super().on_ack(m, now)
        hold = self.bench_hold
        if (self.manual and hold and m.get('seq') == hold.gesture
                and m.get('result') in ('busy', 'stale', 'locked', 'invalid')):
            self.retired.append(hold.token)
            self.bench_hold = None
            self.write(dict(type='drive_refused', gesture=hold.gesture, why=m['result']))

    def ready(self, now):
        f = self.frames[-1] if self.frames else None
        m = self.last
        return bool(self.manual and self.run and self.run.split == 'bench' and not self.cut
                    and self.ws and not self.ws.closed and m.get('mode') == 'WEB_BENCH'
                    and m.get('imu_ok') and not m.get('hit') and not m.get('tilt')
                    and 0 <= now-self.last_rx < 300_000_000
                    and f and f['arm'] == m['arm'] and f['session'] == self.session
                    and f['fresh'] == 'fresh' and f['jpeg_mode'] == 'RGB'
                    and 0 <= now-f['ingress_ns'] < 300_000_000
                    and now-f['ingress_ns']+f['age_upper_ns'] < 280_000_000)

    async def release(self):
        hold, self.bench_hold = self.bench_hold, None
        if hold:
            self.write(dict(type="drive_refused", gesture=hold.gesture, why="expired"))
            self.retired.append(hold.token)
        if hold and self.ws and not self.ws.closed:
            await self.send('REL', dict(seq=hold.gesture, arm=hold.arm))

    async def watchdog(self):
        while True:
            await asyncio.sleep(.02)
            hold, now = self.bench_hold, station.clock()
            if hold and (now-hold.seen >= 150_000_000 or not self.ready(now)
                         or hold.arm != self.last.get('arm')):
                try:
                    await self.release()
                except Exception:
                    if self.ws:
                        await self.ws.close()

    async def control(self, req):
        if (not self.manual or req.headers.get('X-Station') != self.ui
                or req.headers.get('Origin') != 'http://' + req.host):
            raise web.HTTPForbidden()
        op, token = req.query.get('op'), req.query.get('token')
        if op == 'stop':
            if self.bench_hold:
                self.retired.append(self.bench_hold.token)
            self.bench_hold = None
            if self.ws and not self.ws.closed:
                await self.send('STOP')
            return web.Response(text='ok')
        if not token or len(token) != 36:
            raise web.HTTPBadRequest()
        if op == 'release':
            self.retired.append(token)
            return await self.bench_input(req)
        now = station.clock()
        try:
            age = now - int(req.query.get('stamp', ''))
        except ValueError:
            raise web.HTTPBadRequest()
        hold = self.bench_hold
        if (token in self.retired or not self.ready(now) or not 0 <= age < 200_000_000
                or (op == 'begin' and hold)
                or (hold and (now-hold.seen >= 150_000_000 or req.query.get('a') != hold.action))):
            if hold and hold.token == token:
                await self.release()
            raise web.HTTPConflict()
        return await self.bench_input(req)

    async def dashboard(self,req):
        if req.host not in (f"127.0.0.1:{self.preview}", f"localhost:{self.preview}"):
            raise web.HTTPForbidden()
        if req.path == '/bench' and req.method == 'POST':
            return await self.control(req)
        if self.lab and (req.path in ('/learning','/reviews') or req.path.startswith('/review/')):
            return await self.lab.serve(req,self)
        if req.method != 'GET':
            raise web.HTTPForbidden()
        h={'Cache-Control':'no-store','X-Frame-Options':'DENY','Content-Security-Policy':"default-src 'self';img-src 'self' blob:;script-src 'unsafe-inline';style-src 'unsafe-inline';frame-ancestors 'none'"}
        if req.path=='/':
            return web.Response(headers=h, content_type='text/html', text=self.page)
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
        if self.manual:
            now = station.clock()
            h.update({'X-Session':str(self.session), 'X-Arm':str(f['arm']), 'X-Stamp':str(now),
                      'X-Drive':'ready' if self.ready(now) else 'locked'})
        h.update({'X-Mode':f['jpeg_mode'],'X-Seq':str(f['seq']),'X-Action':f['active'] if f.get('active') in station.ACTIONS else 'CHECK'})
        return web.Response(body=self.pic,content_type='image/jpeg',headers=h)

async def run(key,ip,port=8765,preview=18788, manual=False, learning_python=None, demo=None):
    args=SimpleNamespace(data=base/'captures',group='manual-bench' if manual else 'static',models=base/'inactive',shadow=None,teacher=None,allow_drive=False,no_remote_drive=not manual,manual_bench=manual,manual_hold=False,split='bench')
    s=Watch(args,key)
    s.preview=preview
    if learning_python:
        s.enable_learning(base/"learning",learning_python,demo)
    for addr,p,path,cb in [(ip,port,'/rover',s.accept),('127.0.0.1',preview,'/{path:.*}',s.dashboard)]:
        app=web.Application()
        app.router.add_get(path,cb)
        if addr == '127.0.0.1' and manual:
            app.router.add_post('/bench', cb)
        if p == preview and s.lab:
            app.router.add_post('/learning',cb)
            app.router.add_post('/review/{name}/labels',cb)
        runner=web.AppRunner(app,access_log=None)
        await runner.setup()
        await web.TCPSite(runner,addr,p).start()
    if s.lab:
        await asyncio.gather(s.watchdog(),s.lab.monitor(),s.lab.shadow())
    elif manual:
        await s.watchdog()
    else:
        await asyncio.Event().wait()
if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", required=True, help="local LAN IPv4 of this Mac")
    parser.add_argument("--pair-key", required=True, type=Path)
    parser.add_argument("--data", required=True, type=Path)
    parser.add_argument("--manual-bench", action="store_true", help="local hold-to-run for isolated bench tests")
    parser.add_argument("--learning-python", type=Path, help="Python with TensorFlow for the isolated learning worker")
    parser.add_argument("--demo-bundle", type=Path, help="Verified synthetic test bundle for shadow pipeline testing only")
    args = parser.parse_args()
    base = args.data
    asyncio.run(run(pairing(args.pair_key), args.bind, manual=args.manual_bench,
                    learning_python=args.learning_python, demo=args.demo_bundle))
