"""Read hash-bound RGB fixtures and build an offline replay job. No motor APIs."""
import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import re
from replay_queue import Clock, Frame, Queue

MAX_IMAGE_BYTES = 3 * 512 * 512 + 80


def extract(data):
    header=re.match(rb'P6\n([0-9]{1,3}) ([0-9]{1,3})\n255\n',data)
    if not header:
        raise ValueError('unsupported RGB PPM header')
    w,h=map(int,header.groups())
    pixels=memoryview(data)[header.end():]
    if not (8 <= w <= 512 and 8 <= h <= 512 and w % 2 == 0 and len(pixels)==3*w*h):
        raise ValueError('invalid PPM dimensions or length')
    color=0
    energy=[0,0]
    for j in range(w*h):
        r,_,b=pixels[j*3:j*3+3]
        tint=r-b
        color+=tint
        energy[(j%w)>=w//2]+=abs(tint)
    total=sum(energy)
    if total==0:
        raise ValueError('unusable frame: no marker')
    return (color/total,2*(energy[1]-energy[0])/total)


def image(manifest_row, root):
    src=(root/manifest_row['file']).resolve(strict=True)
    if not src.is_relative_to(root) or not src.is_file():
        raise ValueError('image is outside the replay root')
    with src.open('rb') as handle:
        raw=handle.read(MAX_IMAGE_BYTES+1)
    if len(raw)>MAX_IMAGE_BYTES or hashlib.sha256(raw).hexdigest()!=manifest_row['sha256']:
        raise ValueError('image digest or size mismatch')
    return extract(raw)


def compile_job(manifest, root):
    """Save pixel features plus provenance; evaluate only separately laid-out episodes."""
    root=Path(root).resolve()
    frames=[]
    readers={}
    seen_by_split={}
    for split in ('train','control','held'):
        rows=manifest[split]
        readers[split]=[]
        seen=set()
        for row in rows:
            key=row['sequence']
            if isinstance(key,bool) or not isinstance(key,int) or key<0 or key in seen:
                raise ValueError('missing or duplicate frame sequence')
            seen.add(key)
            if row['sha256'] in seen_by_split and seen_by_split[row['sha256']]!=split:
                raise ValueError('exact image bytes overlap across partitions')
            seen_by_split[row['sha256']]=split
            label=row['label']
            if isinstance(label,bool) or label not in (-1,1):
                raise ValueError('invalid label')
            if split=='train':
                time=row['times']
                frames.append(asdict(Frame(time['epoch'],key,time['capture_ns'],time['ingress_ns'],time['decision_ns'])))
            readers[split].append({'episode_id':row['episode'], 'label_source':row['label_source'],
                'anchor':[split,key,row['sha256']],
                'sample':{'session':row['session'],'layout':row['layout'],'group':row['group'],
                          'x':image(row,root),'label':label}})
    return {'epoch':manifest['epoch'],'clock':manifest.get('clock'),'frames':frames,
            'ttl_ns':manifest['ttl_ns'],'rule_baseline':'marker_side',**readers}


def ppm(sign, palette, radius, light, center=False):
    """Synthetic pixels: same-position color cue and explicit marker side."""
    w,h=16,16
    data=bytearray([light,light,light]*(w*h))
    cx=8 if center else 4 if sign<0 else 12
    color=(228,light,28) if palette>0 else (28,light,228)
    for y in range(8-radius,8+radius):
        for x in range(cx-radius,cx+radius):
            pos=(y*w+x)*3
            data[pos:pos+3]=bytes(color)
    return f'P6\n{w} {h}\n255\n'.encode()+data


def make_demo(root):
    root.mkdir(parents=True,exist_ok=True)
    m={'epoch':'fixture-a','clock':asdict(Clock('fixture-a',0,1)),'ttl_ns':100}
    for split,light0 in [('train',78),('control',98),('held',146)]:
        m[split]=[]
        for group in ('old-task','new-task'):
            for radius in (1,2,3):
                for label in (-1,1):
                    seq=len(m[split])
                    palette=label if group=='old-task' or split=='control' else -label
                    raw=ppm(label,palette,radius,light0+seq,center=split=='control')
                    path=f'{split}-{seq}.ppm'
                    (root/path).write_bytes(raw)
                    m[split].append({'file':path,'sha256':hashlib.sha256(raw).hexdigest(),'sequence':seq,
                       'label':label,'label_source':'fixture','group':group,
                       'episode':f'{split}-{group}-{radius}-{label}', 'session':split+'-session','layout':split+'-layout',
                       'times':{'epoch':'fixture-a','capture_ns':1000+seq*10,
                                'ingress_ns':1020+seq*10,'decision_ns':1025+seq*10}})
    (root/'manifest.json').write_text(json.dumps(m,sort_keys=True,indent=2)+'\n')
    return m


def main():
    p=argparse.ArgumentParser(description='Synthetic RGB replay; separate from real drive control')
    p.add_argument('directory',type=Path)
    p.add_argument('--demo',action='store_true')
    p.add_argument('--state',type=Path)
    args=p.parse_args()
    m=make_demo(args.directory) if args.demo else json.loads((args.directory/'manifest.json').read_text())
    job=compile_job(m,args.directory)
    if args.state is None:
        print(json.dumps(job,sort_keys=True))
    else:
        q=Queue(args.state)
        try:
            was_new=q.enqueue('vision-demo-v1',job)
            print(json.dumps({'queued':was_new,'receipt':q.work(),'active':q.active()},sort_keys=True))
        finally:q.close()

if __name__=='__main__':main()
