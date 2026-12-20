"""Fetch only pinned upstream files; verify before replacing a local file."""
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen
import argparse
from pretrained import REPO,REV,HASHES,digest
p=argparse.ArgumentParser();p.add_argument('output',nargs='?',default='base');a=p.parse_args()
directory=Path(a.output);directory.mkdir(parents=True,exist_ok=True)
for name,expected in HASHES.items():
    out=directory/name
    if out.exists() and digest(out.read_bytes())==expected:continue
    with urlopen(f'https://huggingface.co/{REPO}/resolve/{REV}/{name}',timeout=60) as response:
        data=response.read(30_000_001)
    if digest(data)!=expected:raise SystemExit(f'Pinned digest mismatch for {name}')
    with NamedTemporaryFile(dir=directory,delete=False) as t:
        t.write(data);tmp=Path(t.name)
    tmp.replace(out)
    print(name,expected)
