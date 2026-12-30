"""Only 155/164 trial 0. Build in a temp folder, verify, then write synthetic CSVs."""
import csv
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from itertools import groupby

from roam_235 import prepare, insert, tests


def replace(src, anchor, new):
    assert src.count(anchor) == 1, anchor
    return src.replace(anchor, new)


def instrument(d):
    # Reuse the isolated World extraction, never the 235 main or matrix main.
    prepare(d)
    driver = (tests / 'roam_235.cc').read_text()
    driver = replace(driver, 'run(235,{"appear",1500,.6f,200,250,.20f,true},0,{});', '''
  pairId=155; run(155,{"closing",700,1.7f,400,0,.20f,true},0,{});
  pairId=164; run(164,{"closing",700,.6f,200,0,.20f,true},0,{});''')
    driver = insert(driver, 'static int calls, thrust;', '''
static int pairId, forceWay, emptyCount, repeatCount;
struct Entry {
  int at,mm,changed,byRange,byTurn,ref,refAt,seenAt,phaseAt,validAt;
  int wouldStand,checked,vain,stood;
  void write(int refAfter,int seenAfter) const {
    fprintf(out,",%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d",
            pairId,at,mm,changed,byRange,byTurn,ref,refAt,seenAt,phaseAt,validAt,
            wouldStand,checked,vain,stood,refAfter,seenAfter);
  }
} obs;''')
    driver = replace(driver, 'next,power_after,est_after,why,',
                     'pair,range_ms,range_mm,new_range,ref_range,ref_turn,ref,ref_ms,seen_ms,'
                     'phase_ms,valid_ms,stands_entry,stands_checked,vain_taken,stood_taken,'
                     'ref_after,seen_after,next,power_after,est_after,why,')
    # Blank the final seven scoring columns on a renewal-only dispatch.
    driver = replace(driver, 'i<19', 'i<7')
    driver = replace(driver, 'front,front_ms,front_status,rear,rear_ms,rear_status,', '')
    driver = replace(driver, 'action,thrust,v0,v_candidate,v1,cross,contact,gap0,gap1,ray0,ray1,x1,h1',
                     'action,force,v0,v1,x1,repushes,empty')
    driver = driver[:driver.index('static float ray(')] + r'''
static void beginRow(const World& w,uint32_t base,int i) {
  epoch=base; calls=forceWay=0;
  assert(w.t==base+i);
}
static void endRow(const World& w,float before) {
  assert(calls==1 || calls==2);
  assert(forceWay==thrust);
  fprintf(out,",%d,%d,%.6f,%.6f,%.6f,%d,%d\n",w.g.moving,forceWay,before,
          w.car.v,w.car.x,repeatCount,emptyCount);
}
''' + driver[driver.index('#include "case.h"'):]
    (d / 'driver.cc').write_text(driver)
    case = (d / 'case.h').read_text()
    case = replace(case, 'endRow(w,before);',
                   'repeatCount=repush; emptyCount=empty; endRow(w,before);')
    (d / 'case.h').write_text(case)
    world = (d / 'world.h').read_text()
    # Observe actual acceleration branch as well as the existing condition probe.
    world = replace(world, 'v += way * gain * dt;', '{ forceWay=way; v += way * gain * dt; }')
    (d / 'world.h').write_text(world)
    r = (d / 'Roam.h').read_text()
    r = insert(r, '    goodAt = now;', '''
    obs={}; obs.at=rel(front.at); obs.mm=front.mm; obs.changed=front.at!=frontAt;''')
    r = insert(r, '      refAt = seenAt = now;', 'obs.byRange=1;')
    r = insert(r, '      refAt = now;', 'obs.byTurn=1;')
    r = insert(r, '    const bool was_on = powered;', '''
    obs.ref=ref; obs.refAt=rel(refAt); obs.seenAt=rel(seenAt);
    obs.phaseAt=rel(phaseAt); obs.validAt=rel(validAt);
    obs.wouldStand=phase==Forward ? stands(now) : -1;''')
    r = replace(r, '    if (vain(now) || stands(now)) {', '''
    obs.vain=vain(now); obs.checked=!obs.vain;
    if (vain(now) || stands(now)) {
      obs.stood=1;''')
    r = insert(r, '    test.write();', 'obs.write(rel(refAt),rel(seenAt));')
    (d / 'Roam.h').write_text(r)


def episodes(pair, ticks):
    # Physics scoring only. One interval per uninterrupted longitudinal command.
    def direction(row):
        return (0, 1, -1, 0, 0, 1, 1, -1, -1)[int(row['action'])]
    start_x = 0.
    for way, group in groupby(ticks, direction):
        rows = list(group)
        first, last = rows[0], rows[-1]
        start, end = int(first['ms']), int(last['ms'])+3
        active = [int(r['ms']) for r in rows if int(r['force'])]
        x = float(last['x1'])
        stop = sum(3 for r in rows if float(r['v1']) == 0.)
        following = ticks[end//3] if end//3 < len(ticks) else last
        completed = int(following['repushes']) - int(last['repushes'])
        empty = int(following['empty']) - int(last['empty'])
        yield [pair, start, end, way, end-start, (end-start if not way else 0),
               stop, len(active)*3, (active[0]-start if active else ''),
               first['v0'], last['v1'], round(x-start_x, 6), last['x1'],
               completed, empty, int(way == 1 and not active)]
        start_x = x


def check(d, summary):
    ref = (tests.parent / 'docs/Roam-Duty.csv').read_bytes().splitlines(True)
    expected = [line for line in ref if line.startswith((b'155,closing,0,', b'164,closing,0,'))]
    assert len(expected) == 2 and summary == b''.join(expected)
    with (d / 'trace').open() as f, (d / 'episodes').open('w') as dest, (d / 'samples').open('w') as output:
        writer = csv.writer(dest, lineterminator='\n')
        writer.writerow('pair start_ms end_ms way duration_ms off_ms still_ms force_ms '
                        'force_delay_ms v0 v1 dx x completed_repush empty_repush fwd_no_force'.split())
        reader = csv.DictReader(f)
        margins = ['left_minus_stop', 'range_minus_stop', 'left_minus_launch']
        samples = csv.DictWriter(output, fieldnames=reader.fieldnames+margins, lineterminator='\n')
        samples.writeheader()
        groups = groupby(reader, lambda r: int(r['pair']))
        for pair in (155, 164):
            key, group = next(groups)
            assert key == pair
            ticks = []
            previous = None
            pending = False
            for row in group:
                assert None not in row and None not in row.values()
                assert int(row['ms']) == len(ticks)*3 and int(row['call']) == 1+pending
                if previous is not None:
                    assert int(row['new_range']) == (row['range_ms'] != previous)
                previous = row['range_ms']
                if int(row['stop']) >= 0:
                    row[margins[0]] = int(row['left']) - int(row['stop'])
                    row[margins[1]] = int(row['range_mm']) - int(row['stop'])
                    row[margins[2]] = int(row['left']) - int(row['launch'])
                samples.writerow(row)
                if row['action']:
                    ticks.append(row)
                    pending = False
                else:
                    assert not pending
                    pending = True
            assert not pending and len(ticks) == 4000
            writer.writerows(episodes(pair, ticks))
        assert next(groups, None) is None


if __name__ == '__main__':
    os.setpriority(os.PRIO_PROCESS, 0, 19)
    destination = Path(sys.argv[1])
    destination.mkdir(exist_ok=False)
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        instrument(directory)
        subprocess.run(['clang++', '-std=c++17', '-O0', directory / 'driver.cc',
                        '-o', directory / 'probe'], check=True)
        result = subprocess.check_output([directory / 'probe', directory / 'trace'])
        check(directory, result)
        for name in ('samples', 'episodes'):
            (destination / (name+'.csv')).write_bytes((directory / name).read_bytes())
