"""Local episode viewer. Generated HTML never sends commands or uploads photos."""

from pathlib import Path
from collections import deque
from html import escape
import argparse, json, re

from aiohttp import web
from event_log import open_log
from policy import camera_rotation, canon, digest, ACTIONS
from train import save


CAPTURE_NAME = re.compile(r"[0-9]+-[a-fA-F0-9]{16}-[0-9]+")
REVIEW_HEADERS = {
    "Cache-Control": "no-store",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Resource-Policy": "same-origin",
}


def local_demo_notes(events):
    """Suggest review points only for observed physical holds with matching releases."""
    notes = {}
    frames = deque(maxlen=16)
    holds = {}
    for e in events:
        if e["type"] not in ("frame", "state"):
            continue
        identity = (e.get("epoch"), e.get("session"), e.get("id"), e.get("start"))
        epoch, session, hold, start = identity
        if e["type"] == "frame":
            frames.append(e)
        if None in identity or not hold:
            continue
        if e.get("mode") == "LOCAL" and e.get("why") == "hold":
            action = e.get("active")
            if identity in holds or action not in ACTIONS or action == "STOP":
                continue
            # Gate timestamps and the camera clock share the boot monotonic clock.
            # Only an idle frame acquired before the hold can be a decision input.
            candidates = [
                f for f in frames
                if (f.get("epoch"), f.get("session")) == (epoch, session)
                and f.get("fresh") == "fresh"
                and f.get("active") == "STOP"
                and 0 < ((start - f["capture_us"] // 1000) & 0xffffffff) <= 280
            ]
            if candidates:
                holds[identity] = (candidates[-1]["seq"], action)
        if e.get("why") == "released" and e.get("active") == "STOP" and identity in holds:
            seq, action = holds.pop(identity)
            elapsed = e.get("duration", 0)
            if e.get("last") == action and e.get("end") is not None and elapsed > 0 and (
                (e["end"] - start) & 0xffffffff
            ) == elapsed:
                notes.setdefault(str(seq), []).append(
                    f"本机按住 {action} {elapsed} ms，已观察到释放。待人工确认"
                )
    return notes


def read_events(d):
    with open_log(d) as lines:
        return [json.loads(line) for line in lines]


def read_labels(d):
    path = d / "labels.json"
    return json.loads(path.read_text()) if path.exists() else {}


def render(d, *, save_token=None, read_only=False):
    events = read_events(d)
    views = []
    manifest_path = d / "run.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.is_file() else {}
    split = manifest.get("split")
    rotation = camera_rotation(manifest.get("device", {}))
    notes = local_demo_notes(events) if split == "train" else {}
    if split != "eval" and (d / "advice.jsonl").exists():
        events += [
            dict(json.loads(line), type="teacher")
            for line in (d / "advice.jsonl").read_text().splitlines()
        ]
    for e in events:
        if e["type"] == "frame":
            views.append(
                {
                    k: e[k]
                    for k in (
                        "seq",
                        "capture_us",
                        "front",
                        "rear",
                        "sonar",
                        "hit",
                        "tilt",
                        "why",
                        "fresh",
                    )
                }
            )
            if split != "eval":
                views[-1]["active"] = e["active"]
        if split != "eval" and e["type"] in ("prediction", "cmd", "teacher", "label"):
            notes.setdefault(str(e["seq"]), []).append(e["type"] + " " + e["action"])
    if not views:
        raise ValueError("No frames")
    edits = read_labels(d)
    js = canon([views, notes, edits, ACTIONS, save_token, digest(canon(edits)), read_only])
    js = js.decode().replace("<", "\\u003c")
    html = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
 <title>TinyRover · 行程复盘</title>
 <style>body{background:#10202a;color:#e6f4ff;font:16px system-ui;max-width:790px;margin:24px auto;padding:0 12px}img{width:100%;max-width:520px}button{padding:10px;margin:4px;background:#245568;border:none;color:white;border-radius:7px;cursor:pointer}button:hover{background:#106854}pre{white-space:pre-wrap;color:#8ae9ce;line-height:1.6}input{width:100%}small{color:#f3c46b}</style>
 NAV_HERE<h2>TinyRover / 离线复盘</h2><img id=im alt="驾驶录像帧" style="transform:rotate(ROTATION_HEREdeg)"><input type=range min=0 id=seek aria-label="选择帧">
 <button id=play>播放</button><button id=prev>上一帧</button><button id=next>下一帧</button><button id=event>下一处异常或决策</button>
 <pre id=info></pre><div id=bar>此帧应执行的动作<br></div>
 <button id=save>导出 labels.json</button><small id=status role=status></small>
 <script>const [v,n,e,actions,token,initial,readOnly]=DATA_HERE;const $=x=>document.getElementById(x);let i=0,revision=initial;
 function draw(){let m=v[i];$('seek').value=i;$('im').src=m.seq+'.jpg';$('info').textContent='帧 '+m.seq+'    '+(m.capture_us/1e6).toFixed(2)+' s   '+m.fresh+'   '+m.why+'  '+(m.hit?'冲击 ':'')+(m.tilt?'倾斜':'')+'\\n前 / 后 / 超声波 mm   '+[m.front[0],m.rear[0],m.sonar[0]].join(' / ')+(m.active?'\\n当前 '+m.active+'    '+(n[m.seq]||[]).join(' · '):'')+(readOnly?'':'\\n人工修改 '+(e[m.seq]||'无'))}
 let timer=null;
 function pause(){clearTimeout(timer);timer=null;$('play').textContent='播放'}
 function advance(){
  if(i>=v.length-1){pause();return}
  timer=setTimeout(()=>{i++;draw();advance()},Math.max(16,Math.min(1000,(v[i+1].capture_us-v[i].capture_us)/1000)))
 }
 $('play').onclick=()=>{if(timer){pause();return}if(i===v.length-1){i=0;draw()}$('play').textContent='暂停';advance()};
 document.addEventListener('click',ev=>{if(ev.target.id!=='play')pause()},true);
 $('seek').max=v.length-1;$('seek').oninput=()=>{pause();i=+$('seek').value;draw()};$('prev').onclick=()=>{i=Math.max(0,i-1);draw()};$('next').onclick=()=>{i=Math.min(v.length-1,i+1);draw()};
 $('event').onclick=()=>{for(let j=i+1;j<v.length;j++){if(v[j].hit||v[j].tilt||n[v[j].seq]){i=j;draw();return}}i=0;draw()};
 if(readOnly){$('bar').hidden=true;$('save').hidden=true;$('status').textContent='台架录像可回放。'}
 else{for(let a of [...actions,'SKIP','撤销']){let b=document.createElement('button');b.textContent=a;b.onclick=()=>{if(a==='撤销')delete e[v[i].seq];else e[v[i].seq]=a;$('status').textContent='有未保存的标注';draw()};$('bar').append(b)}}
 if(token){
  $('save').textContent='保存标注';$('status').textContent='SKIP 表示剔除。';
  $('save').onclick=async()=>{
   $('save').disabled=true;$('bar').inert=true;
   try{
    const response=await fetch('labels',{method:'POST',headers:{'Content-Type':'application/json','X-Station':token},body:JSON.stringify({revision,labels:e})});
    if(!response.ok)throw Error((await response.text())||'标注未保存');
    revision=(await response.json()).revision;$('status').textContent='标注已保存，等待训练队列读取';
   }catch(error){$('status').textContent=error.message}
   finally{$('save').disabled=false;$('bar').inert=false}
  };
 }else if(!readOnly){
  $('status').textContent='将导出的文件放回本轮目录。SKIP 表示剔除。';
  $('save').onclick=()=>{const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([JSON.stringify(e)],{type:'application/json'}));a.download='labels.json';a.click()};
 }draw()</script>"""
    navigation = '<a href="/reviews" style="color:#8ae9ce">返回已保存的录像</a>' if save_token or read_only else ""
    return html.replace("NAV_HERE", navigation).replace("ROTATION_HERE", str(rotation)).replace("DATA_HERE", js)


def generate(d):
    (d / "review.html").write_text(render(d), encoding="utf8")
    print((d / "review.html").resolve())


def capture_manifest(d):
    if not CAPTURE_NAME.fullmatch(d.name) or d.is_symlink() or not (d / "DONE").is_file():
        return None
    try:
        manifest = json.loads((d / "run.json").read_text())
        return manifest if isinstance(manifest, dict) else None
    except (OSError, ValueError):
        return None


async def serve_review(req, data, token):
    if req.path == "/reviews" and req.method == "GET":
        entries = []
        for marker in sorted(data.glob("*/DONE"), reverse=True):
            d = marker.parent
            manifest = capture_manifest(d)
            if manifest:
                title = escape(f'{manifest.get("split")} · {manifest.get("group")} · {d.name}')
                entries.append(f'<li><a href="/review/{d.name}/">{title}</a></li>')
        html = '<!doctype html><meta charset=utf-8><title>驾驶录像</title><a href="/">返回控制台</a>'
        html += "<h1>已保存的驾驶录像</h1>" + (
            "<ul>" + "".join(entries) + "</ul>" if entries else "<p>暂无已保存的录像。</p>"
        )
        return web.Response(text=html, content_type="text/html", headers=REVIEW_HEADERS)

    match = re.fullmatch(r"/review/([0-9]+-[a-fA-F0-9]{16}-[0-9]+)/(.*)", req.path)
    if not match:
        raise web.HTTPNotFound()
    name, resource = match.groups()
    d = data / name
    manifest = capture_manifest(d)
    if manifest is None:
        raise web.HTTPNotFound()
    device = manifest.get("device", {}).get("device")
    editable = manifest.get("split") in ("train", "eval") and bool(device) and device != "SIM"
    if req.method == "GET" and not resource:
        return web.Response(text=render(d, save_token=token if editable else None, read_only=not editable),
                            content_type="text/html", headers=REVIEW_HEADERS)
    if req.method == "GET" and re.fullmatch(r"[1-9][0-9]*\.jpg", resource):
        image = d / resource
        if image.is_file() and not image.is_symlink():
            return web.FileResponse(image, headers={**REVIEW_HEADERS, "Content-Type": "image/jpeg"})
    if req.method == "POST" and resource == "labels":
        if req.headers.get("X-Station") != token or not editable:
            raise web.HTTPForbidden()
        try:
            body = await req.json()
        except ValueError:
            raise web.HTTPBadRequest(text="标注格式无效")
        labels = body.get("labels") if isinstance(body, dict) else None
        if not isinstance(labels, dict):
            raise web.HTTPBadRequest(text="标注格式无效")
        known = {str(e["seq"]) for e in read_events(d) if e["type"] == "frame"}
        if any(seq not in known or action not in (*ACTIONS, "SKIP") for seq, action in labels.items()):
            raise web.HTTPBadRequest(text="标注包含未知帧或动作")
        current = read_labels(d)
        if digest(canon(current)) != body.get("revision"):
            raise web.HTTPConflict(text="标注已在另一页更新，请重新打开这段录像")
        if labels != current:
            save(d / "labels.json", labels)
        return web.json_response({"revision": digest(canon(labels))}, headers=REVIEW_HEADERS)
    raise web.HTTPNotFound()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("run", type=Path)
    generate(p.parse_args().run)
