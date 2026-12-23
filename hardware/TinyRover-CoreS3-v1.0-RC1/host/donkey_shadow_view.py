"""Timestamp Donkey Car shadow events and display them on the Deck's loopback."""
import argparse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys

PAGE = """<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>TinyRover 影子推理</title>
<style>
:root { color-scheme:dark; font:16px system-ui,sans-serif; background:#111719; color:#eff6f5 }
body { margin:0 auto; padding:1.5rem; max-width:60rem }
h1 { font-size:1.35rem; margin:0 0 .6rem }
header { display:flex; align-items:start; justify-content:space-between; gap:1rem; flex-wrap:wrap }
p { margin:.4rem 0; color:#afc3c2 }
#action { font-size:2.8rem; line-height:1.1; color:#abecce; margin:.3rem 0 }
#confidence { font-variant-numeric:tabular-nums }
#status { color:#f6cd91; margin-bottom:1rem }
table { border-collapse:collapse; width:100%; text-align:left; font-variant-numeric:tabular-nums }
th,td { padding:.65rem .55rem; border-bottom:1px solid #334343; white-space:nowrap }
td:last-child { font: .82rem ui-monospace,monospace }
.wrapper { overflow:auto }
</style>
<header><div><h1>TinyRover 影子推理</h1><p id="model"></p></div>
<p>仅显示建议 · 继电器控制关闭</p></header>
<div id="action">等待推理</div>
<p id="confidence"></p>
<p id="status" role="status"></p>
<div class="wrapper"><table>
<thead><tr><th>时间</th><th>帧号</th><th>建议</th><th>置信度</th><th>会话</th><th>画面校验</th></tr></thead>
<tbody id="rows"></tbody></table></div>
<script>
const labels = {STOP:"停止",F:"前进",B:"后退",L:"左转",R:"右转",FL:"前进左转",
  FR:"前进右转",BL:"后退左转",BR:"后退右转"};
const statuses = {started:"等待有效新帧",stream_stalled:"画面或推理中断",
  console_unavailable:"取流暂不可用",frame_hash_mismatch:"画面校验失败，等待新帧",summary:"本轮已结束",stale_frame:"画面超时，等待新帧"};
const $ = id => document.getElementById(id);
const confidence = value => typeof value === "number" ? (value * 100).toFixed(1) + "%" : "—";
const action = event => event.action_zh || labels[event.action] || event.action;
const clock = time => time ? new Date(time).toLocaleTimeString("zh-CN",{hour12:false}) : "—";
const hash = event => event.hash_ok === true ? "通过" : event.hash_ok === false ? "失败" : "—";
function row(event) {
  const tr = document.createElement("tr");
  for (const value of [clock(event.observed_utc), event.seq, action(event), confidence(event.confidence),
      event.session, hash(event)]) {
    const cell = tr.insertCell();
    cell.textContent = value;
  }
  return tr;
}
async function refresh() {
  try {
    const response = await fetch("/events", {cache:"no-store"});
    if (!response.ok) throw new Error("读取失败");
    const {model,events} = await response.json();
    $("model").textContent = model;
    const predictions = events.filter(event => event.status === "prediction").reverse();
    const recent = predictions[0], last = events[events.length-1];
    const live = last?.status === "prediction" &&
      Date.now() - Date.parse(last.observed_utc) < 3000;
    $("action").textContent = live ? action(recent) : "等待新判断";
    $("confidence").textContent = recent
      ? "最近一次 · " + action(recent) + " · " + confidence(recent.confidence) + " · 帧 " + recent.seq
          + (recent.fallback ? " · 低置信回退，原始建议 " + (labels[recent.raw_top1] || recent.raw_top1 || "—") : "")
      : "";
    $("status").textContent = live ? "实时更新" : statuses[last?.status] || "暂时没有最新推理";
    $("rows").replaceChildren(...predictions.map(row));
  } catch {
    $("action").textContent = "暂时不可用";
    $("status").textContent = "无法读取本机影子记录";
  }
  setTimeout(refresh, 500);
}
refresh();
</script>
</html>
""".encode()


def normalize(event):
    if "observed_utc" not in event and isinstance(event.get("t_utc"), str):
        event["observed_utc"] = event["t_utc"]
    if "status" not in event and {"seq", "session", "action_zh", "conf"} <= event.keys():
        event["status"] = "prediction"
    if event.get("status") == "prediction":
        if event.get("hash_ok") is False:
            event["status"] = "frame_hash_mismatch"
        elif "confidence" not in event and "conf" in event:
            event["confidence"] = event["conf"]
    return event


def record(path, source):
    with path.open("a", encoding="utf-8", buffering=1) as output:
        for line in source:
            event = json.loads(line)
            if not isinstance(event, dict) or not isinstance(normalize(event).get("status"), str):
                raise ValueError("expected a shadow event")
            if not isinstance(event.get("observed_utc"), str):
                event["observed_utc"] = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
            output.write(json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n")


def recent_events(path):
    try:
        with path.open("rb") as stream:
            size = stream.seek(0, os.SEEK_END)
            offset = max(0, size - 131072)
            stream.seek(offset)
            if offset:
                stream.readline()
            lines = stream.read(max(0, size - stream.tell())).split(b"\n")[:-1]
    except FileNotFoundError:
        return []
    events = [normalize(json.loads(line)) for line in lines if line.strip()]
    if not events:
        return []
    run = events[-1].get("run")
    return [event for event in events if event.get("run") == run][-100:]


def serve(path, port, model):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/":
                kind, body = "text/html", PAGE
            elif self.path == "/events":
                kind = "application/json"
                events = recent_events(path)
                label = next((event["model_label"] for event in reversed(events)
                              if isinstance(event.get("model_label"), str)), model)
                body = json.dumps({"model": label, "events": events}, ensure_ascii=False).encode()
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as http:
        print(f"http://127.0.0.1:{http.server_port}/", flush=True)
        http.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    writer = subcommands.add_parser("record", help="timestamp shadow JSON lines from stdin")
    writer.add_argument("log", type=Path)
    viewer = subcommands.add_parser("serve", help="serve the local shadow view")
    viewer.add_argument("log", type=Path)
    viewer.add_argument("--port", type=int, default=8788)
    viewer.add_argument("--model-label", required=True)
    args = parser.parse_args()
    if args.command == "record":
        record(args.log, sys.stdin)
    else:
        serve(args.log, args.port, args.model_label)


if __name__ == "__main__":
    main()
