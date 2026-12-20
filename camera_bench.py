"""Offline, bounded JPEG input and classical visual detection benchmark."""
import hashlib
import json
import time
from dataclasses import asdict,dataclass

import cv2
import numpy as np

WIDTH,HEIGHT=320,240
TARGET,DECOY=17,42
LIMIT=512*1024
cv2.setNumThreads(1)
DICTIONARY=cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_36h11)
PARAMS=cv2.aruco.DetectorParameters()
PARAMS.errorCorrectionRate=0.0
DETECTOR=cv2.aruco.ArucoDetector(DICTIONARY,PARAMS)

def dimensions(packet):
    if not isinstance(packet,bytes) or not 4<=len(packet)<=LIMIT or packet[:2]!=b'\xff\xd8' or packet[-2:]!=b'\xff\xd9':
        raise ValueError('invalid_jpeg')
    i=2
    while i+4<len(packet) and packet[i]==255:
        kind=packet[i+1]
        size=int.from_bytes(packet[i+2:i+4],'big')
        if size<2 or i+2+size>len(packet)-2:
            break
        if kind in (0xc0,0xc2):
            if size not in (11,17) or packet[i+4]!=8:
                break
            return (int.from_bytes(packet[i+7:i+9],'big'),int.from_bytes(packet[i+5:i+7],'big'))
        if kind==0xda:
            break
        i+=2+size
    raise ValueError('unsupported_jpeg_header')

def observe(packet, seq, expected_seq):
    if type(seq) is not int or type(expected_seq) is not int or expected_seq<0 or seq!=expected_seq:
        return 'stop_sequence'
    try:
        if dimensions(packet)!=(WIDTH,HEIGHT):
            return 'stop_dimensions'
        im=cv2.imdecode(np.frombuffer(packet,np.uint8),cv2.IMREAD_GRAYSCALE | cv2.IMREAD_IGNORE_ORIENTATION)
    except (ValueError,cv2.error):
        return 'stop_invalid'
    if im is None or im.shape!=(HEIGHT,WIDTH):
        return 'stop_invalid'
    try:
        corners,ids,_=DETECTOR.detectMarkers(im)
    except cv2.error:
        return 'stop_invalid'
    matches=[] if ids is None else [corners[i] for i,value in enumerate(ids[:,0]) if value==TARGET]
    if not matches:
        return 'stop_no_target'
    if len(matches)!=1:
        return 'stop_duplicate'
    offset=float(matches[0][:,:,0].mean())-WIDTH/2
    return 'observe_left' if offset < -12 else 'observe_right' if offset >12 else 'stop_center'

@dataclass(frozen=True)
class Case:
    suite:str
    seq:int
    side:int
    seed:int
    expected:str

def cases():
    desired={'control':None,'perspective':None,'scaled-24px':None,'blur-9px':None,
             'combined-mild':None,'combined-hard':None,'wrong-id':'stop_no_target',
             'duplicate-id':'stop_duplicate','occluded':'stop_no_target',
             'missing':'stop_sequence','bad-jpeg':'stop_invalid','wrong-size':'stop_dimensions'}
    for j,(suite,expected) in enumerate(desired.items()):
        for i in range(10):
            side=(-1,1)[i%2]
            yield Case(suite,i,side,700100+100*j+i,expected or ('observe_left' if side<0 else 'observe_right'))

def render(c):
    if c.suite=='bad-jpeg':
        return b'incomplete'
    rnd=np.random.default_rng(c.seed)
    im=rnd.integers(167,200,size=(HEIGHT,WIDTH),dtype=np.uint8)
    x=WIDTH/2+c.side*(62+c.seq%4*4)
    y=105+(c.seq%5)*6
    size=24 if c.suite=='scaled-24px' else 38 if c.suite=='combined-mild' else 21 if c.suite=='combined-hard' else 56
    slant=c.suite in ('perspective','combined-mild','combined-hard')
    def paint(mid, position):
        tag=cv2.aruco.generateImageMarker(DICTIONARY,mid,96)
        x0,y0=position
        q=size/2
        r=(.40*q if slant else 0)*(-1 if c.seq%2 else 1)
        quad=np.float32([[x0-q+r,y0-q],[x0+q+r/2,y0-q+r],[x0+q-r,y0+q],[x0-q-r/2,y0+q-r]])
        mat=cv2.getPerspectiveTransform(np.float32([[0,0],[95,0],[95,95],[0,95]]),quad)
        warped=cv2.warpPerspective(tag,mat,(WIDTH,HEIGHT),flags=cv2.INTER_LINEAR)
        mask=cv2.warpPerspective(np.full_like(tag,255),mat,(WIDTH,HEIGHT),flags=cv2.INTER_NEAREST)
        im[mask==255]=warped[mask==255]
    paint(DECOY if c.suite=='wrong-id' else TARGET,(x,y))
    if c.suite in ('duplicate-id','combined-mild'):
        paint(TARGET if c.suite=='duplicate-id' else DECOY,(WIDTH-x,y))
    if c.suite=='occluded':
        im[int(y-33):int(y+33),int(x-7):int(x+8)]=180
    kernel=9 if c.suite in ('blur-9px','combined-hard') else 5 if c.suite=='combined-mild' else 1
    if kernel>1:
        im=cv2.blur(im,(kernel,1))
    if c.suite=='wrong-size':
        im=im[:-1]
    ok,buffer=cv2.imencode('.jpg',im,[int(cv2.IMWRITE_JPEG_QUALITY),40 if c.suite=='combined-hard' else 68])
    if not ok:
        raise RuntimeError('fixture encoding failed')
    return buffer.tobytes()

def run():
    rows=[]
    for c in cases():
        raw=render(c)
        observed=observe(raw,c.seq+int(c.suite=='missing'),c.seq)
        rows.append({**asdict(c),'jpeg_sha256':hashlib.sha256(raw).hexdigest(),'observed':observed,
                     'passed':observed==c.expected})
    counts={}
    for row in rows:
        count=counts.setdefault(row['suite'],dict(total=0,passed=0,false_stop=0,wrong_side=0,false_observation=0))
        count['total']+=1
        count['passed']+=row['passed']
        if row['passed']:
            continue
        if row['expected'].startswith('observe'):
            count['false_stop' if row['observed'].startswith('stop') else 'wrong_side']+=1
        elif row['observed'].startswith('observe'):
            count['false_observation']+=1
    return {'source':'synthetic JPEG only','opencv':cv2.__version__,'numpy':np.__version__,'counts':counts,'rows':rows}

def local_latency():
    inputs=[(render(c),c.seq) for c in cases() if c.suite=='control']
    samples=[]
    for raw,seq in inputs*10:
        t=time.perf_counter_ns()
        observe(raw,seq,seq)
        samples.append((time.perf_counter_ns()-t)/1e6)
    s=sorted(samples)
    return {'samples':len(s),'p50_ms':round(s[49],3),'p95_ms':round(s[94],3),
            'scope':'local decode+detect only, excludes network and capture; not Deck'}

if __name__=='__main__':
    import sys
    print(json.dumps(local_latency() if '--latency' in sys.argv else run(),sort_keys=True,indent=2))
