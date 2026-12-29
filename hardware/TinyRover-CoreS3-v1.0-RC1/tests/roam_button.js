// The start button while the link flickers. Runs the page's own code with a small stand-in for the browser: node tests/roam_button.js
const fs=require('fs'),assert=require('assert'),path=require('path');
const page=fs.readFileSync(path.join(__dirname,'../host/mac_controls.html'),'utf8');
const cut=(a,b)=>{const i=page.indexOf(a),j=page.indexOf(b,i);assert(i>=0&&j>i,a);return page.slice(i,j)};
const code=cut("const roamButton=","let lock=null;")+cut("async function startRoam","function driveStatus")+cut("function release(","\n}")+"\n}";
function world(){
  const el={},sent=[];let now=10000;
  const document={hidden:false,getElementById:id=>el[id]??={dataset:{},value:'x'}};
  const api=new Function('document','performance','fetch','awake','moveBox','moveTo','nonstopButton','nonstopWhy','uuid','tab','AbortSignal',
    'let pressed=null,moveLink=null,lastError="";const request=async()=>{},clearTimeout=()=>{};'+code+';return {roamStatus,startRoam,release,dropWant,button:roamButton,note:roamNote}')(document,{now:()=>now},
    async u=>{sent.push(u);return{ok:true,headers:{get:()=>null}}},()=>{},{},{value:'x'},{dataset:{}},{},()=>'id','t',{timeout:()=>0});
  const say=(state,arm='1',session='s',lot='',paused='')=>api.roamStatus({get:k=>({'X-Roam':state,'X-Paused':paused,'X-Roam-Pick':lot,'X-Session':session,'X-Arm':arm,'X-Stamp':String(now)})[k]??null});
  return{...api,say,sent,document,el,wait:ms=>now+=ms};
}
let w;
// Talk, heat and an unconfirmed stop cancel a pending request. Recovery only unlocks the button.
for (const [why,word] of [['talk','正在对话'],['hot','太热'],['lock','停车'],['home','主界面']]) {
  w=world();w.say('ready');w.say('control_timeout');w.startRoam(true);
  w.say('paused','1','s','',why);
  assert(w.button.disabled && w.note.textContent.includes(word));
  w.say('ready');assert(!w.button.disabled);assert.equal(w.sent.length,0);
}
// The way by lot: hidden and never sent for older firmware, off until chosen, kept by a press that waits for the link.
w=world();w.say('ready');assert(w.el.pickBox.hidden);w.el.pick.value='25';w.startRoam(false);assert(!w.sent[0].includes('pick='));
w=world();w.say('ready','1','s','0');assert(!w.el.pickBox.hidden);w.el.pick.value='';w.startRoam(false);assert(!w.sent[0].includes('pick='));
w=world();w.say('ready','1','s','0');w.el.pick.value='25';w.startRoam(true);assert(w.sent[0].includes('pick=25'));w.say('run','1','s','25');assert(w.el.pick.disabled&&w.note.textContent.includes('每 4 次有 1 次抽签'));
w=world();w.say('ready','1','s','0');w.say('control_timeout','1','s','0');w.el.pick.value='50';w.startRoam(false);w.el.pick.value='';w.say('ready','1','s','0');assert(w.sent[0].includes('pick=50'));
assert(/<select id=pick[^>]*><option value="" selected>关/.test(page));
w=world();w.say('ready');w.wait(50);w.say('control_timeout');assert(!w.button.disabled);      // stays usable
w.startRoam(true);assert.equal(w.sent.length,0);w.wait(200);w.say('control_pending');assert.equal(w.sent.length,0);
w.say('ready');assert.equal(w.sent.length,1);assert(w.sent[0].includes('on=1')&&w.sent[0].includes('stamp=10250'));      // once, with the new status
w.say('ready');w.say('ready');assert.equal(w.sent.length,1);
w=world();w.say('ready');w.say('control_timeout');w.startRoam(false);w.wait(3100);w.say('control_timeout');w.say('ready');assert.equal(w.sent.length,0);      // too late
w=world();w.say('ready');w.say('control_timeout');w.startRoam(false);w.release('stop',true);w.say('ready');assert.equal(w.sent.length,0);      // stop
w=world();w.say('ready');w.say('control_timeout');w.startRoam(false);w.document.hidden=true;w.say('ready');assert.equal(w.sent.length,0);      // page left
for(const no of ['no_eyes','imu_interlock','low_battery','busy','locked']){w=world();w.say('ready');w.say(no);assert(w.button.disabled,no);w=world();w.say('ready');w.say('control_timeout');w.startRoam(false);w.say(no);w.say('ready');assert.equal(w.sent.length,0,no)}
w=world();w.say('control_timeout');assert(w.button.disabled);      // never ready yet
w=world();w.say('ready');w.startRoam(false);assert.equal(w.sent.length,1);
// A stop at the car or on another page, or a new connection, while the press waits: never a start.
for(const [arm,session] of [['2','s'],['1','new']]){w=world();w.say('ready');w.say('control_timeout');w.startRoam(true);w.wait(200);w.say('ready',arm,session);w.say('ready',arm,session);assert.equal(w.sent.length,0);assert(w.note.textContent.includes('再按一次'))}
w=world();w.say('ready');w.say('control_timeout');w.startRoam(true);w.say('control_timeout','2');w.say('ready','2');assert.equal(w.sent.length,0);
w=world();w.say('ready');w.say('control_timeout');w.startRoam(true);w.dropWant('gone');w.say('ready');assert.equal(w.sent.length,0);      // no connection at all
// Pressed late in a gap: the wait counts from the press, and no longer than 3 s.
w=world();w.say('ready');w.wait(2900);w.say('control_timeout');w.startRoam(false);w.wait(250);w.say('control_timeout');w.wait(100);w.say('ready');assert.equal(w.sent.length,1);
w=world();w.say('ready');w.say('control_timeout');w.startRoam(false);w.release('stop',true);assert(!w.note.textContent.includes('就开始'));
// Whatever was dropped before, a driving car always shows how to stop it, and a refusal its own reason.
w=world();w.say('ready');w.startRoam(false);w.say('control_pending');w.startRoam(false);w.say('run','2');assert.equal(w.sent.length,1);assert(w.note.textContent.includes('点停止'));
w=world();w.say('ready');w.say('control_timeout');w.startRoam(false);w.release('stop',true);w.say('run');assert(w.note.textContent.includes('点停止'));
w=world();w.say('ready');w.say('control_timeout');w.startRoam(false);w.say('low_battery');assert(w.note.textContent.includes('20%'));
// Even if the browser fires its timers in the background, no pad request goes out.
// A return has a new tab so that losing the leave request cannot resume a drive.
const events={},sent=[],timers=[],target={addEventListener:(k,f)=>events[k]=f},doc={...target,hidden:true};
const bg=new Function('window','document','release','request','newTab','setTimeout','fetch','AbortSignal',
  "let tab='old',roamLink=1,moveLink=1,link=1,readyAt=10;const sightMode={checked:false};"+
  cut('function leavePage(', "window.addEventListener('keydown',e=>{if(e.code==='Space'")+
  cut('async function pollPad()', '// Left alone')+
  ";return {pollPad,tab:()=>tab,stale:()=>!!(roamLink||moveLink||link)}")(
    target,doc,()=>{},(op,g,why)=>{sent.push([op,why]);return Promise.resolve()},()=> 'new',
    f=>timers.push(f),u=>{sent.push(u);return new Promise(()=>{})},{timeout:()=>0});
events.visibilitychange();assert.deepEqual(sent,[['leave','hidden']]);assert(!bg.stale());
bg.pollPad();for(let i=0;i<5;i++)timers.shift()();
assert.equal(sent.length,1);doc.hidden=false;events.visibilitychange();timers.shift()();
assert(sent[1].startsWith('/pad?tab=new&'));events.pagehide();assert.deepEqual(sent[2],['leave','pagehide']);
console.log('roam button OK');
