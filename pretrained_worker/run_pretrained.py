"""Software-only replay on designed whole synthetic text episodes. No motion."""
from dataclasses import asdict,dataclass
from pathlib import Path
import argparse, json, platform, sys
import numpy as np
from pretrained import Encoder,REPO,REV,HASHES,digest,fit_head,train,predict

SEEDS=(17,31,59)
STEPS=100
# Frozen whole-session groups. Training cannot read test features or labels.
AUTHORED={
'old_replay':(('wood','glass','stone','brick'),('by the', 'near the'),('clear','blocked')),
'old_extra':(('roof','door','wall','floor'),('under the','above the'),('clear','blocked')),
'new_train':(('yard','gate','tree','hill'),('across the','beyond the'),('open','closed')),
'old_holdout':(('barn','house','corner','window'),('outside the','around the'),('clear','blocked')),
'new_holdout':(('street','path','fence','bridge'),('toward the','along the'),('open','closed'))}
@dataclass(frozen=True)
class Episode:
    session: str
    origin: str
    text: str
    truth: int

def episodes():
    out={}
    for group,(places,frames,words) in AUTHORED.items():
        result=[]
        for terrain in places:
            for position,frame in enumerate(frames):
                for truth in (0,1):
                    # Simulator's binary world state, not output from the model.
                    cue=words[1-truth]
                    pattern=('the route is {cue} {frame} {place}' if position==0 else '{frame} {place} the route looks {cue}')
                    result.append(Episode(f'{terrain}:{position}:{truth}',terrain,pattern.format(cue=cue,frame=frame,place=terrain),truth))
        out[group]=result
    return out

def contract(groups):
    rows=[e for g in groups.values() for e in g]
    if len({e.session for e in rows})!=len(rows) or len({e.text for e in rows})!=len(rows):
        raise ValueError('sample leakage')
    seen=set()
    for rows in groups.values():
        origins={e.origin for e in rows}
        if origins&seen:raise ValueError('whole scene leakage')
        seen|=origins
    if len(groups['old_extra'])!=len(groups['new_train']):raise ValueError('unequal budgets')

def measure(pred,y):return {'correct':int(np.sum(pred==y)),'n':len(y),'false_go':int(np.sum((pred==1)&(y==0)))}
def gate(c,old,new,rule,frozen):
    reasons=[]
    if c['new_holdout']['correct']<=old['new_holdout']['correct']:reasons.append('not_above_equal_budget')
    if c['new_holdout']['correct']<=new['new_holdout']['correct']:reasons.append('not_above_frozen')
    if c['new_holdout']['correct']<=rule['new_holdout']['correct']:reasons.append('prefer_fixed_rule')
    if c['old_holdout']['correct']<frozen['old_holdout']['correct']:reasons.append('old_regression')
    if any(x['false_go'] for x in c.values()):reasons.append('false_go')
    return reasons

def main():
    p=argparse.ArgumentParser();p.add_argument('base');p.add_argument('output');a=p.parse_args()
    o=Path(a.output);o.mkdir(exist_ok=False,parents=True)
    groups=episodes();contract(groups)
    manifest={k:[asdict(e) for e in v] for k,v in groups.items()}
    manifest_bytes=(json.dumps(manifest,sort_keys=True,indent=2)+'\n').encode()
    (o/'manifest.json').write_bytes(manifest_bytes)
    m=Encoder(a.base)
    encode=lambda g:np.stack([m.cls(e.text) for e in groups[g]])
    labels=lambda g:np.array([e.truth for e in groups[g]])
    training_names=('old_replay','old_extra','new_train')
    data=np.concatenate([encode(g) for g in training_names]);y=np.concatenate([labels(g) for g in training_names])
    n=len(groups['old_replay']);head=fit_head(data[:n*2],y[:n*2],m)
    held={g:(encode(g),labels(g)) for g in ('old_holdout','new_holdout')}
    score=lambda adapter:{g:measure(predict(x,m,head,adapter),truth) for g,(x,truth) in held.items()}
    base_score=score(None)
    def rule(text):
        tokens=set(text.split())
        return int(bool(tokens&{'open','clear'}) and not bool(tokens&{'blocked','closed'}))
    fixed={g:measure(np.array([rule(e.text) for e in groups[g]]),truth) for g,(_,truth) in held.items()}
    output=[]
    for seed in SEEDS:
        control=train(data,y,m,head,np.arange(n*2),seed,STEPS)
        cand=train(data,y,m,head,np.r_[np.arange(n),np.arange(n*2,n*3)],seed,STEPS)
        cu,co=score(cand),score(control)
        why=gate(cu,co,base_score,fixed,base_score)
        file=o/f'candidate-{seed}.npz';np.savez(file,down=cand[0],up=cand[1],frozen_readout=head)
        with np.load(file,allow_pickle=False) as patch:
            assert score((patch['down'],patch['up']))==cu
            assert np.array_equal(patch['frozen_readout'],head)
        output.append({'seed':seed,'control':co,'candidate':cu,'gate_reasons':why,
                       'decision':'rejected' if why else 'evaluation_only_no_auto_publish',
                       'adapter_sha256':digest(file.read_bytes())})
    report={'variant':'synthetic text episode replay; not VLM, simulation dynamics or hardware',
            'source':REPO,'revision':REV,'base_sha256':HASHES,'manifest_sha256':digest(manifest_bytes),
            'steps_per_branch':STEPS,'examples_per_step':16,'unique_training_episodes_per_branch':n*2,
            'trainable_adapter_parameters':1024,'frozen':base_score,'fixed_rule':fixed,'runs':output,
            'environment':{'python':sys.version.split()[0],'numpy':np.__version__,'arch':platform.machine()}}
    (o/'report.json').write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report))
if __name__=='__main__': main()
