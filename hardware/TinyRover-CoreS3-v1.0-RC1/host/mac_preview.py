"""Local RGB monitor. Bench controls and a separately gated straight approach."""
from collections import deque
import argparse
import asyncio
import contextlib
import hashlib
import hmac
import ipaddress
import re
import secrets
import shutil
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs

from aiohttp import web
import station
from hold_trace import FLUSH_NS, HoldTrace, tcp_counters
from pairing import pairing
from roam_eyes import RoamEyes, laser_of, pack
import stalls
from standing import Standing, save
from drive_duplicates import Driving, compare
from voice_health import VoiceHealth
from guided import Guided
from approach import Approach
from measurement import Survey
from web_login import COOKIE, DAYS, Login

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
#sensors{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin:0 0 12px}
#sensors div{padding:9px 12px;background:#17262d;border-radius:10px;color:#adc3cc;font-size:14px}
#sensors output{display:block;font-size:18px;color:#65e1bc;font-weight:600;font-variant-numeric:tabular-nums}
#sensors output[data-bad]{color:#ffcf86}
#rangeNote{grid-column:1/-1;color:#ffcf86}
@media(max-width:560px){#sensors{grid-template-columns:repeat(2,1fr)}}
</style>
<header><h2>TinyRover · Mac</h2><span id=power data-level=unknown>电量 —</span></header>
<section><b>仅观察</b><span id=s>等待连接</span>
<span id=rateHint></span>
<button onclick="pic.style.transform=pic.style.transform?'':'rotate(180deg)'">旋转 180°</button></section>
<div id=sensors>
<div>车头 ToF<output id=front>—</output></div>
<div>车尾 ToF<output id=rear>—</output></div>
<div>前超声波<output id=sonar>—</output></div>
<div>IMU<output id=imu>—</output></div>
<small id=rangeNote>等待传感器数据</small></div>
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
function showSensors(h){
  const words={absent:'未采样',invalid:'无有效距离',stale:'已过期',ok:'在线',hit:'冲击',tilt:'倾斜',unknown:'—'};
  let both=true;
  for(const key of ['front','rear','sonar','imu']){
    const out=document.getElementById(key);
    const raw=h?.get('X-'+key)||'unknown';
    const good=raw==='ok'||Number(raw)>0;
    out.textContent=good&&key!=='imu'?raw+' mm':words[raw]||'—';
    out.toggleAttribute('data-bad',!good);
    if(key!=='sonar'&&!good)both=false;
  }
  const hub=h?.get('X-Hub');
  document.getElementById('rangeNote').textContent=!h?'等待传感器数据':
    hub==='0'?'S3 启动时未识别 PaHUB · CAL 不可用':
    (hub==='112'||hub==='113'?'PaHUB 0x'+Number(hub).toString(16)+' · ':'')+
    (both?'前后测距和 IMU 有数据 · 标定仍需静止检查':'传感器数据不完整 · CAL 不可用');
}
let last='';
async function poll(){
  if(document.hidden){window.driveFrame?.(null);setTimeout(poll,300);return}
  let wait=0;
  try{
    const r=await fetch('/frame?view=auto&after='+last,{signal:AbortSignal.timeout(800)});
    if(!r.ok)throw Error();
    const u=URL.createObjectURL(await r.blob());
    URL.revokeObjectURL(pic.src);pic.src=u;last=r.headers.get('X-Seq');pic.hidden=false;
    const period=r.headers.get('X-Video-Ms');
    document.getElementById('rateHint').textContent=({'0':'全速','75':'实时','200':'省电预览','1000':'待机'})[period]||'';
    showPower(r.headers);showSensors(r.headers);window.driveFrame?.(r.headers);
    s.textContent=(r.headers.get('X-Mode')==='RGB'?'彩色':'灰度')+' · CoreS3  #'+last+'　'+r.headers.get('X-Action');
  }catch{
    document.getElementById('rateHint').textContent='';
    wait=100;pic.hidden=true;showPower(null);showSensors(null);window.driveFrame?.(null);s.textContent='等待 CoreS3 新画面';
  }
  setTimeout(poll,wait);
}
poll();
</script></html>""".replace('· Mac', '· Mac' if sys.platform == 'darwin' else '· Deck')


def sensor_headers(frame):
    # Sample timestamps and frame.ms are on the same wrapping CoreS3 clock.
    hub = frame.get("hub")
    result = {"X-Hub": str(hub) if hub in (0, 112, 113) else "unknown"}
    for name, limit in (("front", 220), ("rear", 220), ("sonar", 350)):
        sample, now = frame.get(name), frame.get("ms")
        value = "unknown"
        if (isinstance(sample, list) and len(sample) == 2 and type(now) is int
                and all(type(i) is int for i in sample)):
            mm, at = sample
            if at == 0 and mm <= 0:
                value = "absent"
            elif (now - at) & 0xffffffff >= limit:
                value = "stale"
            else:
                value = str(mm) if mm > 0 else "invalid"
        result["X-" + name.capitalize()] = value
    result["X-Imu"] = ("hit" if frame.get("hit") else "tilt" if frame.get("tilt")
                       else "ok" if frame.get("imu_ok") == 1 else "stale")
    return result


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


SHARE = """<section><details><summary>其他设备访问（STATE）</summary>
<p>同一个 Wi-Fi 的手机或电脑打开 <b>ADDRESS</b>，输入密码就能用。连接没有加密，只适合自己家的 Wi-Fi。</p>
<form id=share><input type=password id=newPassword minlength=6 maxlength=128 autocomplete=new-password placeholder="新密码，至少 6 位" required>
<button>设置密码</button> <small id=shareNote role=status>改密码后，其他设备都要重新登录。</small></form></details></section>
<script>
document.getElementById('share').onsubmit=async e=>{
  e.preventDefault();const box=document.getElementById('newPassword'), note=document.getElementById('shareNote');
  try{
    const r=await fetch('/share',{method:'POST',headers:{'X-Station':'TOKEN_HERE'},body:box.value});
    note.textContent=r.ok?'设好了，其他设备现在可以登录':r.status===400?'没设成功：密码要 6 到 128 位':'没设成功，请刷新网页再试';if(r.ok)box.value='';
  }catch{note.textContent='没有收到答复，请重试'}
};
for(const t of ['pointerdown','keydown'])document.getElementById('share').addEventListener(t,e=>e.stopPropagation());
</script>"""
async def small(req, limit=2048):
    """The whole short text a page sends: no more, and not for ever."""
    try:
        async with asyncio.timeout(5):
            data = b''
            async for part in req.content.iter_any():
                data += part
                if len(data) > limit:
                    raise web.HTTPRequestEntityTooLarge(limit, len(data))
        return data.decode()
    except (TimeoutError, UnicodeDecodeError):
        raise web.HTTPBadRequest() from None


HOME = 'home'                    # whose run it is when the Deck's own page started it: a web page's tab is 8 hex digits
REST_NS = 300_000_000_000        # nobody touched the page for so long: let the rover rest


class Watch(station.Station):
    def __init__(self, args, key):
        super().__init__(args, key)
        self.arrival = asyncio.Event()
        self.session = 0               # Home may ask before the first rover has connected
        self.manual = getattr(args, 'manual_bench', False)
        self.lab = None
        self.view_at = station.clock()
        self.live_at = self.view_at - 5_000_000_000
        self.eco_at = self.view_at - 5_000_000_000
        self.used_at = self.view_at     # the last sign of a person at the page, or of driving
        self.rest_ws = None             # the link whose rover last said it rests
        self.kick = asyncio.Event()
        self.page = PREVIEW
        self.retired = deque(maxlen=512)
        self.left_tabs = deque(maxlen=512)  # a press in flight when the page went away must not start
        self.video_ws = None
        self.video_owner = None
        self.video_ready = None
        self.video_seq = 0
        self.pad_serial = 0
        self.teaching = self.floor = None
        self.sight_hold = None
        self.trace = None
        self.last_hold = self.rest_serial = self.rest_at = 0
        self.rest_owner = None
        self.pad_polled = station.clock()-2_000_000_000
        self.paused = False
        self.run_touched = (None, 0)    # its time, and when we first saw that
        self.run_file = None            # with one: whatever does not touch it every second pauses the car
        self.page_id = hashlib.sha256(self.ui.encode()).hexdigest()[:12]
        self.pad_sent = 0
        self.pad_owner = None
        self.hold_sends = deque(maxlen=12)
        self.hold_proof = (None, 0)
        self.roam = None         # a run by itself that this page wants to go on
        self.moving_house = None
        self.roam_why = self.roam_over = ''     # the car's reason for the end, and ours
        self.roam_told, self.roam_told_at = {}, 0   # its last whole report on runs, and when
        self.nonstop = None      # one press: run after run until the battery is low
        self.nonstop_why = ''
        self.login = self.lan_host = None       # opening the page from other devices
        self.home_proof = None   # on the Deck: the file that only Home and this program can read
        self.voice_health = VoiceHealth()
        self.guided = Guided()
        self.approach = Approach(self)
        self.survey = None
        self.home_seen = self.pad_polled        # when Home last saw its own page on the lit screen
        self.paused_at = 0       # nothing that was asked for before may start any more
        self.eyes = None         # RoamEyes, when a depth model is given
        self.standing, self.saving = Standing(), set()      # pictures that are not on the disk yet
        self.driving = Driving()
        self.tool_at = self.view_at - 5_000_000_000     # a program that reads pictures from the disk asked for one
        if self.manual:
            controls = Path(__file__).with_name('mac_controls.html').read_text()
            self.page = PREVIEW.replace('<b>仅观察</b>', '<b>台架遥控</b>').replace(
                '<img hidden id=pic alt="CoreS3 实时画面">', controls.replace('TOKEN_HERE', self.ui).replace('PAGE_HERE', self.page_id))

    def enable_learning(self, root, python, demo=None):
        from mac_learning import Learning
        self.lab = Learning(root, python, demo)
        panel=Path(__file__).with_name('mac_learning.html').read_text().replace('TOKEN_HERE',self.ui)
        self.page=self.page.replace('</html>',panel+'</html>')

    def split_video(self):
        hello = getattr(self, 'hello', None) or {}
        return bool(self.manual and self.run and hello.get("video_channel") == 1
                    and hello.get("video_hint") == 1)

    def heartbeat_period(self):
        # TCP repairs a lost packet only after later ones arrive. At 90 ms one lost
        # heartbeat outlasts the rover's 300 ms limit and locks it. Closer spacing
        # while a control page is open repairs it in time. No deadline changes.
        busy = self.approach.owner or self.bench_hold or not self.at_rest() or station.clock()-self.pad_polled < 2_000_000_000
        return 0.045 if self.split_video() and busy else 0.09

    def napping(self, now):
        return now - self.used_at >= REST_NS

    def slow(self):
        """The rover rests, motors locked, and nobody looks: one heartbeat a second saves power."""
        return (self.ws is not None and self.rest_ws is self.ws
                and self.video_period(station.clock()) == 65535)

    def used(self, person=True):
        if person:
            self.used_at = station.clock()
        if not self.slow():
            self.kick.set()

    async def heartbeat_wait(self):
        if not self.slow():
            return await super().heartbeat_wait()
        self.kick.clear()
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self.kick.wait(), 1)

    def closing(self):
        if self.survey:
            self.survey.finish('disconnected')
        self.approach.stop('disconnected', send=False)
        self.guided.stop('disconnected')
        self.finish_teaching('disconnect')
        self.floor = None
        # The link dropped, perhaps during a press. Keep that evidence.
        with contextlib.suppress(Exception):
            if self.trace and self.trace.session == self.session:
                if self.trace.ended is None:
                    self.trace.ended = station.clock()
                self.write(self.trace.summary(None))
        self.trace = None
        with contextlib.suppress(Exception):
            self.save_held()        # the seconds before the link was lost
            self.save_drive(self.driving.protect(station.clock()))
        self.standing = Standing()

    def needs_pictures(self, now):
        """Bypass idle thinning. Confirmed room driving has its own stricter duplicate check."""
        return bool(self.teaching or self.bench_hold or self.roam or self.nonstop or (self.lab and self.lab.run)
                    or self.hello.get('trial') or 0 <= now - self.tool_at < 4_000_000_000
                    or now < self.standing.until)

    def save_held(self):
        """Write what was held, beside everything else: neither a picture nor a command waits for it."""
        self.save_later(self.standing.take())

    def save_drive(self, some):
        if some:
            self.save_later(some)
            # A missing file after a requested restore is a real error, even though the frame was held.
            if self.run:
                self.run.pending_restore.extend(int(p.stem) for p, _ in some)

    def save_later(self, some):
        if some:
            job = asyncio.get_running_loop().run_in_executor(None, save, some)
            self.saving.add(job)
            job.add_done_callback(self.saving.discard)

    def at_rest(self, now=None):
        # The rover refuses a new press while the last one is stopping and for
        # 200 ms after. Know this from a status it sent after our last HOLD.
        if self.rest_owner is not self.ws:
            return True
        return self.rest_serial > self.last_hold and (now is None or now-self.rest_at >= 200_000_000)

    def tcp(self):
        try:
            return tcp_counters(self.ws.get_extra_info('socket'))
        except (AttributeError, RuntimeError):
            return None

    def service_trace(self, now, flush=False):
        # Diagnostics must never affect a hold, a release or STOP.
        trace = self.trace
        try:
            if trace and trace.ended is None and self.bench_hold is not trace.hold:
                trace.ended = now
            if trace and (trace.session != self.session or not self.run):
                self.trace = None
            elif trace and trace.ended is not None and (flush or now-trace.ended >= FLUSH_NS):
                self.trace = None
                self.write(trace.summary(self.tcp()))
        except Exception:
            self.trace = None

    @staticmethod
    def save_video(folder, seq, jpeg, keep=True):
        # JPEG decoding and storage must never block the control event loop.
        if station.validate_image(jpeg) != 'RGB':
            raise ValueError("RGB required")
        if seq % 30 == 1 and shutil.disk_usage(folder).free < station.KEEP_FREE:
            raise ValueError("low disk")
        if keep:
            (folder / f"{seq}.jpg").write_bytes(jpeg)
        return station.digest(jpeg)

    def ordinary_drive(self, run, m, now):
        floor = self.floor or {}
        r = m.get('roam')
        return bool(self.run is run and run.split == 'bench' and self.capture_context is None
                    and floor and self.roam and self.roam.owner is self.ws and self.roam.running
                    and not self.roam.pick
                    and self.roam.arm == m.get('arm') and isinstance(r, dict) and r.get('run') == self.roam.gesture
                    and floor.get('floor') is True and floor.get('place') in tuple('ABCDEFGHIJKLM')
                    and floor.get('scene') == 'room' and not self.teaching and not self.bench_hold
                    and not self.cut and not self.hello.get('trial') and not (self.lab and self.lab.run)
                    and now - self.tool_at >= 4_000_000_000 and len(self.saving) < 2)

    async def record_video(self, run, m, jpeg, keep, now):
        """The live path always sees the original bytes, including when the file is deferred."""
        seq, drive = m['seq'], self.driving
        if not self.ordinary_drive(run, m, now):
            if drive.action is not None:
                self.save_drive(drive.protect(now))
            return await asyncio.to_thread(self.save_video, run.d, seq, jpeg, keep)
        self.save_drive(drive.before(m, now))
        if drive.action is None or now < drive.until:
            return await asyncio.to_thread(self.save_video, run.d, seq, jpeg)
        anchor = drive.anchor
        path = run.d / f"{seq}.jpg"

        def check():
            digest = self.save_video(run.d, seq, jpeg, False)
            thumb, same = compare(run.d, jpeg, anchor[2] if anchor else None)
            if not same:
                path.write_bytes(jpeg)
            return digest, thumb, same

        digest, thumb, same = await asyncio.to_thread(check)
        # A pad report, tool or takeover may have arrived during decoding.
        if (self.ordinary_drive(run, m, now) and drive.anchor is anchor and now >= drive.until
                and drive.action is not None):
            reference = drive.record(now, seq, path, jpeg, thumb, same)
            if reference is not None:
                m.update(held=1, drive_duplicate=1, duplicate_of=reference)
                return digest
        if same:
            await asyncio.to_thread(path.write_bytes, jpeg)
        return digest

    async def accept_video(self, req):
        if req.headers.get("Origin") or not self.split_video() or not self.ws:
            raise web.HTTPForbidden()
        owner, run = self.ws, self.run
        video = web.WebSocketResponse(max_msg_size=74000, compress=False, heartbeat=8)
        await video.prepare(req)
        try:
            while self.ws is owner and self.run and not owner.closed:
                msg = await video.receive(timeout=5 if self.video_ws is not video else None)
                if msg.type != station.WSMsgType.BINARY:
                    break
                now, run = station.clock(), self.run        # `tidy` may have begun a new recording
                m, jpeg = station.unpack(self.key, msg.data)
                if (self.ws is not owner or not run or (self.video_ws is not None and self.video_ws is not video)
                        or m.get("session") != self.session or m.get("epoch") != self.hello["epoch"]
                        or m.get("type") != "frame" or not jpeg):
                    raise ValueError("wrong video session or type")
                seq = m["seq"]
                prev = self.video_seq if self.video_owner is owner else 0
                if type(seq) is not int or seq <= prev:
                    raise ValueError("old video frame")
                self.video_ws, self.video_owner = video, owner
                timing = self.timing(m, now)
                self.standing.notice(m, now)
                needed = self.needs_pictures(now)
                keep = needed or self.standing.due(now)
                for field in ('held', 'drive_duplicate', 'duplicate_of'):
                    m.pop(field, None)       # only this recorder can mark an intentional omission
                m.update(timing, gap=seq-prev-1 if prev else 0)
                if m["gap"]:
                    m["fresh"] = "gap"
                self.approach.incoming = m
                if self.approach.owner:
                    self.approach.ingress(m, now)
                try:
                    digest = await self.record_video(run, m, jpeg, keep, now)
                finally:
                    if self.approach.incoming is m:
                        self.approach.incoming = None
                if not needed and self.needs_pictures(now):     # it began to move meanwhile
                    if not keep:
                        await asyncio.to_thread(self.save_video, run.d, seq, jpeg)
                    needed = keep = True
                if self.ws is not owner or not self.run or self.video_ws is not video:
                    break
                if self.run is not run:         # `tidy` began a new recording: this picture belongs to neither
                    continue
                self.video_ready = video
                self.video_seq = seq
                m.update(jpeg_mode="RGB", ingress_ns=now, sha256=digest)
                if needed:
                    self.save_held()
                if keep:
                    self.standing.kept = now
                else:
                    m["held"] = 1
                    self.standing.hold(now, run.d / f"{seq}.jpg", jpeg)
                self.pic = jpeg
                self.frames.append(m)
                if self.approach.owner:
                    self.approach.frame(m, jpeg)
                if self.guided.owner is not None:
                    self.guided.frame(self, m, jpeg)
                if self.survey and self.survey.state == 'reading':
                    self.survey.frame(self, m, jpeg)
                self.write(m)
                if self.hello.get("trial") == 1 and m["fresh"] == "fresh":
                    self.trial_frame.set()
        except (ValueError, OSError, KeyError, TypeError, asyncio.TimeoutError) as exc:
            if self.ws is owner and self.video_ws is video:
                print("video:", type(exc).__name__, flush=True)
        finally:
            if self.video_ws is video:
                if self.survey:
                    self.survey.finish('disconnected')
                self.approach.stop('disconnected')
                self.guided.stop("disconnected")
                self.video_ws = self.video_ready = None
                self.save_drive(self.driving.protect(station.clock()))
                if self.ws is owner and self.bench_hold and self.bench_hold is not self.sight_hold:
                    await self.release("video_disconnected")
            await video.close()
        return video

    async def accept(self, req):
        try:
            return await super().accept(req)
        finally:
            if self.video_ws is not None and self.video_owner is not self.ws:
                old, self.video_ws = self.video_ws, None
                self.video_ready = None
                await old.close()
            if self.lab and not self.run:
                self.lab.abort()

    def write(self, obj):
        if self.survey and self.survey.state == 'reading':
            if (obj.get('type') == 'cmd' or obj.get('type') in ('state','pad_status') and (
                    obj.get('active') != 'STOP' or obj.get('arm') != self.survey.arm
                    or obj.get('imu_ok') != 1 or obj.get('hit') or obj.get('tilt'))):
                self.survey.finish('busy')
        if self.approach.owner and obj.get('type') in ('state','pad_status'):
            self.approach.notice(obj)
        if self.guided.owner is not None and obj.get('type') in ('state', 'pad_status'):
            if (obj.get('arm') != self.guided.arm or obj.get('active') != 'STOP'
                    or obj.get('imu_ok') != 1 or obj.get('hit') or obj.get('tilt')):
                self.guided.stop('not_still')
        if self.home_proof and obj.get('type') in ('state', 'frame', 'pad_status'):
            try:
                self.voice_health.observe(self.ws, obj, station.clock())  # before any log I/O
            except Exception:   # diagnostics never interrupt control or STOP
                self.voice_health = VoiceHealth()
        if self.run and self.manual and obj.get('type') == 'floor_context' and obj.get('floor'):
            self.run.experience = True
        super().write(obj)
        if obj.get('type') == 'cmd' and obj.get('source') == 'approach':
            # Station signs immediately after this synchronous log call. Recheck after disk I/O.
            self.approach.before_sign(obj, station.clock())
        if self.driving.action is not None:
            if obj.get('type') in ('floor_context', 'roam_end', 'drive_hold', 'teaching_start', 'roam_blind'):
                self.save_drive(self.driving.protect(station.clock()))
            elif obj.get('type') in ('state', 'pad_status'):
                self.save_drive(self.driving.notice(obj, station.clock(), self.video_seq))
        if obj.get('type') in ('state', 'frame', 'pad_status'):
            now = station.clock()
            self.standing.notice(obj, now)
            if now < self.standing.until:       # the next picture may never come
                self.save_held()
        if self.lab and self.run:
            self.lab.ingest(self.run,obj,self.pic)
        if isinstance(obj.get('roam'), dict):
            self.roam_why = str(obj['roam'].get('why', ''))
            self.roam_told, self.roam_told_at = obj['roam'], station.clock()
        if obj.get("type") == "frame":
            event, self.arrival = self.arrival, asyncio.Event()
            event.set()

    def video_period(self, now):
        if self.approach.owner:
            return 75
        # Keep the complete OTA proof window, recordings and driving at full rate.
        eco = 0 <= now - self.eco_at < 3_000_000_000
        if (self.teaching or self.bench_hold or self.roam or self.nonstop or (self.lab and self.lab.run) or
                (self.last.get('active', 'STOP') != 'STOP' and not eco) or
                (self.hello.get('trial') and now - self.run.start < 60_000_000_000)):
            self.used_at = now
            return 0
        if self.guided.owner is not None and self.guided.check(self, now):
            return 75  # Never touch Home's supervision timers, run-file or drive lease.
        if self.survey and self.survey.state == 'reading' and now-self.survey.poll < 750_000_000:
            return 75
        if self.napping(now):   # a page left open must not empty the battery
            return 65535
        if eco:                 # the rover adds one sharp picture after each step
            return 1000
        if now - self.live_at < 4_000_000_000:
            return 75
        if now - self.view_at < 4_000_000_000:
            return 200
        return 1000 if now - self.view_at < 40_000_000_000 else 65535

    def pad_clock_ok(self):
        # HOST and ROAM use the latest signed pad clock as their firmware deadline reference.
        # Never substitute an earlier reading. Zero is valid after wraparound.
        ms = self.last.get('ms')
        return type(ms) is int and 0 <= ms <= 0xffffffff

    def roam_refused(self, now):
        """Why the rover may not start to drive by itself now, or None."""
        if self.teaching:
            return 'teaching'
        if not self.split_video() or self.hello.get('roam') not in (1, 2):
            return 'no_roam'
        reason = 'busy' if self.bench_hold or self.roam else self.blocked(now, sight=True)
        if reason:
            return reason
        if not self.pad_clock_ok():
            return 'control_pending'
        if shutil.disk_usage(self.run.d).free < station.KEEP_FREE + 200 * 1024**2:
            return 'disk_full'
        f = self.frames[-1] if self.frames else None
        if not f or f['session'] != self.session or not 0 <= now-f['ingress_ns'] < 2_000_000_000:
            return 'no_picture'          # a run without pictures teaches nothing
        if self.eyes and self.hello.get('roam') == 2 and not self.eyes.ready:
            return 'no_eyes'             # the laser does not see table legs
        return 'on_usb' if f.get('vbus') == 1 else None

    PICKS = 25, 50                          # of 100 choices of the way, how many the car may draw by lot. Else none

    async def start_roam(self, ms, now, tab=None, pick=0):
        reason = 'invalid' if not 5000 <= ms <= 120_000 else self.roam_refused(now)
        if reason:
            return reason
        self.roam_over = ''
        self.bench_gesture += 1
        self.roam = SimpleNamespace(owner=self.ws, arm=self.last['arm'], gesture=self.bench_gesture,
                                    ms=ms, at=now, sent=now, running=False, tab=tab,
                                    pick=pick if pick in self.PICKS and self.hello.get('pick') == 1 else 0)
        try:
            self.write(dict(type='roam_start', gesture=self.bench_gesture, ms=ms, pick=self.roam.pick))
            await self.send_roam()
        except Exception:
            self.roam = None                # the page is told no: nothing may go on behind it
            raise

    LOW, AGAIN = 20, ('complete', 'impact', 'stuck', 'no_room')     # percent; ends after which it goes on

    def charged(self):
        """The S3's battery is known and above the level at which it goes home to charge."""
        level = ((self.frames[-1] if self.frames else {}).get('battery') or [None])[0]
        return type(level) is int and self.LOW < level <= 100

    async def start_nonstop(self, now, tab=None, pick=0):
        """Run after run from one press, until the S3 has 20 % left. The owner asked for it on 2026-12-27.

        Each run is an ordinary one with all its limits. It never goes on after a stop, a touch, a fall, a lift,
        a lost link, a sensor fault or a closed page, nor when it cannot get away from where it is. Between two
        runs firmware before V29 does not tell a touch on STOP from a short Wi-Fi gap: there either one ends it."""
        reason = 'busy' if self.nonstop else None if self.charged() else 'low_battery'
        reason = reason or await self.start_roam(120_000, now, tab, pick)
        if not reason and not self.roam:
            reason = 'stopped'              # stop came while the start was being sent
        if not reason:
            self.nonstop_why = ''
            self.nonstop = SimpleNamespace(owner=self.ws, tab=tab, pick=pick, at=now, good=now, run=self.roam,
                                           ended=None, wait=0, short=0, tick=now, arm=None, lean=None, level=None,
                                           felt=0, turns={},
                                           changed=0, touches=self.roam_told.get('touch') if now-self.roam_told_at < 1_000_000_000 else None)
            with contextlib.suppress(OSError):
                self.write(dict(type='nonstop_start', gesture=self.roam.gesture))
        return reason

    def end_nonstop(self, why):
        n, self.nonstop = self.nonstop, None
        if n:
            self.set_floor(None)
            self.nonstop_why = why
            if self.run:
                with contextlib.suppress(OSError):
                    self.write(dict(type='nonstop_end', why=why, seconds=(station.clock()-n.at)//1_000_000_000))

    def stands(self, n, now):
        """After it leaned: 2 s to roll out, then 3 s without any turning, or nonstop ends. A hand cannot hold it that still.

        Within 1 s the gyroscope moved less than 2 degrees/s in 93 % of the seconds it stood (2026-12-27)."""
        if self.last.get('mode') == 'ROAM':     # our run is over, the car still finishes it
            n.level = None
        elif not n.level:
            n.level, n.felt, n.turns = now, now+2_000_000_000, {}
        else:
            for f in self.frames:
                if f['ingress_ns'] > n.felt:
                    n.felt = f['ingress_ns']
                    for s in f.get('imu') or ():        # by the car's own time: ms
                        if n.turns and s[0]-max(n.turns) > 500:
                            n.turns = {}                # nobody knows what it did in between
                        n.turns[s[0]] = s[4:7]
            if any(max(x)-min(x) >= 4 for x in zip(*n.turns.values())):
                self.end_nonstop('tilt')
            elif n.turns and max(n.turns)-min(n.turns) >= 3000 and now-n.felt < 500_000_000:
                return True
        if self.nonstop and now-n.ended >= 20_000_000_000:
            self.end_nonstop('tilt')            # no pictures to tell by
        return False

    async def keep_nonstop(self, now):
        n = self.nonstop
        if self.charged():
            n.good = now
        if self.ws is not n.owner or self.ws.closed:
            return self.end_nonstop('link_timeout')
        if now-n.good >= 6_000_000_000:         # not for one reading that sags under the motors
            self.end_nonstop('low_battery')
            self.roam = None
            return await self.send('STOP')
        # Silence as long as the car's own limit has ended its run, whatever we wrote down as the reason;
        # so has a pause of this computer.
        silent, n.tick = max(now-self.last_rx, now-n.tick), now
        if silent >= 3_000_000_000:
            self.roam = None
            return self.end_nonstop('link_timeout')
        touches = self.roam_told.get('touch')       # V29 counts fingers
        if n.touches is None:
            n.touches = touches
        elif touches != n.touches:
            self.roam = None
            return self.end_nonstop('touch')
        if self.roam:
            return
        if n.ended is None:
            n.ended, self.roam_why = now, ''    # the car repeats its reason in every status
            n.short = n.short+1 if now-n.run.at < 20_000_000_000 or self.roam_over == 'no_eyes' else 0
            n.wait = min(3+3*n.short, 30)*1_000_000_000
        if now-self.pad_polled >= 1_500_000_000:
            return self.end_nonstop('page_gone')
        if self.last.get('mode') == 'LOCAL':    # somebody drives on the car's own screen
            return self.end_nonstop('touch')
        # A knock rocks it: on 2026-12-27 it stood upright again 1 to 3 s after the run. Leaning any later,
        # longer or again means lifted or fallen over: a person has to look.
        if self.last.get('tilt'):
            n.lean = n.lean or now
            if n.lean-n.ended > 500_000_000 or now-n.ended >= 3_500_000_000 or \
                    n.level and now-n.level >= 1_000_000_000:
                return self.end_nonstop('tilt')
            n.level = None
            return
        if n.lean and not self.stands(n, now):
            return
        arm = self.last.get('arm')
        if n.arm is None:                       # known once the run's own end has raised it
            if self.last.get('mode') != 'ROAM':
                n.arm = n.run.arm + bool(n.run.running)
        if n.arm is not None and arm != n.arm:
            if touches is None:
                return self.end_nonstop('touch_or_link')
            n.arm, n.changed = arm, now         # wait for a report sent after it, which counts the fingers
        if now-n.ended < n.wait or n.changed and (now-n.changed < 1_000_000_000 or
                                                  self.roam_told_at-n.changed < 500_000_000):
            return
        why = self.roam_why
        if why == 'impact' and not self.roam_told.get('bumps', 0) >= 5:
            return self.end_nonstop('shaken')   # not the fifth knock: something keeps shaking or holding it
        if why not in self.AGAIN and (self.roam_over, why) != ('no_eyes', 'link_timeout'):
            return self.end_nonstop(why or 'unknown')
        if n.short >= 8:
            return self.end_nonstop('cannot_leave')
        reason = await self.start_roam(120_000, now, n.tab, n.pick)
        if self.nonstop is not n:
            return                              # stopped meanwhile
        if not reason:
            n.run, n.ended, n.arm, n.changed, n.lean, n.level = self.roam, None, None, 0, None, None
        elif now-n.ended >= n.wait+20_000_000_000:
            self.end_nonstop(reason)

    async def move(self, host, now):
        """Ask the standing rover to try another computer. It keeps its motors locked there and comes
        back by itself within about a minute and a half unless that computer proves itself."""
        try:
            ip = ipaddress.IPv4Address(host)
        except ValueError:
            return 'invalid'
        if self.hello.get('other') is None:
            return 'no_move'            # firmware before V29 knows one computer only
        reason = 'busy' if self.bench_hold or self.roam else self.blocked(now, sight=True)
        if reason:
            return reason
        if not self.pad_clock_ok():
            return 'control_pending'
        self.bench_gesture += 1
        self.moving_house = self.bench_gesture, asyncio.get_running_loop().create_future()
        await self.send('HOST', dict(seq=self.bench_gesture, arm=self.last['arm']), ms=int(ip), ttl=self.last['ms'])
        try:
            result = await asyncio.wait_for(self.moving_house[1], timeout=.6)
        except asyncio.TimeoutError:
            return 'no_answer'
        finally:
            self.moving_house = None
        return None if result == 'accepted' else result

    async def send_roam(self):
        r = self.roam
        await self.send('ROAM', dict(seq=r.gesture, arm=r.arm), f'P{r.pick}' if r.pick else 'STOP', ms=r.ms, ttl=self.last['ms'])

    async def keep_roam(self, now):
        """Say again that the run is wanted, only while its page still looks and nobody stopped it.

        The rover ends it 3 s after the last status we had seen, whatever arrives late. That is for a lost
        link; a page that is gone is told to the rover at once."""
        r = self.roam
        mode = self.last.get('mode')
        r.running = r.running or mode == 'ROAM'
        over = ('session' if self.ws is not r.owner or self.ws.closed else
                'paused' if self.held() else
                'invalid_clock' if not self.pad_clock_ok() else
                'page_gone' if now-self.pad_polled >= 1_500_000_000 else
                'no_eyes' if self.eyes and self.hello.get('roam') == 2 and
                             (not self.eyes.ready or now-getattr(r, 'eyed', r.at) >= 4_000_000_000) else
                'ended' if (mode != 'ROAM' or self.last.get('arm') != r.arm) and
                           (r.running or now-r.at >= 1_500_000_000) else
                'time' if now-r.at >= r.ms*1_000_000 else None)
        if over:
            self.roam, self.roam_over = None, over
            if over == 'invalid_clock':
                self.end_nonstop(over)
            if not self.nonstop:
                self.set_floor(None)
            if over in ('page_gone', 'invalid_clock'):     # nobody looks any more: say so, the car alone would drive on for its 3 s
                await self.send('STOP')
            if self.run:
                self.write(dict(type='roam_end', gesture=r.gesture, why=over))
        elif now-r.sent >= 250_000_000:
            r.sent = now
            await self.send_roam()

    async def watch_roam(self):
        """While it drives by itself, tell it how much free floor each new picture shows.

        Only newest pictures, one at a time. This starts nothing and does not keep a run going."""
        last = None
        while True:
            await asyncio.sleep(.01)
            try:
                if not self.eyes.ready:
                    if time.monotonic() - self.eyes.tried >= 15:
                        await self.eyes.start()
                    continue
                r, f = self.roam, self.frames[-1] if self.frames else None
                if not r or not r.running or self.hello.get('roam') != 2 or f is None or f is last:
                    continue
                last = f
                if f.get('session') != self.session or station.clock() - f['ingress_ns'] >= 300_000_000:
                    continue
                laser = laser_of(f)
                free = await self.eyes.ask(self.pic, laser)
                if free is None or self.roam is not r or self.ws is not r.owner or self.ws.closed:
                    continue
                # A thing close by fills the picture, or the car stands crooked on it: it saw nothing it could
                # judge and drove on by the laser alone. The main cause of the no_eyes ends of 2026-12-27.
                # Telling the car so is not seeing: the 4 s until no_eyes run on.
                now = station.clock()
                r.blind = None if free else getattr(r, 'blind', None) or now
                if r.blind and now-r.blind < 500_000_000:
                    continue                    # one bad picture says nothing
                self.write(dict(type='roam_eye' if free else 'roam_blind', seq=f['seq'], free=free, laser=laser,
                                ms=(station.clock() - f['ingress_ns']) // 1_000_000))
                await self.send('EYE', dict(seq=r.gesture, arm=r.arm), ms=pack(free or (0, 0, 0)),
                                ttl=f['capture_us'] // 1000)
                if free and station.clock() - f['ingress_ns'] < 500_000_000:     # the car refuses older pictures
                    r.eyed = station.clock()
            except Exception as exc:
                print('eyes:', type(exc).__name__, flush=True)
                await asyncio.sleep(1)

    async def follow_learned(self):
        """On the Deck Home says when to learn. What was learned meanwhile is used from the next run on."""
        file = self.eyes.folder / 'current.json'
        stamp = lambda: file.stat().st_mtime_ns if file.exists() else 0
        used = stamp()
        while True:
            await asyncio.sleep(2)
            with contextlib.suppress(OSError):
                if (new := stamp()) != used and not (self.roam or self.nonstop):
                    used, self.eyes.tried = new, -60
                    self.eyes.stop()            # watch_roam starts the next one

    async def learn_after_runs(self, captures, pause=30):
        """After it drove by itself, let its laser teach its camera. Never while anybody drives; sends nothing."""
        ran, quiet = False, time.monotonic()
        busy = lambda: bool(self.teaching or self.roam or self.nonstop or self.bench_hold or self.held())
        while True:
            await asyncio.sleep(.5)
            ran = ran or bool(self.roam)
            if busy():
                quiet = time.monotonic()
            if not ran or time.monotonic() - quiet < pause:
                continue
            try:
                ran = not await self.eyes.learn(captures, busy)
            except Exception as exc:
                ran = False
                print('learning:', type(exc).__name__, flush=True)
            quiet = time.monotonic()

    def turn_over(self, now, *, quiet=False):
        """Seal a finished Deck practice after quiet STOP feedback, even with the page open."""
        if not self.run or self.teaching or self.hello.get('trial') or (self.lab and self.lab.run):
            return None
        finished = (quiet and self.home_proof and getattr(self.run, 'experience', False)
                    and not self.floor and not self.cut and not self.saving and not self.needs_pictures(now)
                    and self.last.get('active') == 'STOP' and self.moving() is False)
        if not finished and (not self.slow() or now - self.run.start < 1_800_000_000_000):
            return None
        old = self.run
        self.run = station.Run(self.args.data, self.hello, old.split, old.group, capture_context=self.capture_context)
        if self.floor:
            self.write(dict(type='floor_context', **self.floor))
        return old

    async def tidy(self, captures, every=5, pause=30):
        """Once nobody drives: kinds, training list and a compressed log for the recordings this console made."""
        busy = lambda: bool(self.teaching or self.roam or self.nonstop or self.bench_hold or self.held())
        marked, quiet, interrupted = None, time.monotonic(), False
        while True:
            await asyncio.sleep(every)
            try:
                if self.run and marked is not self.run:
                    marked = self.run
                    (marked.d / 'TIDY').touch()
                occupied = busy()
                if occupied:
                    quiet = time.monotonic()
                if old := self.turn_over(station.clock(), quiet=not occupied and time.monotonic() - quiet >= pause):
                    await asyncio.to_thread(old.close, False)
                if time.monotonic() - quiet < pause:
                    continue
                now = self.run.d.name if self.run else ''
                if not interrupted and not any(p.parent.name != now for p in await asyncio.to_thread(lambda: list(captures.glob('*/TIDY')))):
                    continue
                if busy():
                    quiet = time.monotonic()
                    continue
                p = await asyncio.create_subprocess_exec('/usr/bin/nice', '-n', '19', sys.executable, '-B',
                                                         str(Path(__file__).with_name('tidy.py')), str(captures), '--finish', '--but', now,
                                                         *(['--trips'] if self.home_proof else []))
                try:
                    while p.returncode is None and not busy():
                        await asyncio.sleep(.5)
                finally:
                    # Compression may already have removed the last TIDY marker.
                    interrupted = bool(self.home_proof and p.returncode is None)
                    if p.returncode is None:        # driving comes first; what was begun is done again later
                        p.kill()
                    await p.wait()
                quiet = time.monotonic()
            except Exception as exc:
                print('tidy:', type(exc).__name__, flush=True)

    def step_limit(self):
        """Longest step this rover times by itself, or 0 for older firmware."""
        limit = (getattr(self, 'hello', None) or {}).get('step', 0) if self.run else 0
        return limit if type(limit) is int and 0 < limit <= 1000 else 0

    async def step(self, action, ms, now, sight):
        """Send one press that the rover times itself. Never repeated or renewed."""
        seen = self.last.get('ms')
        if not self.step_limit() or type(seen) is not int:
            return 'no_step'
        if action not in station.ACTIONS or action == 'STOP' or not 50 <= ms <= self.step_limit():
            return 'invalid_step'
        reason = 'busy' if self.bench_hold else self.blocked(now, sight=sight)
        if reason:
            return reason
        self.bench_gesture += 1
        await self.send('STEP', dict(seq=self.bench_gesture, arm=self.last['arm']), action, ms=ms, ttl=seen)

    async def _approach_step(self, controller, frame):
        if controller is not self.approach:
            raise PermissionError()
        controller.consume(frame, station.clock())
        await super().send('GUIDE', frame, 'FTOF', src='approach', ms=150, ttl=150)

    def approach_conflict(self, token=None):
        """Retire a conflicting gesture before any control code can keep or renew it."""
        if not self.approach.owner and not self.approach.braking():
            return False
        self.approach.stop('cancelled')
        self.paused_at = station.clock()
        if token and len(token) == 36:
            self.retired.append(token)
        if self.bench_hold:
            self.retired.append(self.bench_hold.token)
        self.bench_hold = self.sight_hold = None
        return True

    async def send(self, what, frame=None, action="STOP", src="human", **timing):
        if what == 'STOP' and action == 'STOP':
            self.approach.stop('cancelled', send=False)
            self.approach.stopping_now()
        elif (what != 'HB' or action != 'STOP') and self.approach_conflict():
            raise PermissionError()
        if (what == 'HB' and self.run and getattr(self, 'hello', {}).get('video_hint') == 1):
            # Arm is unused on HB. Preserve seq for the signed OTA proof and
            # never change the original frame or any drive/STOP message.
            hint = 0x54530000 if self.split_video() else 0x54520000
            frame = dict(frame or {}, arm=hint | self.video_period(station.clock()))

        if what in ('STOP', 'HB') and action == 'STOP':
            return await super().send(what, frame, action, src)
        if not self.manual or src != 'human' or what not in ('REL', 'HOLD', 'STEP', 'ROAM', 'EYE', 'HOST'):
            raise PermissionError()
        if what == 'HOST':
            if not self.moving_house:
                raise PermissionError()
            return await super().send(what, frame, action, src, **timing)
        if what in ('ROAM', 'EYE'):
            if not self.roam:
                raise PermissionError()
            return await super().send(what, frame, action, src, **timing)
        # HOLD.seq identifies a gesture, not a camera frame. Keep it separate from
        # single-pulse training labels. Firmware ACKs and RGB frames carry action id.
        if what == 'STEP' or what == 'HOLD' and self.bench_hold:
            now = station.clock()
            if self.rest_owner is not self.ws:      # serials restart with each session
                self.rest_owner, self.rest_serial, self.rest_at = self.ws, 0, 0
            self.last_hold = self.req+1
        if what == 'HOLD' and self.bench_hold:
            self.hold_sends.append((self.req+1, self.bench_hold, now))
            with contextlib.suppress(Exception):   # evidence only
                if self.trace and self.trace.hold is self.bench_hold:
                    self.trace.send(self.req+1, now)
        self.write(dict(type={'HOLD': 'drive_hold', 'STEP': 'drive_step'}.get(what, 'drive_end'),
                        session=self.session, serial=self.req+1, source=src,
                        why={"REL": "released", "STEP": "step"}.get(what, "hold"),
                        gesture=frame['seq'], arm=frame['arm'], action=action,
                        **(self.teaching.info if self.teaching and self.teaching.ready and what == 'HOLD' else {}),
                        frame_seq=self.frames[-1]['seq'] if self.frames else None))
        return await super().send(what, frame, action, src, **timing)

    def on_ack(self, m, now):
        if self.approach.owner:
            self.approach.ack(m, now)
        if self.split_video() and m.get("result") == "hb":
            sent = self.acks.get(m["serial"])
            pad = m.get("pad")
            if isinstance(pad, dict):   # a resting rover may answer late: no control depends on this
                rested, self.rest_ws = self.rest_ws, self.ws if pad.get("rest") == 1 else None
                if rested and not self.rest_ws:
                    self.kick.set()     # touched awake: normal pace at once
            if (sent is not None and 0 <= now-sent < 200_000_000 and isinstance(pad, dict)
                    and (self.pad_owner is not self.ws or m["serial"] > self.pad_serial)
                    and type(pad.get("arm")) is int and pad.get("active") in station.ACTIONS
                    and all(k in pad for k in ("mode","imu_ok","hit","tilt","locked"))):
                self.pad_owner, self.pad_serial = self.ws, m["serial"]
                # Receive time measures control silence. Keep send time separately
                # so a delayed response cannot make stale IMU status look current.
                self.last, self.last_rx, self.pad_sent = pad, now, sent
                if pad['active'] == 'STOP' and self.rest_serial <= self.last_hold < m['serial']:
                    self.rest_serial, self.rest_at = m['serial'], now
                self.write(dict(type="pad_status", serial=m["serial"],
                                rtt_ms=(now-sent)//1_000_000, **pad))
        if self.approach.barrier is not None:
            self.approach.stop_feedback(m, now)
        with contextlib.suppress(Exception):       # evidence only
            if self.trace and m.get('session') == self.session and m.get('seq') == self.trace.hold.gesture:
                self.trace.ack(m, now)
        super().on_ack(m, now)
        t = self.teaching
        if (t and not t.ready and t.owner is self.ws and m.get('session') == self.session
                and m.get('result') == 'stop' and m.get('serial') == t.stop):
            t.ack = now
        asked = self.moving_house
        if asked and m.get('session') == self.session and m.get('seq') == asked[0] and m.get('result') != 'hb' and not asked[1].done():
            asked[1].set_result(str(m.get('result')))
        # Station validates the signed session. Match each serial to a local send.
        # Bound proof by SEND time. Late or repeated ACKs cannot extend it.
        active = self.bench_hold
        if (active and m.get('result') in ('accepted', 'holding')
                and m.get('seq') == active.gesture and m.get('session') == self.session):
            for serial, owner, sent in reversed(self.hold_sends):
                if serial == m.get('serial') and owner is active and 0 <= now-sent < 150_000_000:
                    if sent > self.hold_proof[1]:
                        self.hold_proof = (active, sent)
                        self.write(dict(type='drive_feedback', gesture=active.gesture,
                                        serial=serial, rtt_ms=(now-sent)//1_000_000))
                    break
        hold = self.bench_hold
        if (self.manual and hold and m.get('seq') == hold.gesture
                and m.get('result') in ('busy', 'stale', 'locked', 'invalid')):
            self.retired.append(hold.token)
            self.bench_hold = None
            self.write(dict(type='drive_refused', gesture=hold.gesture, why=m['result']))

    def blocked(self, now, continuing=False, *, wait_hint=False, sight=False):
        m = self.last
        if not (self.manual and self.run and self.run.split == 'bench' and not self.cut
                and self.ws and not self.ws.closed and m.get('mode') == 'WEB_BENCH'):
            return 'not_ready'
        if self.held():
            return 'paused'
        if not m.get('imu_ok') or m.get('hit') or m.get('tilt'):
            return 'imu_interlock'
        if self.split_video():
            if self.pad_owner is not self.ws or m.get("locked", True):
                return "locked"
            # A signed HOLD reply can bridge a missed status poll only for
            # its own active press. It can never refresh IMU state or start.
            feedback = self.last_rx
            owner, sent = self.hold_proof
            if (continuing and owner is not None and owner is self.bench_hold
                    and owner.arm == m["arm"]):
                feedback = max(feedback, sent)
            if (not 0 <= now-feedback < 250_000_000
                    or not 0 <= now-self.pad_sent < 300_000_000):
                # Only the idle UI may stay pending across a short gap.
                # No start or renewal ever uses this display-only allowance.
                if not wait_hint or not 0 <= now-self.pad_sent < 600_000_000:
                    return "control_timeout"
            if not continuing and (now-self.last_rx >= 120_000_000
                                   or now-self.pad_sent >= 170_000_000
                                   or not self.at_rest(now)):
                return "control_pending"
            # Explicit line-of-sight bench mode uses only authenticated pad
            # telemetry. Never derive this permission from a stalled image.
            if sight:
                return None
            if (not self.frames or self.video_ws is None or self.video_ws.closed
                    or self.video_ready is not self.video_ws or self.video_owner is not self.ws):
                return "video_disconnected"
            f = self.frames[-1]
            age = now - f["ingress_ns"] + f.get("age_upper_ns", station.PREVIEW_TIMEOUT_NS)
            if f["session"] != self.session or f["arm"] != m["arm"]:
                return "frame_identity"
            # Manual bench control uses the preview window, not the model's
            # per-frame eligibility. A dropped predecessor does not hide RGB.
            limit = station.PREVIEW_TIMEOUT_NS if continuing else 500_000_000
            if age >= limit or f.get("jpeg_mode") != "RGB":
                return "video_timeout"
            return None
        owner, sent = self.hold_proof
        confirmed = (continuing and owner is not None and owner is self.bench_hold
                     and owner.arm == m.get('arm') and 0 <= now-sent < 150_000_000)
        # Only a confirmed ongoing manual gesture may bridge a brief RGB stall.
        if not 0 <= now-self.last_rx < (500_000_000 if confirmed else 300_000_000):
            return 'telemetry_timeout'
        for f in reversed(self.frames):
            if f['arm'] != m['arm'] or f['session'] != self.session or f['jpeg_mode'] != 'RGB':
                return 'frame_identity'
            elapsed = now - f['ingress_ns']
            if not 0 <= elapsed < (500_000_000 if confirmed else 280_000_000):
                break
            # Only a frame fresh at ingress can renew an existing manual hold.
            # A delayed arrival never extends this deadline. Starts still use
            # capture age at the actual instant of the new press.
            if f['fresh'] == 'fresh' and f['age_upper_ns'] < station.FRAME_MAX_AGE_NS:
                if continuing or elapsed + f['age_upper_ns'] < station.FRAME_MAX_AGE_NS:
                    return None
                break
            if not continuing or f['fresh'] != 'expired':
                break
        return 'video_timeout'

    def can_wait(self, now, sight=False):
        # This is a UI hint only. No pending commands or retries on the host.
        reason = self.blocked(now, sight=sight)
        return (not self.bench_hold
                and reason in ('video_timeout', 'control_pending', 'control_timeout')
                and not self.blocked(now, continuing=True, wait_hint=True, sight=sight))

    def ready(self, now):
        return self.blocked(now) is None

    @staticmethod
    def location(query):
        place, scene = query.get('place', ''), query.get('scene', '')
        if (query.get('floor') == '1' and re.fullmatch('[A-Z]', place)
                and scene in ('room', 'chair', 'narrow', 'mat', 'sill', 'distance', 'recover')):
            return dict(floor=True, place=place, scene=scene)

    def set_floor(self, location):
        # Changes apply prospectively. Never turn an entire mixed recording into training.
        if location:
            self.write(dict(type='floor_context', **location))
        elif self.floor:
            with contextlib.suppress(OSError):
                self.write(dict(type='floor_context', floor=False))
        self.floor = location

    def finish_teaching(self, why):
        t, self.teaching = self.teaching, None
        if not t:
            return
        self.paused_at = station.clock()
        with contextlib.suppress(OSError):
            if t.ready:
                self.write(dict(type='teaching_end', why=why, **t.info))
        self.set_floor(None)

    def teaching_range(self, action, now):
        # Additional host interlock on top of normal manual checks. Never substitute
        # a claimed empty reading for actual range. Account for transit and frame age.
        f = self.frames[-1] if self.frames else {}
        if (f.get('vbus') != 0 or f.get('fresh') != 'fresh' or f.get('gap')
                or f.get('session') != self.session or f.get('arm') != self.last.get('arm')
                or f.get('mode') != 'WEB_BENCH' or not f.get('imu_ok') or f.get('hit') or f.get('tilt')):
            return 'teaching_frame'
        age = now - f['ingress_ns'] + f.get('age_upper_ns', 1_000_000_000)
        if not 0 <= age < 220_000_000 or type(f.get('ms')) is not int:
            return 'teaching_frame'
        for side, limit, margin in [('front', 220, 350), ('rear', 220, 300), ('sonar', 350, 350)]:
            if side == 'rear' and action.startswith('F') or side != 'rear' and action.startswith('B'):
                continue
            reading = f.get(side)
            if not (isinstance(reading, list) and len(reading) == 2 and all(type(i) is int for i in reading)):
                return 'teaching_range'
            mm, at = reading
            stale = ((f['ms'] - at) & 0xffffffff) * 1_000_000 + age >= limit * 1_000_000
            if side == 'sonar' and (stale or mm <= 0):
                continue
            if stale or mm < margin:
                return 'teaching_range'

    async def teach(self, req, tab, now):
        q = req.query
        op, token, stamp = q['op'], q.get('token', ''), q.get('stamp', '')
        stamp = int(stamp) if re.fullmatch('[0-9]{1,20}', stamp) else 0
        loc = self.location(q)
        frame = self.frames[-1] if self.frames else {}
        if (not tab or tab in self.left_tabs or len(token) != 36 or token in self.retired
                or not 0 <= now-stamp < 200_000_000 or stamp <= self.paused_at
                or q.get('session') != str(self.session) or q.get('arm') != str(self.last.get('arm'))
                or self.teaching or self.held() or self.bench_hold or self.cut or not self.split_video()
                or not self.ws or self.ws.closed or (self.lab and self.lab.run)
                or frame.get('session') != self.session or frame.get('vbus') != 0
                or not 0 <= now-frame['ingress_ns'] < 500_000_000
                or not loc):
            raise web.HTTPConflict(headers={'X-Refused':'teaching_unavailable'})
        self.retired.append(token)
        prior = frame.get('roam') or {}
        if op == 'takeover':
            if not ((not self.floor or self.floor == loc) and self.roam and self.roam.owner is self.ws and frame.get('mode') == 'ROAM'
                    and frame.get('arm') == self.last.get('arm') and prior.get('run')
                    and type(prior.get('at')) is int and frame['ingress_ns'] >= self.roam.at):
                raise web.HTTPConflict(headers={'X-Refused':'no_active_run'})
        elif self.roam or self.nonstop or self.blocked(now) or self.last.get('active') != 'STOP':
            raise web.HTTPConflict(headers={'X-Refused':'not_standing'})
        # No motion request is queued. Even a stand-alone demo requires STOP,
        # its signed acknowledgement, then a new stationary pad and a new press.
        self.paused_at = now
        self.let_go()
        self.save_drive(self.driving.protect(now))
        self.teaching = SimpleNamespace(tab=tab, owner=self.ws, ready=False, ack=None,
            stop=self.req+1, seen=now, asked=now, info=dict(teach=op, teaching_id=secrets.token_hex(12),
            prior_run=prior['at'] if op == 'takeover' else 0, prior_seq=frame['seq'], **loc))
        await self.send('STOP')
        self.kick.set()
        return web.Response(status=202)

    def teaching_pad(self, tab, now):
        t = self.teaching
        if not t:
            return ''
        if t.tab != tab or now-t.seen >= 1_000_000_000:
            return 'other'
        t.seen = now
        if (not t.ready and t.ack and now-t.asked < 3_000_000_000 and self.pad_sent > t.ack
                and self.pad_serial > t.stop and t.owner is self.ws and not self.blocked(now)
                and self.last.get('active') == 'STOP' and self.frames[-1].get('vbus') == 0
                and self.frames[-1].get('active') == 'STOP' and self.frames[-1]['ingress_ns'] > t.ack
                and self.frames[-1].get('mode') == 'WEB_BENCH' and now-t.ack >= 200_000_000):
            t.info.update(stop_serial=self.pad_serial, stop_command=t.stop)
            t.arm = self.last['arm']
            (self.run.d / 'TEACHING').touch()
            self.set_floor({k:t.info[k] for k in ('floor','place','scene')})
            self.write(dict(type='teaching_start', **t.info))
            self.save_held()
            t.ready = True
        return t.info['teach'] if t.ready else 'waiting'

    def hold_blocked(self, hold, now):
        if now-hold.seen >= 150_000_000:
            return 'pointer_timeout'
        if hold.arm != self.last.get('arm'):
            return 'arm_changed'
        reason = self.blocked(now, continuing=True, sight=hold is self.sight_hold)
        if not reason and self.teaching:
            reason = self.teaching_range(hold.action, now)
        return reason

    async def release(self, why="expired"):
        hold, self.bench_hold = self.bench_hold, None
        if hold:
            now = station.clock()
            self.write(dict(type="drive_refused", gesture=hold.gesture, why=why,
                            status_silence_ms=(now-self.last_rx)//1_000_000,
                            pointer_silence_ms=(now-hold.seen)//1_000_000))
            self.retired.append(hold.token)
        if hold and self.ws and not self.ws.closed:
            await self.send('REL', dict(seq=hold.gesture, arm=hold.arm))

    async def watchdog(self):
        last = station.clock()
        while True:
            await asyncio.sleep(.02)
            hold, now = self.bench_hold, station.clock()
            self.approach.check(now)
            if self.survey and self.survey.state == 'reading':
                self.survey.active(self, now)
            if self.trace and self.trace.ended is None:
                self.trace.host_late = max(self.trace.host_late, now-last-20_000_000)
            last = now
            self.service_trace(now)
            t = self.teaching
            if t and (t.owner is not self.ws or self.held() or now-t.seen >= 1_000_000_000
                      or (not t.ready and now-t.asked >= 3_000_000_000)
                      or (t.ready and t.arm != self.last.get('arm'))):
                self.let_go()
                with contextlib.suppress(Exception):
                    await self.send('STOP')
                continue
            reason = self.hold_blocked(hold, now) if hold else None
            if self.roam:
                try:
                    await self.keep_roam(now)
                except Exception:
                    self.roam = None        # the rover then ends it by itself
            if self.nonstop:
                try:
                    await self.keep_nonstop(now)
                except Exception:
                    self.roam = None        # nor does a run that was just being started go on
                    self.end_nonstop('fault')
            if reason:
                try:
                    await self.release(reason)
                except Exception:
                    if self.ws:
                        await self.ws.close()

    async def control(self, req):
        if (not self.manual or req.headers.get('X-Station') != self.ui
                or req.headers.get('Origin') != 'http://' + req.host):
            raise web.HTTPForbidden()
        op, token = req.query.get('op'), req.query.get('token')
        if op in ('pointer','begin','hold','step','roam','host','demo','takeover') and self.approach_conflict(token):
            raise web.HTTPConflict(headers={'X-Start-Wait':'no', 'X-Refused':'busy'})
        asked = req.query.get('sight') == '1'
        sight = self.split_video() and asked
        tab = req.query.get('tab', '')
        tab = tab if re.fullmatch('[0-9a-f]{8}', tab) else None
        def pointer(event):
            if not self.run:
                return
            action = req.query.get('a')
            if action not in station.ACTIONS:
                action = 'STOP'
            why = req.query.get('why')
            if why not in ('pointerdown', 'pointerup', 'pointercancel', 'lostpointercapture',
                           'outside', 'blur', 'pagehide', 'hidden', 'space', 'stop',
                           'frame_lost', 'hold_lost', 'start_timeout', 'request_failed'):
                why = 'unspecified'
            hold = self.bench_hold
            try:
                self.write(dict(type='drive_pointer', event=event, why=why, action=action, sight=sight,
                            asked=asked, tab=tab,
                            press=hashlib.sha256((token or '').encode()).hexdigest()[:16],
                            gesture=hold.gesture if hold and hold.token == token else None))
            except OSError:
                # Diagnostic logging must not suppress a release or STOP.
                pass

        self.view_at = station.clock()      # whoever presses something wants to see it
        self.used()
        if op == 'wake':
            return web.Response(status=204)
        if op == 'mode':
            # Record what the page selected. This never starts or renews a hold.
            why = req.query.get('why')
            if self.run:
                self.write(dict(type='drive_mode', asked=asked, sight=sight, tab=tab,
                                why=why if why in ('load', 'restored', 'change') else 'unspecified'))
            return web.Response(status=204, headers={'X-Sight': '1' if sight else '0'})
        if op in ('takeover', 'demo'):
            return await self.teach(req, tab, station.clock())
        if op == 'finish_teaching':
            if not self.teaching or self.teaching.tab != tab:
                raise web.HTTPConflict()
            self.finish_teaching('finished')
            op = 'stop'
        if op == 'leave':
            if not tab:
                raise web.HTTPBadRequest()
            self.left_tabs.append(tab)
            mine = self.nonstop or self.roam
            if (not mine or mine.tab != tab) and not (self.teaching and self.teaching.tab == tab):
                return web.Response(status=204)  # watching another tab or Home never stops it
            op = 'stop'
        if op != 'roam':                    # stop, or somebody drives
            self.nonstop, n = None, self.nonstop
            self.nonstop_why = 'stop' if n else self.nonstop_why
        if op == 'stop':
            self.finish_teaching('stop')
            self.set_floor(None)
            self.paused_at = station.clock()  # cancel a tap already in flight, even if the rover is still at rest
            self.roam = None
            pointer('stop')
            if self.bench_hold:
                self.retired.append(self.bench_hold.token)
            self.bench_hold = None
            if self.ws and not self.ws.closed:
                await self.send('STOP')
            return web.Response(text='ok')
        if not token or len(token) != 36:
            raise web.HTTPBadRequest()
        if op == 'pointer':
            pointer('down')
            return web.Response(status=204)
        if op == 'release':
            pointer('end')
            self.retired.append(token)
            return await self.bench_input(req)
        now = station.clock()
        try:
            age = now - int(req.query.get('stamp', ''))
        except ValueError:
            raise web.HTTPBadRequest()
        t = self.teaching
        lesson = req.query.get('lesson')
        if (t and (not t.ready or t.tab != tab or now-t.seen >= 1_000_000_000 or lesson != t.info['teaching_id']
                   or sight or op not in ('hold','begin') or t.arm != self.last.get('arm'))
                or not t and lesson or now-age <= self.paused_at):
            raise web.HTTPConflict(headers={'X-Refused':'expired_request'})
        if op == 'roam':
            ms, pick = req.query.get('ms', ''), req.query.get('pick', '')
            pick = int(pick) if pick in map(str, self.PICKS) else 0
            if (tab in self.left_tabs or token in self.retired or not 0 <= age < 200_000_000 or now-age <= self.paused_at
                    or req.query.get('session') != str(self.session)
                    or req.query.get('arm') != str(self.last.get('arm'))):
                reason = 'expired_request'
            else:
                self.retired.append(token)      # one press, one run
                length = 120_000 if req.query.get('on') == '1' else int(ms) if re.fullmatch('[0-9]{1,6}', ms) else 0
                reason = await self.start_recorded(req.query, now, tab, pick, length, req.query.get('on') == '1')
            if reason:
                raise web.HTTPConflict(headers={'X-Refused': reason})
            return web.Response(text='ok')
        if op == 'host':
            if (token in self.retired or not 0 <= age < 200_000_000
                    or req.query.get('session') != str(self.session)
                    or req.query.get('arm') != str(self.last.get('arm'))):
                reason = 'expired_request'
            else:
                self.retired.append(token)
                reason = await self.move(req.query.get('host', ''), now)
            if reason:
                raise web.HTTPConflict(headers={'X-Refused': reason if re.fullmatch('[a-z_]{1,20}', reason) else 'refused'})
            return web.Response(text='ok')
        if op == 'step':
            ms = req.query.get('ms', '')
            if (token in self.retired or not 0 <= age < 200_000_000
                    or req.query.get('session') != str(self.session)
                    or req.query.get('arm') != str(self.last.get('arm'))):
                reason = 'expired_request'
            else:
                self.retired.append(token)      # one request, one step
                reason = await self.step(req.query.get('a'), int(ms) if re.fullmatch('[0-9]{1,4}', ms) else 0,
                                         now, sight)
            if reason:
                raise web.HTTPConflict(headers={'X-Refused': reason})
            if req.query.get('eco') == '1':
                self.eco_at = now
            return web.Response(text='ok', headers={'X-Gesture': str(self.bench_gesture)})
        hold = self.bench_hold
        same = hold and hold.token == token
        if op == 'hold' and same:
            reason = self.hold_blocked(hold, now)
            if sight != (hold is self.sight_hold):
                reason = 'mode_changed'
            if req.query.get('a') != hold.action:
                reason = 'direction_changed'
        elif op == 'begin' and not hold:
            reason = self.blocked(now, sight=sight)
            if t and not reason:
                reason = self.teaching_range(req.query.get('a',''), now)
        else:
            reason = 'invalid_gesture'
        if token in self.retired or not 0 <= age < 200_000_000:
            reason = 'expired_request'
        if reason:
            if same:
                await self.release(reason)
            wait = op == 'begin' and not hold and reason == self.blocked(now, sight=sight) and self.can_wait(now, sight)
            if op == 'begin' and self.run:
                self.write(dict(type='drive_start_blocked', why=reason, waiting=wait))
            raise web.HTTPConflict(headers={'X-Start-Wait': 'yes' if wait else 'no', 'X-Refused':reason})
        response = await self.bench_input(req)
        if op == 'begin' and response.status == 200:
            self.sight_hold = self.bench_hold if sight else None
            self.service_trace(now, flush=True)
            with contextlib.suppress(Exception):
                self.trace = HoldTrace(self.bench_hold, self.session, now, self.tcp())
            pointer('begin')
        response.headers['X-Stamp'] = str(now)
        response.headers['X-Sight'] = '1' if sight else '0'
        return response

    def here(self, req):
        return req.host in (f"127.0.0.1:{self.preview}", f"localhost:{self.preview}")

    def proved(self, req):
        """Home itself asks. Any program on the Deck reaches this port, but only Home's own part can read the file."""
        try:
            secret = self.home_proof.read_bytes().strip()
        except (OSError, AttributeError):
            return False
        return self.here(req) and len(secret) >= 32 and hmac.compare_digest(req.headers.get('X-Home', '').encode('utf-8', 'replace'), secret)

    async def on_the_deck(self, req):
        """This computer's own port on the Deck: the login like everybody, or Home's proof. Only POST /pause needs neither."""
        if req.path in ('/guided', '/approach'):
            if (req.method != 'POST' or 'Origin' in req.headers or not self.proved(req)
                    or req.can_read_body):
                raise web.HTTPForbidden()
            now = station.clock()
            if req.path == '/approach':
                ok = self.approach.request(req.query, now)
                return web.json_response(self.approach.status(now), status=200 if ok else 409,
                                         headers={'Cache-Control':'no-store'})
            if self.approach.owner or self.approach.job and not self.approach.job.done():
                return web.json_response(dict(executed=False, reason='busy', guided=self.guided.status(self, now)),
                                         status=409, headers={'Cache-Control':'no-store'})
            reason = self.guided.request(self, req.query, now)
            if self.guided.owner and self.guided.token == req.query.get('token') and reason in (
                    'not_authorized','firmware_unsupported'):
                self.approach.idle()
            if self.guided.owner is not None:
                self.kick.set()  # wake the sleeping video link only
            return web.json_response(dict(executed=False, reason=reason, guided=self.guided.status(self, now)),
                                     status=409, headers={'Cache-Control': 'no-store'})
        if req.path not in ('/state', '/look', '/drive', '/resume') or not self.proved(req):
            return await self.from_lan(req)
        if req.path == '/resume' and req.method == 'POST':
            return await self.pause(req)
        now = station.clock()
        if req.path == '/look' and req.method == 'POST':
            self.look_from_home(req, now)
        elif req.path == '/drive' and req.method == 'POST':
            reason = await self.drive_from_home(req, now)
            if reason:
                return web.Response(status=409, headers={'X-Refused': reason}, text=reason)
            return web.Response(text='ok')
        elif req.path != '/state' or req.method != 'GET':
            raise web.HTTPForbidden()
        status = self.state()
        if req.path == '/state':    # Home's authenticated GET only, never the web page or /look
            status['voice_health'] = self.voice_health.summary(self.ws, station.clock())
            status['guided_link'] = self.guided.linked(self, station.clock())
            status['guided'] = self.guided.status(self, station.clock())
            status['approach'] = self.approach.status(station.clock())
        return web.json_response(status, headers={'Cache-Control': 'no-store'})

    def look_from_home(self, req, now):
        """The Deck's page is on its lit screen: what /pad is for a web page. `age`: ms since Home last saw it there."""
        age = req.query.get('age', '')
        if re.fullmatch('[0-9]{1,4}', age) and int(age) < 1500:
            self.home_seen = max(self.home_seen, now - int(age)*1_000_000)
            mine = self.nonstop or self.roam
            if not mine or mine.tab == HOME:
                self.pad_polled = max(self.pad_polled, self.home_seen)
            self.view_at = now
            self.used()

    async def drive_from_home(self, req, now):
        """One touch on the Deck: the web page's nonstop run, with the same checks and limits. Never repeated by itself."""
        token, stamp = req.query.get('token', ''), req.query.get('stamp', '')
        if self.approach_conflict(token):
            return 'busy'
        stamp = int(stamp) if re.fullmatch('[0-9]{1,20}', stamp) else 0
        if (len(token) != 36 or token in self.retired or not 0 <= now-stamp < 200_000_000 or stamp <= self.paused_at
                or req.query.get('session') != str(self.session) or req.query.get('arm') != str(self.last.get('arm'))):
            return 'expired_request'
        self.retired.append(token)
        if now-self.home_seen >= 1_000_000_000:
            return 'page_gone'
        if not (self.nonstop or self.roam):
            self.pad_polled = self.home_seen    # a web page that looks too counts no longer
        return await self.start_recorded(req.query, now, HOME, 0, 120_000, True)

    async def start_recorded(self, query, now, tab, pick, length, nonstop):
        # Only this owner's start can confirm a place. An unmarked start never
        # borrows an earlier confirmation, nor can a refused start leave one.
        if self.roam or self.nonstop or self.teaching:
            return 'busy'
        location = self.location(query)
        if 'floor' in query and not location:
            return 'teaching_unavailable'
        if reason := self.roam_refused(now):
            return reason
        self.set_floor(location)
        try:
            return (await self.start_nonstop(now, tab, pick) if nonstop else
                    await self.start_roam(length, now, tab, pick))
        finally:
            if not (self.roam or self.nonstop or self.teaching):
                self.set_floor(None)

    async def share(self, req):
        """Set the password. Only this computer's own page can do it."""
        if (req.host not in (f"127.0.0.1:{self.preview}", f"localhost:{self.preview}")
                or req.headers.get('Origin') != 'http://' + req.host or req.headers.get('X-Station') != self.ui):
            raise web.HTTPForbidden()
        return web.Response(status=204 if await self.login.set(await small(req)) else 400)

    def held(self):
        """Somebody else on this computer wants the car to stand. A file that is missing or old says so too."""
        return self.paused or self.resting()

    def resting(self):
        """The run-file is not renewed."""
        if self.run_file is None:
            return False
        try:
            made = self.run_file.stat().st_mtime_ns
        except OSError:
            return True
        now = station.clock()
        if made != self.run_touched[0]:
            self.run_touched = made, now
        # Both clocks: the wall clock may jump, and only it knows a file left from before.
        return now - self.run_touched[1] > 3_000_000_000 or abs(time.time_ns() - made) > 3_000_000_000

    def why_held(self):
        """The word for the pages: talk, hot, home (Home is gone or busy starting), lock (a stop that waits for /resume), or ''.

        Home writes its word into `home`, beside the run-file."""
        if not self.resting():
            return 'lock' if self.paused else ''
        try:
            word = self.run_file.with_name('home').read_text()[:20].strip()
        except (OSError, UnicodeDecodeError):
            word = ''
        return {'talk': 'talk', 'rover-answer': 'talk', 'hot': 'hot'}.get(word, 'home')

    def let_go(self):
        """Forget whatever drives, so that nothing renews it. The STOP itself is the caller's."""
        self.finish_teaching('expired')
        self.set_floor(None)
        if self.nonstop:
            self.end_nonstop('paused')
        self.roam = None
        if self.bench_hold:
            self.retired.append(self.bench_hold.token)
            self.bench_hold = None

    async def follow_run_file(self):
        """Stop what drives as soon as the file is no longer touched. A fresh file only unlocks, it starts nothing."""
        while True:
            await asyncio.sleep(.1)
            if self.held() and (self.nonstop or self.roam or self.bench_hold or self.moving() is not False):
                self.let_go()
                with contextlib.suppress(Exception):
                    await self.send('STOP')

    def moving(self):
        """True or False as the rover said within the last second, None when nobody knows."""
        if not self.ws or self.ws.closed or not 0 <= station.clock() - self.last_rx < 1_500_000_000:
            return None
        return self.last.get('mode') == 'ROAM' or self.last.get('active', 'STOP') != 'STOP' or not self.at_rest(station.clock())

    def state(self):
        now, f = station.clock(), self.frames[-1] if self.frames else {}
        age = now - f['ingress_ns'] if f else None
        mine, refused = self.nonstop or self.roam, self.roam_refused(now)
        return dict(paused=self.held(), why=self.why_held(), locked=self.paused, moving=self.moving(), connected=bool(self.ws and not self.ws.closed),
                    refused=refused or '', driving_by_itself=bool(self.roam or self.nonstop),
                    ended=self.roam_why or self.nonstop_why, camera_model=bool(self.eyes and self.eyes.ready),
                    picture_ms=age // 1_000_000 if age is not None else None, battery=(f.get('battery') or [None])[0],
                    front=f.get('front'), rear=f.get('rear'), firmware=(getattr(self, 'hello', None) or {}).get('ota'),
                    # for the button on the Deck's own page
                    nonstop=bool(self.nonstop), by_home=bool(mine and mine.tab == HOME), over=self.nonstop_why or self.roam_over,
                    no_start=refused or ('' if self.charged() else 'low_battery'), stamp=str(now), session=str(self.session),
                    arm=str(self.last.get('arm')))

    async def pause(self, req):
        """Another program on this computer needs the processor (a conversation on the Deck). Loopback only.

        POST /pause: nothing may start any more, whatever drives is stopped, and the answer is 200 `standing` only after
        the rover itself said so. Anything else is 503: then the camera must keep its processor. The lock stays
        in both cases until POST /resume, which starts nothing. A console that starts again is not paused."""
        if not self.here(req) or req.headers.get('X-Rover') != 'pause':
            raise web.HTTPForbidden()       # the header keeps web pages out
        if req.path == '/resume':
            self.paused = False
            return web.Response(text='resumed')
        self.paused, self.paused_at = True, station.clock()
        self.let_go()
        asked, ws = station.clock(), self.ws
        while station.clock() - asked < 3_000_000_000:
            if not ws or ws.closed or self.ws is not ws:
                break                       # it stops by itself then, but nobody here can see that
            with contextlib.suppress(Exception):
                await self.send('STOP')
            self.kick.set()                 # a resting rover is asked once a second otherwise
            await asyncio.sleep(.1)
            if (self.held() and self.ws is ws and self.last_rx - asked > 300_000_000 and self.last.get('mode') == 'WEB_BENCH'
                    and self.last.get('active') == 'STOP' and self.at_rest(station.clock())):
                return web.Response(text='standing')
        raise web.HTTPServiceUnavailable(text='not_confirmed')

    async def from_lan(self, req):
        """Everything another device may ask for goes through here, and nothing without the password."""
        if req.host != self.lan_host and not (self.home_proof and self.here(req)):
            raise web.HTTPForbidden()
        self.login.refresh()
        if self.login.valid(req.cookies.get(COOKIE)):
            if req.path == '/login':
                raise web.HTTPSeeOther('/')
            return await self.dashboard(req, lan=True)
        h = {'Cache-Control': 'no-store', 'X-Frame-Options': 'DENY', 'Referrer-Policy': 'same-origin',
             'Content-Security-Policy': "default-src 'none';style-src 'unsafe-inline';form-action 'self';frame-ancestors 'none'"}
        note, status = '', 200
        if req.path == '/login' and req.method == 'POST':
            if req.headers.get('Origin') != 'http://' + req.host:
                raise web.HTTPForbidden()
            password = parse_qs(await small(req)).get('password', [''])[0]
            cookie = await self.login.check(password, req.remote)
            if cookie:
                answer = web.Response(status=303, headers={**h, 'Location': '/'})
                answer.set_cookie(COOKIE, cookie, max_age=DAYS*86400, httponly=True, samesite='Strict', path='/')
                return answer
            wait = self.login.wait(req.remote)
            note, status = (f'试了太多次，请等 {wait} 秒' if wait else '密码不对'), 401
        elif req.path not in ('/', '/login') or req.method != 'GET':
            raise web.HTTPUnauthorized(headers=h)
        return web.Response(status=status, headers=h, content_type='text/html', text=self.login.page(note))

    async def dashboard(self, req, lan=False):
        if not lan and not self.here(req):
            raise web.HTTPForbidden()
        if req.path == '/bench' and req.method == 'POST':
            return await self.control(req)
        if req.path == '/state' and req.method == 'GET' and not lan:
            return web.json_response(self.state(), headers={'Cache-Control': 'no-store'})
        if self.lab and (req.path in ('/learning','/reviews') or req.path.startswith('/review/')):
            return await self.lab.serve(req,self)
        if req.method != 'GET':
            raise web.HTTPForbidden()
        h={'Cache-Control':'no-store','X-Frame-Options':'DENY','Content-Security-Policy':"default-src 'self';img-src 'self' blob:;script-src 'unsafe-inline';style-src 'unsafe-inline';frame-ancestors 'none'"}
        if req.path in ('/measure', '/measure.json'):
            if not lan or not self.manual or not self.home_proof:
                raise web.HTTPForbidden()
            if req.path == '/measure':
                return web.Response(text=Path(__file__).with_name('measurement.html').read_text(),
                                    content_type='text/html', headers=h)
            key, mode = req.headers.get('X-Window',''), req.headers.get('X-Survey','')
            if (not re.fullmatch('[0-9a-f]{32}',key) or mode not in ('boards','feet')
                    or req.query or req.can_read_body):
                raise web.HTTPBadRequest()
            now = station.clock()
            if self.survey and self.survey.key == key:
                if self.survey.mode != mode:
                    raise web.HTTPConflict()
                if self.survey.active(self, now):
                    self.survey.poll = now
            elif self.survey and self.survey.active(self, now):
                raise web.HTTPConflict()
            elif not self.guided.linked(self, now):
                return web.json_response(dict(state='disconnected'), headers=h)
            else:
                self.survey = Survey(self, key, mode, now)
                if self.survey.active(self, now):
                    self.kick.set()
            return web.json_response(self.survey.report(),headers=h)
        if req.path == '/pad' and self.manual:
            if not self.split_video():
                h['X-Page'] = self.page_id
                return web.Response(status=204, headers=h)
            now = station.clock()
            mine = self.nonstop or self.roam
            if not (mine and mine.tab) or (mine.tab != HOME and mine.tab == req.query.get('tab')):
                self.pad_polled = now       # a run lasts only while the page that started it looks
            sight = req.query.get('sight') == '1'
            teaching = self.teaching_pad(req.query.get('tab'), now)
            h['X-Teaching'] = teaching
            h['X-Location'] = self.floor['place']+'-'+self.floor['scene'] if self.floor else ''
            if teaching in ('demo','takeover'):
                h['X-Lesson'] = self.teaching.info['teaching_id']
            reason = 'teaching' if teaching in ('waiting','other') else self.blocked(now, sight=sight)
            roam = self.roam_refused(now)
            h['X-Roam-Other'] = '1' if mine and (mine.tab == HOME or mine.tab not in (None, req.query.get('tab'))) else '0'
            other = str(self.hello.get('other', ''))
            h['X-Other-Host'] = other if re.fullmatch('[0-9.]{7,15}', other) else ''
            h['X-Rest'] = '1' if self.napping(now) else 'waking' if self.rest_ws is self.ws else '0'
            h['X-Paused'] = self.why_held()
            h.update({'X-Nonstop': '1' if self.nonstop else '0', 'X-Nonstop-Why': self.nonstop_why if re.fullmatch('[a-z_]{0,20}', self.nonstop_why) else '',
                      'X-Roam': 'run' if self.roam or self.nonstop or self.last.get('mode') == 'ROAM' else roam or 'ready',
                      'X-Roam-Pick': '' if self.hello.get('pick') != 1 or not self.eyes else str(getattr(self.roam or self.nonstop, 'pick', 0)),
                      'X-Roam-Eyes': '1' if self.eyes and self.eyes.ready and self.hello.get('roam') == 2 else '0',
                      'X-Roam-Why': self.roam_over if (self.roam_over, self.roam_why) in (('no_eyes', 'link_timeout'), ('page_gone', 'stop'), ('page_gone', 'link_timeout')) else self.roam_why if re.fullmatch('[a-z_]{0,20}', self.roam_why) else ''})
            h.update({'X-Refused':reason or '', 'X-Sight':'1' if sight else '0', 'X-Page':self.page_id,
                      'X-Session':str(self.session), 'X-Arm':str(self.last.get('arm',0)),
                      'X-Action':self.last.get('active','STOP'), 'X-Stamp':str(now),
                      'X-Drive':'ready' if reason is None else 'locked', 'X-Step':str(self.step_limit()),
                      'X-Start-Wait':'yes' if self.can_wait(now, sight) else 'no',
                      'X-Hold':'live' if self.bench_hold and not self.hold_blocked(self.bench_hold,now) else 'stop'})
            return web.Response(headers=h)
        if req.path=='/':
            self.used()
            if lan and self.home_proof and self.manual:
                return web.Response(headers=h, content_type='text/html',
                                    text=self.page.replace('</header>', '<a style="color:#65e1bc" href="/measure">停车后 · 只读量测</a></header>', 1))
            return web.Response(headers=h, content_type='text/html', text=self.page if lan or not self.login else
                                self.page.replace('</html>', SHARE.replace('STATE', '已开' if self.login.ready else '未开')
                                                  .replace('ADDRESS', 'http://'+self.lan_host).replace('TOKEN_HERE', self.ui)+'</html>'))
        if req.path!='/frame':raise web.HTTPNotFound()
        self.view_at = station.clock()
        if req.query.get('view') != 'preview' and (self.manual or (self.lab and self.lab.model=='online')):
            self.live_at = self.view_at
        if 'after' not in req.query and req.query.get('view') != 'preview':
            self.tool_at = self.view_at         # rounds.py and others take the file next
            self.save_drive(self.driving.protect(self.view_at))
            self.save_held()
            if self.saving:
                await asyncio.gather(*(asyncio.shield(job) for job in self.saving))
        self.used(person='after' not in req.query)      # only the page itself says `after`: a tool is in use
        if self.frames and (req.query.get("after") == str(self.frames[-1]["seq"]) or
                            self.view_at-self.frames[-1]['ingress_ns']>500000000):
            try:
                await asyncio.wait_for(self.arrival.wait(), timeout=0.5)
            except asyncio.TimeoutError:
                raise web.HTTPServiceUnavailable()
        if not self.frames or not self.pic or station.clock()-self.frames[-1]['ingress_ns']>500000000:raise web.HTTPServiceUnavailable()
        f=self.frames[-1]
        if hashlib.sha256(self.pic).hexdigest()!=f['sha256']:raise web.HTTPServiceUnavailable()
        if not self.run or not (f.get('held') or (self.run.d / f"{f['seq']}.jpg").is_file()):raise web.HTTPServiceUnavailable()
        h.update(power_headers(f))
        h.update(sensor_headers(f))
        if f.get('video_ms') in (0,75,200,1000):
            h['X-Video-Ms'] = str(f['video_ms'])
        if self.manual:
            h['X-Split'] = '1' if self.split_video() else '0'
            now = station.clock()
            h.update({'X-Session':str(self.session), 'X-Arm':str(f['arm']), 'X-Stamp':str(now),
                      'X-Drive':'ready' if self.ready(now) else 'locked',
                      'X-Start-Wait':'yes' if self.can_wait(now) else 'no',
                      'X-Hold':'live' if self.bench_hold and not self.hold_blocked(self.bench_hold,now) else 'stop'})
        h.update({'X-Mode':f['jpeg_mode'],'X-Seq':str(f['seq']),'X-Action':f['active'] if f.get('active') in station.ACTIONS else 'CHECK'})
        return web.Response(body=self.pic,content_type='image/jpeg',headers=h)

def prefer_low_latency():
    """launchd runs this service below ordinary apps, so a busy Mac can pause it."""
    if sys.platform != 'darwin':
        return False
    try:
        import ctypes
        return ctypes.CDLL(None).pthread_set_qos_class_self_np(0x21, 0) == 0   # user interactive
    except (OSError, AttributeError):
        return False

async def run(key,ip,port=8765,preview=18788, manual=False, learning_python=None, demo=None, eyes=None, look=None, share=True, run_file=None, home_proof=None):
    args=SimpleNamespace(data=base/'captures',group='manual-bench' if manual else 'static',models=base/'inactive',shadow=None,teacher=None,allow_drive=False,no_remote_drive=not manual,manual_bench=manual,manual_hold=False,split='bench')
    s=Watch(args,key)
    s.preview=preview
    s.run_file, s.home_proof = run_file, home_proof
    if eyes:
        s.eyes = RoamEyes(*eyes, base/'eye-learning')
    if learning_python:
        s.enable_learning(base/"learning",learning_python,demo)
    ways = [(ip,port,'/rover',s.accept),('127.0.0.1',preview,'/{path:.*}',s.on_the_deck if home_proof else s.dashboard)]
    if manual:
        s.login, s.lan_host = Login(base/'web-login.json'), f'{ip}:{preview}'
        if share:
            ways.append((ip,preview,'/{path:.*}',s.from_lan))
    for addr,p,path,cb in ways:
        app=web.Application()
        app.router.add_get(path,cb)
        if path == '/rover' and manual:
            app.router.add_get('/video',s.accept_video)
        if p == preview and manual:
            app.router.add_post('/bench', cb)
            if addr == '127.0.0.1':
                app.router.add_post('/pause', s.pause)
                app.router.add_post('/resume', cb if home_proof else s.pause)
            if home_proof and addr == '127.0.0.1':
                for path in ('/look', '/drive', '/guided', '/approach'):
                    app.router.add_post(path, cb)
            app.router.add_post(*(('/share', s.share) if addr == '127.0.0.1' and not home_proof else ('/login', cb)))
        if p == preview and s.lab:
            app.router.add_post('/learning',cb)
            app.router.add_post('/review/{name}/labels',cb)
        runner=web.AppRunner(app,access_log=None)
        await runner.setup()
        await web.TCPSite(runner,addr,p).start()
    looking = [s.watch_roam(), s.follow_learned() if home_proof else s.learn_after_runs(base/'captures')] if s.eyes and manual else []
    if run_file and manual:
        looking.append(s.follow_run_file())
    s.tidying = asyncio.create_task(s.tidy(base/'captures'))       # nor this
    s.stalls = asyncio.create_task(stalls.watch())      # not in the gather: driving must work without it
    if home_proof and manual:
        s.approach.load(base.parent/'guided-models'/'approach.json')
        s.guided_loader = asyncio.create_task(s.guided.load(base.parent/'guided-models'/'yolo11n.onnx'))
    if look:                    # answers questions about the picture, moves nothing
        try:
            from ask_look import AskLook
            from spotter import Spotter
            s.look = asyncio.create_task(AskLook(s, Spotter(*look), station.clock).serve())     # not in the gather: it may fail
        except Exception as exc:        # driving and STOP must work without it
            print('look:', type(exc).__name__, flush=True)
    if s.lab:
        await asyncio.gather(s.watchdog(),s.lab.monitor(),s.lab.shadow(),*looking)
    elif manual:
        await asyncio.gather(s.watchdog(),*looking)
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
    parser.add_argument('--eyes', nargs=2, metavar=('PYTHON', 'MODEL'), help='Python with torch and the depth model folder: pictures help the car that drives by itself')
    parser.add_argument('--look', nargs=2, metavar=('PYTHON', 'FOLDER'), help='Python with onnxruntime and the D-FINE folder: answers "what do you see" on 127.0.0.1:18789')
    parser.add_argument('--page-here-only', action='store_true', help='no page for other devices, not even with the password')
    parser.add_argument('--run-file', type=Path, help='the car stands and nothing starts unless something touches this file every second')
    parser.add_argument('--home-proof', type=Path, help="on the Deck: this computer's own port asks for the password too, except Home, which shows what is in this private file")
    parser.add_argument('--keep-free-gb', type=float, default=.25, help='space other programs need: nothing is recorded and no run starts below it')
    args = parser.parse_args()
    if not args.keep_free_gb >= .25:
        parser.error('--keep-free-gb needs .25 or more')
    station.KEEP_FREE = int(args.keep_free_gb * 1024**3)
    lan = ipaddress.IPv4Address(args.bind)
    if not lan.is_private or lan.is_unspecified:
        parser.error("--bind needs this computer's own LAN IPv4")
    base = args.data
    print('low latency scheduling:', prefer_low_latency(), flush=True)
    asyncio.run(run(pairing(args.pair_key), args.bind, manual=args.manual_bench,
                    learning_python=args.learning_python, demo=args.demo_bundle, eyes=args.eyes, look=args.look, share=not args.page_here_only, run_file=args.run_file,
                    home_proof=args.home_proof))
