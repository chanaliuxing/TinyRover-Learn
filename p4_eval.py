"""Compare complete offline trajectories, not per-frame classifications."""
import argparse,json,sys
from collections import Counter
from functools import lru_cache
from pathlib import Path
import numpy as np
from p4_episode import (routes, freeze, demonstrate, observe, State, roll,
                         respective_rule,simple_rule,GO,WAIT)

HERE=Path(__file__).parent
sys.path.insert(0,str(HERE/'pretrained_worker'))
from pretrained import Encoder,digest,fit_head,train,predict,REV
MANIFEST='be31618995234c71d60d93fac3c0218ba298eb00fc9e9232961479f5c5e6dead'
SEEDS=(17,31,59)
STEPS=100
COUNT_PER_CLASS=12
def collect(group,memo,seed):
    examples={}
    for r in group:
        for text,y in demonstrate(r):
            if text in examples and examples[text]!=y:raise ValueError('ambiguous training cue')
            examples[text]=y
    rng=np.random.default_rng(seed);out=[]
    for y in (0,1):
        selected=sorted(t for t,v in examples.items() if v==y)
        if len(selected)<COUNT_PER_CLASS:raise ValueError(f'too few unique examples: {len(selected)}')
        for i in rng.permutation(len(selected))[:COUNT_PER_CLASS]:
            out.append((memo(selected[i]),y))
    return out

def summarize(trials):
    count=Counter(r['terminal'] for r in trials)
    return {k:count[k] for k in ('goal','blocked_safe','unsafe_advance','timeout','invalid_action')}

def gate(candidate,old,keepers):
    why=[]
    if any(row['unsafe_advance'] or row['invalid_action'] for row in candidate.values()):why.append('unsafe_or_invalid')
    if candidate['legacy']['goal']<old['legacy']['goal']:why.append('old_route_regression')
    for name,ctrl in keepers.items():
        if candidate['novel']['goal']<=ctrl['novel']['goal']:why.append('no_novel_gain_over_'+name)
    return why

def evaluate(base,out):
    fixture_bytes=(HERE/'p4-layouts.json').read_bytes()
    splits=routes()
    if digest(fixture_bytes)!=MANIFEST or fixture_bytes!=freeze(splits).encode():raise ValueError('layout manifest mismatch')
    model=Encoder(base);memo=lru_cache(maxsize=4096)(model.cls)
    sets=[collect(splits[g],memo,47) for g in ('replay','extra','experience')]
    n=len(sets[0])
    x=np.stack([row[0] for s in sets for row in s]);y=np.array([row[1] for s in sets for row in s])
    head=fit_head(x[:2*n],y[:2*n],model)
    evidence={}
    def run(name,policy):
        results={k:[roll(r,policy) for r in splits[k]] for k in ('legacy','novel')}
        evidence[name]=results
        return {k:summarize(v) for k,v in results.items()}
    def learned(adapter):
        return lambda obs:GO if predict(memo(obs)[None,:],model,head,adapter)[0] else WAIT
    frozen=run('frozen',learned(None))
    naive=run('keyword',simple_rule)
    structured=run('structured',respective_rule)
    results={}
    for seed in SEEDS:
        control=run(f'control-{seed}',learned(train(x,y,model,head,np.arange(2*n),seed,STEPS)))
        candidate=run(f'candidate-{seed}',learned(train(x,y,model,head,np.r_[np.arange(n),np.arange(2*n,3*n)],seed,STEPS)))
        reasons=gate(candidate,frozen,{'control':control,'frozen':frozen,'structured':structured})
        results[str(seed)]={'control':control,'candidate':candidate,'reasons':reasons,'release':False}
    output={'manifest_sha256':MANIFEST,'base_revision':REV,'seed_runs_share_layouts':True,
            'expected':{'legacy':{'routes':24,'feasible':16},'novel':{'routes':24,'feasible':16}},
            'updates_per_branch':STEPS,'examples_per_update':16,'unique_examples_per_branch':2*n,
            'frozen':frozen,'keyword_rule':naive,'structured_rule':structured,'runs':results}
    if out:
        out.mkdir(exist_ok=False)
        (out/'report.json').write_text(json.dumps(output,indent=2)+'\n')
        (out/'trajectories.json').write_text(json.dumps(evidence,separators=(',',':'))+'\n')
    return output

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('base',type=Path);parser.add_argument('out',type=Path,nargs='?')
    args=parser.parse_args();print('P4_RESULT='+json.dumps(evaluate(args.base,args.out),sort_keys=True))
