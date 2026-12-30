"""Four synthetic sensitivity cases. Change only the simulated dead time."""
import csv
from itertools import groupby
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from roam_closing import instrument, replace, tests

CASES = [(pair, name, delay) for pair, name in [(155, 'closing'), (153, 'farFixed')]
         for delay in (110, 0)]


def prepare_four(d):
    instrument(d)
    driver = d / 'driver.cc'
    original = '''pairId=155; run(155,{"closing",700,1.7f,400,0,.20f,true},0,{});
  pairId=164; run(164,{"closing",700,.6f,200,0,.20f,true},0,{});'''
    runs = ['pairId=%d; run(%d,{"%s",700,1.7f,%d,0,.20f,true},0,{});' %
            (pair*1000+delay, pair, name, delay) for pair, name, delay in CASES]
    driver.write_text(replace(driver.read_text(), original, '\n  '.join(runs)))


def extract(destination):
    # Keep all dispatches. Score physics only once per tick.
    with (destination/'raw').open() as f, (destination/'samples.csv').open('w') as out:
        reader = csv.DictReader(f)
        names = ('pair dead_ms ms call phase next range_ms range_mm new_range ref_range ref_turn '
                 'ref_ms seen_ms stands_entry stands_checked vain_taken stood_taken v_est on '
                 'powered_ms left stop launch power_after why action force v0 v1 x1 repushes empty').split()
        data = csv.DictWriter(out, fieldnames=names, extrasaction='ignore', lineterminator='\n')
        data.writeheader()
        groups = groupby(reader, lambda r: int(r['pair']))
        for pair, name, delay in CASES:
            key, rows = next(groups)
            assert key == pair*1000 + delay
            ticks = 0
            pending = False
            previous = None
            for row in rows:
                assert None not in row and None not in row.values()
                assert int(row['ms']) == ticks*3 and int(row['call']) == 1+pending
                if previous is not None:
                    assert int(row['new_range']) == (row['range_ms'] != previous)
                previous = row['range_ms']
                row.update(pair=pair, dead_ms=delay)
                data.writerow(row)
                if row['action']:
                    ticks += 1
                    pending = False
                else:
                    assert not pending
                    pending = True
            assert ticks == 4000 and not pending
        assert next(groups, None) is None


if __name__ == '__main__':
    os.setpriority(os.PRIO_PROCESS, 0, 19)
    dest = Path(sys.argv[1])
    dest.mkdir(exist_ok=False)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        prepare_four(folder)
        subprocess.run(['clang++', '-std=c++17', '-O0', folder/'driver.cc', '-o', folder/'probe'], check=True)
        result = subprocess.check_output([folder/'probe', dest/'raw'])
        baseline = (tests.parent/'docs/Roam-Duty.csv').read_bytes().splitlines(True)
        (dest/'summary.csv').write_bytes(baseline[0]+result)
        rows = result.splitlines()
        assert len(rows) == 4
        for row, (pair, name, delay) in zip(rows, CASES):
            ref, = [line for line in baseline if line.startswith(f'{pair},{name},0,'.encode())]
            expected = ref.split(b',')[:9]
            expected[5] = str(delay).encode()
            assert row.split(b',')[:9] == expected and len(row.split(b',')) == 55
        extract(dest)
