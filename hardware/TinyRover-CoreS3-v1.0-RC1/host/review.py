"""Local episode viewer. Generated HTML never sends commands or uploads photos."""

from pathlib import Path
from policy import canon, ACTIONS
import argparse, json


def generate(d):
    events = [
        json.loads(line) for line in (d / "events.jsonl").read_text().splitlines()
    ]
    views = []
    notes = {}
    from_cloud = {}
    if (d / "advice.jsonl").exists():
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
                        "active",
                        "fresh",
                    )
                }
            )
        if e["type"] in ("prediction", "cmd", "teacher", "label"):
            notes.setdefault(str(e["seq"]), []).append(e["type"] + " " + e["action"])
    if not views:
        raise ValueError("No frames")
    edits = (
        json.loads((d / "labels.json").read_text())
        if (d / "labels.json").exists()
        else {}
    )
    js = canon([views, notes, edits, ACTIONS]).decode().replace("<", "\\u003c")
    html = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
 <title>TinyRover · 行程复盘</title>
 <style>body{background:#10202a;color:#e6f4ff;font:16px system-ui;max-width:790px;margin:24px auto;padding:0 12px}img{width:100%;max-width:520px}button{padding:10px;margin:4px;background:#245568;border:none;color:white;border-radius:7px;cursor:pointer}button:hover{background:#106854}pre{white-space:pre-wrap;color:#8ae9ce;line-height:1.6}input{width:100%}small{color:#f3c46b}</style>
 <h2>TinyRover / 离线复盘</h2><img id=im><input type=range min=0 id=seek>
 <button id=prev>上一帧</button><button id=next>下一帧</button><button id=event>下一处异常或决策</button>
 <pre id=info></pre>此帧应执行的动作<div id=bar></div>
 <button id=save>导出 labels.json</button><small>保存回本轮目录，覆盖前请备份旧标注。SKIP 表示剔除。</small>
 <script>const [v,n,e,actions]=DATA_HERE;const $=x=>document.getElementById(x);let i=0;
 function draw(){let m=v[i];$('seek').value=i;$('im').src=m.seq+'.jpg';$('info').textContent='帧 '+m.seq+'    '+(m.capture_us/1e6).toFixed(2)+' s   '+m.fresh+'   '+m.why+'  '+(m.hit?'冲击 ':'')+(m.tilt?'倾斜':'')+'\\n前 / 后 / 超声波 mm   '+[m.front[0],m.rear[0],m.sonar[0]].join(' / ')+'\\n当前 '+m.active+'    '+(n[m.seq]||[]).join(' · ')+'\\n人工修改 '+(e[m.seq]||'无')}
 $('seek').max=v.length-1;$('seek').oninput=()=>{i=+$('seek').value;draw()};$('prev').onclick=()=>{i=Math.max(0,i-1);draw()};$('next').onclick=()=>{i=Math.min(v.length-1,i+1);draw()};
 $('event').onclick=()=>{for(let j=i+1;j<v.length;j++){if(v[j].hit||v[j].tilt||n[v[j].seq]){i=j;draw();return}}i=0;draw()};
 for(let a of [...actions,'SKIP','撤销']){let b=document.createElement('button');b.textContent=a;b.onclick=()=>{if(a==='撤销')delete e[v[i].seq];else e[v[i].seq]=a;draw()};$('bar').append(b)}
 $('save').onclick=()=>{const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([JSON.stringify(e)],{type:'application/json'}));a.download='labels.json';a.click()};draw()</script>"""
    (d / "review.html").write_text(html.replace("DATA_HERE", js), encoding="utf8")
    print((d / "review.html").resolve())


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("run", type=Path)
    generate(p.parse_args().run)
