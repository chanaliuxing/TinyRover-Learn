"""Self-contained Deck console. Authentication is confined to the current tab."""

PAGE = r"""<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="referrer" content="no-referrer">
<title>TinyRover · 驾驶台</title>
<style>
:root{color-scheme:dark;--mint:#61f3c8;--ink:#0a1116;--panel:#121d25;--line:#273640;--dim:#a2b4bf;--rose:#ff857f}
*{box-sizing:border-box}
[hidden]{display:none!important}
body{margin:0;background:var(--ink);color:#f3f7fa;font:15px/1.45 system-ui,"PingFang SC",sans-serif;padding:0 max(14px,env(safe-area-inset-right)) env(safe-area-inset-bottom) max(14px,env(safe-area-inset-left))}
header,main{max-width:1120px;margin:auto}
header,.row,.brand,.flag{display:flex;align-items:center;justify-content:space-between;gap:10px}
header{height:74px;border-bottom:1px solid var(--line)}
.brand{font-size:21px;font-weight:760;letter-spacing:-.6px}
.brand svg{width:34px;color:var(--mint)}
small,.muted,dt{color:var(--dim);font-size:13px}
.flag{font-size:13px;color:var(--dim);gap:7px}
.flag:before{content:"";width:7px;height:7px;border-radius:50%;background:currentColor}
.online{color:var(--mint)}
button,input{border:0;border-radius:12px;font:inherit;color:inherit}
button{background:#20303b;cursor:pointer;font-weight:650;touch-action:manipulation}
button:focus-visible,input:focus-visible{outline:3px solid var(--mint);outline-offset:1px}
button:disabled{cursor:default;opacity:.42}
#logout{padding:10px 14px;font-size:13px;background:none;color:var(--dim)}
#login,section{border:1px solid var(--line);border-radius:20px;background:var(--panel);padding:20px;min-width:0}
#login{margin:12vh auto 0;max-width:410px;padding:30px}
h1,h2,p{margin:0}
h1{font-size:25px;margin-bottom:8px}
h2{font-size:17px}
input,#login button{display:block;width:100%;padding:14px;text-align:center}
input{background:#091217;border:1px solid var(--line);font:24px monospace;letter-spacing:.25em;margin:24px auto 14px}
#login button{background:var(--mint);color:#04241c}
#notice{margin-top:10px;color:var(--rose)}
main{display:grid;grid-template-columns:minmax(0,1.6fr) minmax(320px,1fr);gap:16px;padding:22px 0}
#camera{padding:0;overflow:hidden;display:flex;flex-direction:column}
#screen{display:grid;place-items:center;position:relative;background:#030609;aspect-ratio:4/3;flex:1;min-height:210px;color:var(--dim)}
#screen img{position:absolute;width:100%;height:100%;object-fit:contain}
#screen img.flip{transform:rotate(180deg)}
#screen .row{position:absolute;inset:12px 12px auto;z-index:1}
#seq,#rotate{font-size:13px;color:white;background:#03090ebd;padding:9px 12px;border:1px solid #ffffff26;border-radius:10px}
#seq{font-family:ui-monospace,monospace}
.meta{padding:14px 18px;font-variant-numeric:tabular-nums}
#manual{display:flex;flex-direction:column;justify-content:space-between;gap:10px}
#pad{display:grid;grid-template-columns:repeat(3,1fr);grid-auto-rows:1fr;gap:8px;touch-action:none;user-select:none;-webkit-user-select:none;-webkit-touch-callout:none;aspect-ratio:1.1;width:100%;max-width:400px;margin:auto}
#pad button{display:grid;align-content:center;justify-items:center;gap:3px;background:#20313d;border:1px solid #344754;font-size:13px;touch-action:none;-webkit-tap-highlight-color:transparent}
#pad svg{width:30px;pointer-events:none}
#pad button.held{background:var(--mint);color:var(--ink)}
#pad #stop{color:#ffaaa3;background:#4a2328;border-color:#8f4248}
#stop:before{content:"";width:19px;height:19px;border-radius:4px;background:var(--rose);margin:5px}
#reason{min-height:1.45em;overflow-wrap:anywhere}
#shadow{color:var(--mint);font-size:13px}
.result{font-size:23px;font-weight:700;margin:12px 0 4px;overflow-wrap:anywhere}
#modelId,#detail{overflow-wrap:anywhere}
progress{width:100%;height:7px;accent-color:var(--mint)}
@media(max-width:750px){
header{height:52px}.brand{font-size:18px}.brand svg{width:27px}
main{grid-template-columns:1fr 1fr;gap:9px;padding:10px 0}
#camera,#manual{grid-column:1/-1}
#screen{aspect-ratio:auto;min-height:0;flex:none;height:min(62vw,33svh)}
section{padding:12px;border-radius:15px}.meta{padding:9px 12px}
#manual{gap:6px}#pad{aspect-ratio:auto;height:clamp(174px,30svh,270px);gap:5px}
#pad svg{width:23px}#pad button{font-size:12px;gap:1px}
h2{font-size:15px}.result{font-size:18px;margin-top:6px}
#shadow,.muted,small,.flag{font-size:12px}#logout{padding:9px 4px}
}
@media(orientation:landscape) and (max-height:550px){
header{height:44px}main{grid-template-columns:1.4fr 1fr;gap:9px;padding:8px 0}
#camera,#manual{grid-column:auto}
#screen{aspect-ratio:auto;flex:1;min-height:0}
#manual{padding:8px;gap:4px}#pad{aspect-ratio:auto;height:max(156px,calc(100svh - 132px))}
#pad svg{width:20px}#pad button{font-size:11px;gap:0}
}
</style>
<header>
<div class="brand"><svg viewBox="0 0 36 32" fill="none" stroke="currentColor" stroke-width="3" aria-hidden="true"><rect x="6" y="7" width="24" height="16" rx="5"/><path d="M2 12v9m32-9v9M12 12v6m12-6v6M8 27h20M18 7V2"/></svg>TinyRover</div>
<div class="row"><span id="link" class="flag">Deck 控制台</span><button hidden id="logout">退出</button></div>
</header>
<form id="login">
<h1>连接到 Deck</h1>
<label class="muted" for="code">请输入 Deck 上显示的 8 位访问码。</label>
<input id="code" required type="password" inputmode="numeric" autocomplete="off" pattern="[0-9]{8}" maxlength="8" placeholder="••••••••">
<button id="connect">连接</button>
<p id="notice" role="alert"></p>
</form>
<main hidden id="console">
<section id="camera">
<div id="screen">
<div class="row"><span id="seq">CoreS3</span><button id="rotate" aria-pressed="false">旋转 180°</button></div>
<span id="empty">等待摄像头画面</span>
<img id="video" hidden alt="CoreS3 实时画面">
</div>
<div class="row meta"><span>车端动作 <b id="active">—</b></span><small id="age">等待连接</small></div>
</section>
<section id="manual">
<div class="row"><h2>遥控驾驶</h2><small>按住行驶 · 松开即停</small></div>
<div id="pad"></div>
<p id="reason" class="muted" role="status">等待状态</p>
</section>
<section>
<div class="row"><h2>模型判断</h2><span id="shadow">仅观察</span></div>
<div id="prediction" class="result">等待判断</div>
<p id="modelId" class="muted"></p>
</section>
<section>
<div class="row"><h2>自动训练</h2><small id="samples"></small></div>
<div id="training" class="result">等待状态</div>
<progress hidden id="progress" max="1" aria-label="训练进度"></progress>
<p id="detail" class="muted"></p>
</section>
</main>
<script>
'use strict';
const $ = id => document.getElementById(id);
const names = {FL:'前进左转',F:'前进',FR:'前进右转',L:'左转',STOP:'停止',R:'右转',BL:'后退左转',B:'后退',BR:'后退右转'};
const angles = [-45,0,45,-90,0,90,-135,180,135];
let token='', gesture=0, held=null, state=null, polling=false, last=0, flip=false, error='';
const now=()=>performance.now();
const pct=n=>Math.round(n*100)+'%';
async function api(path,body,key=token,leaving=false){
  const headers={'Content-Type':'application/json'};
  if(key) headers.Authorization='Bearer '+key;
  const abort=new AbortController();
  const timeout=setTimeout(()=>abort.abort(),path==='/state'?600:path==='/drive'&&!leaving?140:5000);
  try{
    const res=await fetch(path,{method:body?'POST':'GET',headers,body:JSON.stringify(body),
                               cache:'no-store',keepalive:leaving,signal:abort.signal});
    if(res.status===401 && key && token===key) reset('连接已过期，请重新输入访问码。');
    if(!res.ok) throw Error('request failed');
    return res.status===204 ? {} : await res.json();
  }finally{clearTimeout(timeout);}
}
function reset(message){
  const old=token;
  token=''; held=null; state=null; error=''; last=0;
  $('console').hidden=$('logout').hidden=true;
  $('login').hidden=false; $('notice').textContent=message;
  $('link').classList.remove('online'); $('link').textContent='Deck 控制台';
  $('video').hidden=true; $('video').removeAttribute('src');
  $('empty').hidden=false;
  render();
  return old;
}
$('login').onsubmit=async e=>{
  e.preventDefault();
  if($('connect').disabled) return;
  $('connect').disabled=true; $('notice').textContent='';
  try {
    const auth=await api('/login',{code:$('code').value});
    if(!auth.token) throw Error();
    token=auth.token;
    $('login').hidden=true; $('console').hidden=$('logout').hidden=false;
    poll();
  } catch { $('notice').textContent='连接失败，请检查访问码和网络。'; }
  finally { $('code').value=''; $('connect').disabled=false; }
};
$('logout').onclick=()=>{
  release();
  const old=reset('');
  api('/logout',{},old,true).catch(()=>{});
};
$('rotate').onclick=()=>{
  flip=!flip;
  $('video').classList.toggle('flip',flip);
  $('rotate').setAttribute('aria-pressed',String(flip));
  $('rotate').textContent=flip?'恢复原向':'旋转 180°';
};
function freshTicket(){
  return state && state.ticket_ms-(now()-last)>35;
}
function ready(){
  return token && state?.live && state.drive && state.ticket && !document.hidden &&
         now()-last<300 && !$('video').hidden;
}
function render(){
  const live=state?.live && !$('video').hidden;
  if(token){
    $('link').classList.toggle('online',!!live);
    $('link').textContent=live?'实时画面':state?'等待画面':'连接中';
  }
  $('seq').textContent=live?'CoreS3  #'+state.seq:'CoreS3';
  $('age').textContent=live && Number.isFinite(state.age_ms)?'帧龄 '+state.age_ms+' ms':'画面不可用';
  $('active').textContent=names[state?.active] || '—';
  const m=state?.model, t=state?.training;
  const phase={diagnostic:'诊断权重 · 未经实车训练',approved:'已批准',unavailable:'暂不可用',
    waiting:'等待数据',queued:'任务待完成',paused:'暂停',improved:'有改进',tie_only:'持平',
    no_improvement:'未提升',inputs_changed:'数据已更新',low_conf:'低置信度',sensor_unknown:'传感器数据不足',sensor_block:'传感器拦截'};
  $('prediction').textContent=live && names[m?.action] ?
    names[m.action] : '等待判断';
  $('modelId').textContent=[phase[m?.status],m?.id,names[m?.raw] && '原始判断 '+names[m.raw],Number.isFinite(m?.confidence)?pct(m.confidence):'',phase[m?.filter]].filter(Boolean).join(' · ');
  $('training').textContent=(phase[t?.status] || '等待状态')+(Number.isFinite(t?.progress)?' '+pct(t.progress):'');
  $('samples').textContent=Number.isInteger(t?.samples)?t.samples+' 样本':'';
  $('progress').hidden=!Number.isFinite(t?.progress);
  $('progress').value=t?.progress || 0;
  $('detail').textContent=t?.detail || '';
  $('reason').textContent=error || (held?'按住中 · '+names[held.action]:
    !live?'等待实时画面':state.busy?'其他设备正在驾驶':state.reason || (ready()?'按住方向键 · 车端将检查安全条件':'仅观察'));
  for(const b of $('pad').children){
    if(b.id!=='stop') b.disabled=!ready() || (!!state.busy && !held);
    b.classList.toggle('held',b===held?.button);
  }
}
function clearLive(){
  state=null; last=0;
  $('video').hidden=true; $('empty').hidden=false;
  release(); render();
}
async function poll(){
  if(!token || polling || document.hidden) return;
  polling=true;
  const key=token, start=now();
  try{
    const s=await api('/state');
    if(token!==key || document.hidden) return;
    if(s.live && s.image){
      const img=new Image();
      img.src=s.image;
      await img.decode();
      if(token!==key || document.hidden) return;
      if(now()-start>=300) throw Error();
      img.id='video'; img.alt='CoreS3 实时画面';
      img.classList.toggle('flip',flip);
      $('video').replaceWith(img);
      $('empty').hidden=true;
    }else{
      $('video').hidden=true; $('empty').hidden=false;
    }
    state=s; last=start;
    if(!ready()) release();
    render();
  }catch{ if(key===token) clearLive(); }
  finally{ polling=false; }
}
// Release cannot wait behind an outstanding down or hold. The Deck fences late gestures.
function release(stop=false){
  const h=held;
  held=null;
  if(stop) error='';
  if(!token || (!h && !stop)) return;
  const key=token;
  api('/drive',{op:stop?'stop':'up',gesture:h?.gesture ?? gesture,action:h?.action || 'STOP'},key,true)
    .catch(()=>{if(key===token){error='未收到停止回执，请检查连接';render();}});
  render();
}
function send(h,op){
  if(held!==h) return;
  if(!ready() || (op==='hold' && now()-h.sent>=130)){
    error='连接延迟，请重新按下'; release(); return;
  }
  // Avoid sending a renewal with a picture about to expire. Only the next
  // live pointer tick may use a new picture. Never queue a down or retry a POST.
  if(!freshTicket()){
    if(op==='down'){error='画面更新中，请重新按下'; release();}
    poll();
    return;
  }
  h.sent=now();
  api('/drive',{op,gesture:h.gesture,action:h.action,ticket:state.ticket})
    .catch(()=>{if(held===h){error='遥控请求失败，请检查连接与安全条件';release();}});
}
Object.keys(names).forEach((action,i)=>{
  const b=document.createElement('button');
  b.textContent=names[action];
  $('pad').append(b);
  if(action==='STOP'){
    b.id='stop';
    b.onpointerdown=()=>release(true);
    b.onclick=e=>{if(!e.detail)release(true);};
    return;
  }
  b.disabled=true; b.dataset.action=action;
  b.insertAdjacentHTML('afterbegin','<svg viewBox="0 0 32 32" aria-hidden="true" style="transform:rotate('+angles[i]+'deg)"><path d="M16 27V5M6 15 16 5l10 10" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/></svg>');
  b.onpointerdown=e=>{
    e.preventDefault();
    if(held || !ready() || state.busy || !e.isPrimary || e.button!==0) return;
    b.setPointerCapture(e.pointerId);
    error='';
    held={button:b,id:e.pointerId,action,gesture:++gesture};
    send(held,'down'); render();
  };
  b.onlostpointercapture=e=>{if(e.pointerId===held?.id)release();};
  b.onpointermove=e=>{
    if(held?.id!==e.pointerId) return;
    const r=b.getBoundingClientRect();
    if(!e.buttons || e.clientX<r.left || e.clientX>r.right || e.clientY<r.top || e.clientY>r.bottom) release();
  };
});
for(const event of ['pointerup','pointercancel','blur','pagehide','contextmenu']){
  window.addEventListener(event,()=>release(),true);
}
document.addEventListener('visibilitychange',()=>{if(document.hidden)clearLive();else poll();});
window.addEventListener('keydown',e=>{if(e.key==='Escape' && token) release(true);});
setInterval(poll,75);
setInterval(()=>{
  if(state && now()-last>=300) clearLive();
  if(held && now()-held.sent>=50) send(held,'hold');
},10);
</script>
</html>"""
