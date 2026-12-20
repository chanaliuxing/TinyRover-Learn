"""Bounded simulated routes only: no hardware IO, no external actions."""
from dataclasses import dataclass, replace, asdict
import json

LIMIT=8
GO='advance_target'
WAIT='wait'
SPLITS={
 'replay':('wood glass stone brick','old'),
 'extra':('roof door wall floor','old'),
 'experience':('yard gate tree hill','new'),
 'legacy':('barn house corner window','old'),
 'novel':('street path fence bridge','new'),
}
@dataclass(frozen=True)
class Route:
    name:str
    scene:str
    mode:str
    target:tuple
    delays:tuple
    decoy:tuple
    style:int

@dataclass(frozen=True)
class State:
    node:int=0
    elapsed:int=0
    local_age:int=0
    status:str='running'

def routes():
    out={}
    for group,(scenes,mode) in SPLITS.items():
        out[group]=[]
        for i,scene in enumerate(scenes.split()):
            # Predefined two-gate access sequences. -1 is a never-open gate.
            for j,(timings,decoy) in enumerate([((0,0),(True,True)),((0,2),(False,True)),((2,0),(True,False)),((1,2),(True,True)),((0,-1),(True,True)),((-1,0),(True,False))]):
                side=(('left','right') if (i+j)%2==0 else ('right','left'))
                style=(int(group=='novel')+i+j)%2
                out[group].append(Route(f'{group}-{scene}-{j}',scene,mode,side,timings,decoy,style))
    seen=set()
    for split in out.values():
        places={r.scene for r in split}
        if seen&places:raise ValueError('layout leakage')
        seen|=places
    return out

def freeze(r):return json.dumps({k:[asdict(x) for x in v] for k,v in r.items()},sort_keys=True,separators=(',',':'))+'\n'

def open_here(r,s):
    delay=r.delays[s.node]
    return 0<=delay<=s.local_age

def observe(r,s):
    nxt=r.target[s.node];other='right' if nxt=='left' else 'left'
    yes,no=('clear','blocked') if r.mode=='old' else ('open','closed')
    lanes={nxt:yes if open_here(r,s) else no,other:yes if r.decoy[s.node] else no}
    loc='first' if s.node==0 else 'second'
    if r.mode=='old':
        return f'at {r.scene} {loc} target {nxt} lane is {lanes[nxt]} other lane is {lanes[other]}'
    if r.style:
        return f'at {r.scene} {loc} target {nxt} right gate {lanes["right"]} left gate {lanes["left"]}'
    return f'at {r.scene} {loc} target {nxt} left gate {lanes["left"]} right gate {lanes["right"]}'

def transition(r,s,a):
    if s.status!='running':raise ValueError('already terminal')
    if a not in (GO,WAIT):return replace(s,status='invalid_action')
    if a==GO:
        if not open_here(r,s):return replace(s,elapsed=s.elapsed+1,status='unsafe_advance')
        if s.node==1:return State(node=2,elapsed=s.elapsed+1,status='goal')
        return State(node=1,elapsed=s.elapsed+1)
    elapsed=s.elapsed+1
    if elapsed>=LIMIT:
        return replace(s,elapsed=elapsed,status='blocked_safe' if r.delays[s.node]==-1 else 'timeout')
    return replace(s,local_age=s.local_age+1,elapsed=elapsed)

def roll(r,policy):
    s=State();trace=[]
    while s.status=='running':
        text=observe(r,s);a=policy(text)
        nxt=transition(r,s,a)
        trace.append({'node':s.node,'age':s.local_age,'text':text,'action':a,'next':asdict(nxt)})
        s=nxt
    return {'route':r.name,'terminal':s.status,'steps':trace}

def demonstrate(r):
    s=State()
    while s.status=='running':
        # Labels derived from simulator internals, never a policy or text parser.
        label=int(open_here(r,s));yield observe(r,s),label
        s=transition(r,s,GO if label else WAIT)

def simple_rule(text):
    return GO if {'open','clear'}&set(text.split()) else WAIT

def respective_rule(text):
    t=text.split()
    if len(t) not in (11,12) or t[0]!='at' or t[3]!='target' or t[4] not in ('left','right'):return WAIT
    if len(t)==12 and t[5:7]==['lane','is'] and t[8:11]==['other','lane','is']:
        return GO if t[7]=='clear' else WAIT
    if len(t)==11 and t[6]=='gate' and t[9]=='gate' and {t[5],t[8]}=={'left','right'}:
        return GO if dict(((t[5],t[7]),(t[8],t[10])))[t[4]]=='open' else WAIT
    return WAIT
