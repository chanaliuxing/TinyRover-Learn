"""Prepare frame pins and the public key identifier only. No device access."""
import hashlib, json, pathlib, re, sys
from pathlib import Path
d = Path('../data')
rows = json.loads((d/'manifest.json').read_text())['frames']
assert len(rows) == 38
with Path('duel/main/test_set.hpp').open('w') as out:
    print('constexpr uint8_t hashes[38][32] = {', file=out)
    for i, row in enumerate(rows):
        assert i == row['id'] and row['task'] == ('face' if i < 18 else 'object')
        frame = (d/f'{i:03}.rgb').read_bytes()
        assert len(frame) == 320*240*3 and hashlib.sha256(frame).hexdigest() == row['sha256']
        print('{' + ','.join(map(str,bytes.fromhex(row['sha256']))) + '},', file=out)
    print('};',file=out)
    pub = Path(sys.argv[1]).read_text()
    keyid = re.search(r'#define TR_KEY_ID "([a-f0-9]{24})"',pub)[1]
    print(f'constexpr char buildMark[] = "TR-MAC-RGB-OTA:38:{keyid}";',file=out)
