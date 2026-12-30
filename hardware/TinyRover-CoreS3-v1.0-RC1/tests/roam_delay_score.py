"""Read only archived synthetic CSVs. No simulation or device access."""
from pathlib import Path
import csv
import sys

docs = Path(__file__).resolve().parents[1] / 'docs'


def load(name):
    with (docs/name).open() as f:
        yield from csv.DictReader(f)


def score(s, rows, first):
    start = int(s['first_ms'])
    end = int(s['forward_end_ms']) if first and int(s['forward_end_ms']) >= 0 else 12000
    result = dict(pair=s['pair'], dead_ms=s['dead_ms'], scope='first' if first else 'all',
                  start=start, end=end, stood_ms=s['forward_end_ms'] if s['why']=='2' else '',
                  back_decision_ms=s['reverse_decision_ms'] if int(s['reverse_decision_ms'])>=0 else '',
                  back_v1=s['decision_v_mm_s'] if int(s['reverse_decision_ms'])>=0 else '')
    if not rows:
        # 153/400 has no tick archive. Its one stop streak cannot be placed
        # from the aggregate alone, so no deduction of a startup delay.
        if not first:
            result.update(off_ms=int(s['window_ms'])-int(s['fwd_on_ms'])-int(s['back_on_ms']),
                          still_ms=s['still_ms'], net_x=s['net_x_mm'])
        else:
            result.update(completed=s['repushes'], empty=s['empty_repushes'])
        return result
    ticks = {int(r['ms']):r for r in rows if r['action']}
    assert len(ticks)==4000
    for key, name in [('stood_ms','stood'),('back_decision_ms','back')]:
        if result[key]:
            t=int(result[key])
            assert any(int(r['ms'])==t and (r['stood_taken']=='1' if name=='stood'
                       else r['phase']=='0' and r['next']=='2') for r in rows)
            result[name+'_v0'] = ticks[t]['v0']
            result[name+'_v1'] = ticks[t]['v1']
    # Refuse to attribute a new Forward phase's first command to a previous one.
    forward_seen = active = False
    pushes = []
    for t in range(start, min(end+3,12000), 3):
        r=ticks[t]
        fwd=r['action'] in ('1','5','6')
        if active and not fwd:
            pushes.append((begin,t))
            active=False
        if r['phase']!='1':
            forward_seen=False
        if fwd and ticks[t-3]['action'] not in ('1','5','6'):
            if forward_seen:
                active=True
                begin=t
            forward_seen=True
        if r['next']!='1':
            forward_seen=False
    # First command must be consumed only once, even when held.
    window=[ticks[t] for t in range(start,end,3)]
    first_force=next(int(r['ms']) for r in window if int(r['force'])==1)
    forces=[sum(ticks[t]['force']=='1' for t in range(a,b,3)) for a,b in pushes]
    delta=[float(ticks[b]['v0'])-float(ticks[a]['v0']) for a,b in pushes]
    result.update(off_ms=3*sum(r['action']=='0' for r in window),
                  still_ms=3*sum(float(r['v1'])==0 for r in window),
                  init_ms=first_force-start,
                  later_still_ms=3*sum(int(r['ms'])>=first_force and float(r['v1'])==0 for r in window),
                  net_x=window[-1]['x1'],completed=len(pushes),
                  empty=s['empty_repushes'] if first else '',
                  powered_ticks=sum((b-a)//3 for a,b in pushes), force_ticks=sum(forces),
                  zero_force=forces.count(0), positive=sum(v>0 for v in delta),
                  sum_dv=round(sum(delta),6), start_list=' '.join(str(a) for a,b in pushes),
                  force_list=' '.join(map(str,forces)), dv_list=' '.join(f'{v:.3f}' for v in delta))
    if first:
        assert len(pushes)==int(s['repushes'])
    else:
        assert result['still_ms']==int(s['still_ms'])
        assert abs(float(result['net_x'])-float(s['net_x_mm']))<.051
    return result


if __name__ == '__main__':
    available = {(p,d):[] for p in ('155','153') for d in ('400','110','0')}
    for row in load('Roam-Closing.csv'):
        if row['pair']=='155':
            available['155','400'].append(row)
    for row in load('Roam-Delay.csv'):
        available[row['pair'],row['dead_ms']].append(row)
    ref = {(r['pair'],r['dead_ms']):r for name in ('Roam-Duty.csv','Roam-Delay-Summary.csv')
           for r in load(name) if r['trial']=='0' and r['pair'] in ('155','153')}
    writer = csv.DictWriter(sys.stdout,fieldnames=('pair dead_ms scope start end stood_ms stood_v0 stood_v1 '
        'back_decision_ms back_v0 back_v1 off_ms still_ms init_ms later_still_ms net_x completed empty '
        'powered_ticks force_ticks zero_force positive sum_dv start_list force_list dv_list').split(),
        lineterminator='\n')
    writer.writeheader()
    for key, rows in available.items():
        for first in (True, False):
            writer.writerow(score(ref[key], rows, first))
