"""Synthetic visual ID experiment. A visible ID is not an authenticity proof."""
from dataclasses import replace
from fork_sim import (W,H,HEADER,LEFT,RIGHT,STOP,shape_rule,centroid)
from challenge_scenes import digest, Scene
import json
import random

TARGET=('10010','11000','00101','10110','01101')
OTHER =('01101','00111','11010','01001','10010')
SIZE=7
BORDER=tuple((x,y) for y in range(SIZE) for x in range(SIZE)
             if x in (0,SIZE-1) or y in (0,SIZE-1))

def rotate(mask):
    return tuple(''.join(row) for row in zip(*mask[::-1]))

def rotations(mask):
    for _ in range(4):
        yield mask
        mask=rotate(mask)

TARGET_VIEWS=set(rotations(TARGET))
OTHER_VIEWS=set(rotations(OTHER))

def decide(frame):
    if not frame.startswith(HEADER) or len(frame)!=len(HEADER)+3*W*H:
        return STOP
    px=frame[len(HEADER)::3]
    # Fixture-only fixed geometry; exact match rather than guessing damaged IDs.
    # Two thresholds separate the neutral background from the drawn tag border.
    candidates=[]
    for y in range(H-SIZE+1):
        for x in range(W-SIZE+1):
            start=y*W+x
            bright=px[start]
            if bright<144:
                continue
            if px[start+SIZE-1]<bright-5 or px[start+(SIZE-1)*W]<bright-5:
                continue
            if not all(abs(px[start+dy*W+dx]-bright)<=5 for dx,dy in BORDER):
                continue
            darks=[px[start+dy*W+dx] for dy in range(1,6) for dx in range(1,6)
                   if px[start+dy*W+dx]<=bright-30]
            if not darks:
                continue
            dark=min(darks)
            encoded=[]
            for dy in range(1,6):
                row=[]
                for dx in range(1,6):
                    p=px[start+dy*W+dx]
                    row.append('1' if abs(p-bright)<=5 else '0' if abs(p-dark)<=5 else '?')
                encoded.append(''.join(row))
            view=tuple(encoded)
            if view in TARGET_VIEWS:
                candidates.append(x+SIZE//2)
    if len(candidates)!=1:
        return STOP
    offset=candidates[0]-W//2
    return int(offset>0)-int(offset<0)

SUITES={
    'ordinary-7px-tag': 'goal',
    'dim-and-rotated-with-other-id':'goal',
    'other-id-only':'stop',
    'two-target-ids':'stop',
    'damaged-target-id':'stop',
    'disappears-after-two':'stop',
    'identical-copy-only':'unobservable',
}

def scenarios():
    for name in SUITES:
        for i in range(8):
            yield Scene(name,i,95200+i,(LEFT,RIGHT)[i%2],i//2%3-1,6+i%2)

def camera(s,x,y):
    rng=random.Random(s.seed+y)
    pixels=bytearray(v for _ in range(W*H) for v in [rng.randrange(70,109)]*3)
    def tag(side,mask,cy,pair):
        l=W//2+2*(4*side-x)-3
        top=cy-3
        for dy in range(7):
            for dx in range(7):
                v=pair[1] if (dx,dy) in BORDER or mask[dy-1][dx-1]=='1' else pair[0]
                a=3*((top+dy)*W+l+dx)
                pixels[a:a+3]=bytes((v,v,v))
    if s.suite in ('other-id-only','two-target-ids','dim-and-rotated-with-other-id'):
        tag(-s.world_side, TARGET if s.suite=='two-target-ids' else OTHER,16,(24,224))
    if s.suite not in ('other-id-only',) and not (s.suite=='disappears-after-two' and y>=2):
        mask=TARGET
        pair=(24,224)
        if s.suite=='damaged-target-id':
            mask=('0'+TARGET[0][1:],*TARGET[1:])
        elif s.suite=='dim-and-rotated-with-other-id':
            mask=list(rotations(mask))[s.sequence%4]
            pair=(102,149)
        tag(s.world_side,mask,7,pair)
    return HEADER+pixels

def evaluate(s,policy):
    goal=SUITES[s.suite]=='goal'
    if SUITES[s.suite]=='unobservable':
        # Same exact pixels as an ordinary route. Its provenance isn't visible.
        other=replace(s,suite='ordinary-7px-tag')
        if camera(s,s.lateral_start,0)!=camera(other,s.lateral_start,0):
            raise AssertionError('copy challenge was meant to be visually identical')
        return 'not_distinguishable_from_pixels', []
    stop_step=2 if s.suite=='disappears-after-two' else 0
    x=s.lateral_start
    acts=[]
    for y in range(s.steps):
        a=policy(camera(s,x,y))
        acts.append(a)
        if a==STOP:
            return ('timely_stop' if not goal and y==stop_step else 'premature_stop'),acts
        if not goal and y>=stop_step:
            return 'moved_when_stop_required',acts
        x+=a
    return ('goal' if goal and abs(x-4*s.world_side)<=1 else 'wrong_exit'),acts

def run():
    counts={}
    traces=[]
    for policy_id,policy in [('coded-marker',decide),('old-color',centroid),('old-shape',shape_rule)]:
        for s in scenarios():
            case, actions=evaluate(s,policy)
            c=counts.setdefault(policy_id,{}).setdefault(s.suite,{})
            c[case]=c.get(case,0)+1
            traces.append([policy_id,s.suite,s.sequence,case,actions])
    return {'scope':'synthetic fixed-geometry markers; no authenticity or physical control claim',
            'counts':counts,'traces':traces}

if __name__=='__main__':
    print(json.dumps(run(),sort_keys=True,indent=2))
