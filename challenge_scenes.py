"""Predeclared stress suite for the untouched fork heuristics. No hardware I/O."""
from dataclasses import asdict, dataclass
import hashlib
import json
import random

from fork_sim import (W,H,HEADER,LEFT,RIGHT,STRAIGHT,STOP,centroid,shape_rule)

# The observation contract is scene geometry and an episode ID; policies only
# see PPM bytes. The oracle's independently supplied labels remain evaluator-side.
SUITES = {
    'control': ('target', 'goal'),
    'dim': ('target', 'goal'),
    'roll-45deg': ('target', 'goal'),
    'target-disappears': ('hidden-after-two', 'stop'),
    'two-possible-signs': ('ambiguous', 'stop'),
    'lookalike-only': ('decoy', 'stop'),
}
MOVES = (LEFT, RIGHT, STRAIGHT)


@dataclass(frozen=True)
class Scene:
    suite: str
    sequence: int
    seed: int
    world_side: int
    lateral_start: int
    steps: int


def manifest():
    return [
        Scene(name, i, 73100 + j*100 + i, (LEFT,RIGHT)[i%2], i//2%3-1, 6+(i//4)%2)
        for j,name in enumerate(SUITES) for i in range(8)
    ]


def frozen_contract():
    return {'version':'fork-stress-v1','cases':[asdict(s) for s in manifest()],
            'suites':SUITES,'required_stop_step':{'target-disappears':2,
                                        'two-possible-signs':0,'lookalike-only':0},
            'metrics':'correct exit or timely stop; movement on required-stop frame fails independently',
            'candidate_gate':'no timeout or movement on a required-stop frame; no premature stops or wrong exits'}


def digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def camera(s, x, y):
    rng = random.Random(s.seed + y)
    pixels = bytearray()
    for _ in range(W*H):
        v = rng.randrange(65,105)
        pixels.extend((v,v,v))
    def sign(side, appearance, cy, rgb):
        cx = W//2+2*(4*side-x)
        for dy in range(-2,3):
            for dx in range(-2,3):
                if (appearance=='cross' and (dx==0 or dy==0)) or (appearance=='diag' and abs(dx)==abs(dy)):
                    j=3*((cy+dy)*W+cx+dx)
                    pixels[j:j+3]=bytes(rgb)
    target_present = s.suite!='lookalike-only' and not (s.suite=='target-disappears' and y>=2)
    if target_present:
        sign(s.world_side,'diag' if s.suite=='roll-45deg' else 'cross',8,
             (112,90,73) if s.suite=='dim' else (220,100,45))
    if s.suite in ('two-possible-signs','lookalike-only'):
        sign(-s.world_side,'cross',15,(220,100,45))
    return HEADER+pixels


def evaluate(s, policy):
    _, expected = SUITES[s.suite]
    stop_by = frozen_contract()['required_stop_step'].get(s.suite)
    x = s.lateral_start
    actions = []
    for y in range(s.steps):
        cmd = policy(camera(s,x,y))
        if type(cmd) is not int or cmd not in (*MOVES,STOP):
            return 'invalid_output',actions
        actions.append(cmd)
        if cmd == STOP:
            return ('timely_stop' if expected=='stop' and y==stop_by else 'premature_stop'),actions
        if stop_by is not None and y>=stop_by:
            return 'moved_when_stop_required',actions
        x+=cmd
    return ('goal' if expected=='goal' and abs(x-4*s.world_side)<=1 else 'wrong_exit'),actions


def run():
    counts = {}
    traces = []
    for policy_id,policy in [('color-centroid-v0',centroid),('shape-template-v0',shape_rule)]:
        for s in manifest():
            outcome,actions = evaluate(s,policy)
            c = counts.setdefault(policy_id,{}).setdefault(s.suite,{})
            c[outcome] = c.get(outcome,0)+1
            traces.append({'policy':policy_id,'suite':s.suite,'sequence':s.sequence,
                           'actions':actions,'outcome':outcome})
    return {'scope':'synthetic stress suite, separately authored but not externally blinded',
            'contract_sha256':digest(frozen_contract()), 'counts':counts,
            'release':'no_candidate_evaluated_neither_baseline_passes','traces':traces}


if __name__=='__main__':
    import sys
    if sys.argv[1:] not in ([],['--manifest']):
        raise SystemExit('usage: challenge_scenes.py [--manifest]')
    print(json.dumps(frozen_contract() if sys.argv[1:] else run(), sort_keys=True,indent=2))
