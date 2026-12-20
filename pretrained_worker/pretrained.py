"""Pinned, offline BERT-Tiny encoder and rank-four pooler adapter."""
import hashlib, json, struct
from pathlib import Path
import numpy as np
from scipy.special import erf, expit

REPO='google/bert_uncased_L-2_H-128_A-2'
REV='30b0a37ccaaa32f332884b96992754e246e48c5f'
HASHES={'config.json':'508e1f01aae55d73355cbdd82609be2f43ba5a0d3428837adbe56cf8391f8b39',
'model.safetensors':'7fb69ad9f6866d8983183c930e33828f326470bf6ad8bbb2ad4ed957a92e9414',
'vocab.txt':'07eced375cec144d27c900241f3e339478dec958f92fddbc551f295c992038a3'}
def digest(b): return hashlib.sha256(b).hexdigest()

class Encoder:
    def __init__(self, directory):
        contents={k:(Path(directory)/k).read_bytes() for k in HASHES}
        if any(digest(contents[k])!=v for k,v in HASHES.items()): raise ValueError('pinned file digest mismatch')
        self.vocab={word:i for i,word in enumerate(contents['vocab.txt'].decode().splitlines())}
        b=contents['model.safetensors']
        n=struct.unpack('<Q',b[:8])[0]
        self.w={}
        for k,v in json.loads(b[8:8+n]).items():
            if not k.startswith('bert.'): continue
            if v['dtype']!='F32':raise ValueError('unsupported dtype')
            lo,hi=v['data_offsets']
            self.w[k[5:]]=np.frombuffer(memoryview(b)[8+n+lo:8+n+hi],dtype='<f4').reshape(v['shape'])
        self.w0=self.w['pooler.dense.weight'].astype('float64');self.w0.flags.writeable=False
        self.b0=self.w['pooler.dense.bias'].astype('float64');self.b0.flags.writeable=False

    def tokens(self,text):
        words=text.split()
        if not 1<=len(words)<=62 or any(not x.isascii() or not x.isalpha() or x.lower()!=x for x in words):
            raise ValueError('fixture inputs must be lowercase ASCII whole words')
        try: return [self.vocab['[CLS]'],*(self.vocab[x] for x in words),self.vocab['[SEP]']]
        except KeyError as e: raise ValueError(f'unknown fixture token {e.args[0]}') from e

    def cls(self,text):
        ids=self.tokens(text);w=self.w;s=len(ids)
        def dense(x,path):return x@w[path+'.weight'].T+w[path+'.bias']
        def norm(x,path):
            v=x-x.mean(axis=-1,keepdims=True)
            return v/np.sqrt(np.mean(v*v,axis=-1,keepdims=True)+1e-12)*w[path+'.weight']+w[path+'.bias']
        em='embeddings.'
        h=norm(w[em+'word_embeddings.weight'][ids]+w[em+'position_embeddings.weight'][:s]
               +w[em+'token_type_embeddings.weight'][0],em+'LayerNorm')
        for i in range(2):
            p=f'encoder.layer.{i}.'
            q,k,v=(dense(h,p+'attention.self.'+j).reshape(s,2,64).transpose(1,0,2) for j in ('query','key','value'))
            z=q@k.transpose(0,2,1)/8
            a=np.exp(z-z.max(axis=-1,keepdims=True)); a/=a.sum(axis=-1,keepdims=True)
            h=norm(h+dense((a@v).transpose(1,0,2).reshape(s,128),p+'attention.output.dense'),p+'attention.output.LayerNorm')
            f=dense(h,p+'intermediate.dense')
            h=norm(h+dense(f*.5*(1+erf(f/np.sqrt(2))),p+'output.dense'),p+'output.LayerNorm')
        return h[0].astype('float64')

def fit_head(x,y,encoder):
    z=np.tanh(x@encoder.w0.T+encoder.b0)
    z=np.c_[z,np.ones(len(z))]
    return np.linalg.solve(z.T@z+np.eye(129)*2,z.T@(y*2-1))

def objective(x,y,initial,head,a,b):
    ax=x@a.T
    z=np.tanh(initial+ax@b.T)
    logits=z@head[:-1]+head[-1]
    d=((expit(logits)-y)/len(y))[:,None]*head[:-1]*(1-z*z)
    return float(np.mean(np.logaddexp(0,logits)-y*logits)),(d@b).T@x,d.T@ax

def train(x,y,encoder,head,indices,seed,steps=100):
    r=np.random.default_rng(seed);a=r.normal(0,.02,(4,128));b=np.zeros((128,4))
    initial=x@encoder.w0.T+encoder.b0
    positions=r.integers(0,len(indices),(steps,16))
    m=[np.zeros_like(a),np.zeros_like(b)];v=[x.copy() for x in m]
    for t,pos in enumerate(positions,1):
        i=indices[pos]
        _,da,db=objective(x[i],y[i],initial[i],head,a,b)
        for target,g,mt,vt in zip((a,b),(da,db),m,v):
            mt*=.9;mt+=.1*g;vt*=.999;vt+=.001*g*g
            target-=.003*(mt/(1-.9**t))/(np.sqrt(vt/(1-.999**t))+1e-8)
    return a,b

def predict(x,encoder,head,adapter=None):
    initial=x@encoder.w0.T+encoder.b0
    if adapter is not None:
        a,b=adapter
        initial+=(x@a.T)@b.T
    return ((np.tanh(initial)@head[:-1]+head[-1])>=0).astype(int)
