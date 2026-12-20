"""Replay independently captured AprilRobotics test JPEGs with frozen OpenCV settings."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import re

import cv2
import numpy as np
from camera_bench import DETECTOR, observe, WIDTH, HEIGHT

REV='8948f956fe271014948eeb87f7f9bbc25646fd0a'
ROOT_URL='https://github.com/AprilRobotics/apriltag'
NAMES=('33369213973_9d9bb4cc96_c','34085369442_304b6bafd9_c','34139872896_defdb2f8d9_c')
POSIT_TOLERANCE=6.0  # input-pixel tolerance, fixed before detection
MAX_MEDIA=512*1024
FILE_DIGESTS={'test/data/33369213973_9d9bb4cc96_c.jpg': '6f2888334e65440576a6424928a230b82461b1a0a42d87d3b8835d6385901481', 'test/data/33369213973_9d9bb4cc96_c.txt': '0237b369c1873bd1e603d185573266030e59945cbe7f55ddf958337eaaefd002', 'test/data/34085369442_304b6bafd9_c.jpg': '386c70bbd4d98dc0954d053240e73824fa8e07bdf8dc7f99ea50cac872b9b065', 'test/data/34085369442_304b6bafd9_c.txt': '521300049f229c66f98ac35b9354b1a638ed8dd5724d20a96f17e21625905eb6', 'test/data/34139872896_defdb2f8d9_c.jpg': '435a619d642e2d50fb32224dc8e12992b08c2a596b02deee3fba497d3bff672a', 'test/data/34139872896_defdb2f8d9_c.txt': '2361b3340286253eb67e8cfa467a6e9bb02e49b11d1ee8ee117aae9614bbf9bb'}


def reference(path):
    rows=[]
    for line in path.read_text().splitlines():
        pairs=re.findall(r'\(([-+0-9.]+) ([-+0-9.]+)\)',line)
        if len(pairs)!=4:
            raise ValueError('invalid upstream corner annotation')
        quad=np.array(pairs,dtype=float)
        rows.append((int(line.split(',')[0]),quad.mean(axis=0)))
    return rows


def detect(frame):
    corners,ids,_=DETECTOR.detectMarkers(frame)
    return [] if ids is None else [(int(tag),p.mean(axis=1)[0]) for p,tag in zip(corners,ids[:,0],strict=True)]


def match(ref, seen):
    near=[[j for j, (num,obs) in enumerate(seen)
           if rid==num and math.dist(center,obs)<=POSIT_TOLERANCE] for rid,center in ref]
    links={}
    def augment(i,visited):
        for j in near[i]:
            if j in visited:
                continue
            visited.add(j)
            if j not in links or augment(links[j],visited):
                links[j]=i
                return True
        return False
    for i in range(len(near)):
        augment(i,set())
    return len(links)


def sha(packet):
    return hashlib.sha256(packet).hexdigest()


def bench(root):
    root=Path(root)
    for path,want in FILE_DIGESTS.items():
        raw=(root/path).read_bytes()
        if len(raw)>MAX_MEDIA or sha(raw)!=want:
            raise ValueError(f'unverified upstream input: {path}')
    rows=[]
    for name in NAMES:
        jpg=Path('test/data',name+'.jpg')
        txt=jpg.with_suffix('.txt')
        raw=(root/jpg).read_bytes()
        image=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_GRAYSCALE | cv2.IMREAD_IGNORE_ORIENTATION)
        if image is None or image.shape[0]*image.shape[1]>2_000_000:
            raise ValueError('bad upstream image')
        truth=reference(root/txt)
        h,w=image.shape
        for size,mode in [((w,h),'original'),((640,480),'resized_q68'),
                          ((WIDTH,HEIGHT),'resized_only'),((WIDTH,HEIGHT),'resized_q68')]:
            jpeg=None
            if mode=='original':
                frame=image
            else:
                frame=cv2.resize(image,size,interpolation=cv2.INTER_AREA)
                if mode=='resized_q68':
                    success,jpeg=cv2.imencode('.jpg',frame,[int(cv2.IMWRITE_JPEG_QUALITY),68])
                    if not success:
                        raise RuntimeError('offline transcode failed')
                    frame=cv2.imdecode(jpeg,cv2.IMREAD_GRAYSCALE)
            projected=[(ident,(coord+0.5)*(np.array(size)/[w,h])-0.5) for ident,coord in truth]
            found=detect(frame)
            hits=match(projected,found)
            truth_ids=sorted({tag for tag,_ in truth})
            rows.append({'file':str(jpg),'original_sha256':sha(raw),'reference_sha256':sha((root/txt).read_bytes()),
                         'pixels':list(size),'mode':mode,'expected_markers':len(truth),'matched':hits,
                         'unmatched':len(found)-hits,'reference_ids':truth_ids,
                         'id17_guard':observe(jpeg.tobytes(),0,0) if size==(WIDTH,HEIGHT) and jpeg is not None else 'not_tested'})
    return {'source':ROOT_URL,'revision':REV,'scope':'three upstream photographs; NOT CoreS3 nor live navigation',
            'tolerance_px':POSIT_TOLERANCE,'rows':rows}

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('upstream',type=Path)
    args=p.parse_args()
    print(json.dumps(bench(args.upstream),indent=2,sort_keys=True))
