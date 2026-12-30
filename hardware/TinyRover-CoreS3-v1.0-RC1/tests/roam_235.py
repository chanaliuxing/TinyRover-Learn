"""Reproduce only synthetic 235/appear/0. Write CSV to stdout after summary check."""
from pathlib import Path
import csv
import os
import subprocess
import sys
import tempfile

tests = Path(__file__).resolve().parent
fw = tests.parent / 'firmware/cores3/TinyRover'


def insert(src, anchor, extra):
    assert src.count(anchor) == 1, anchor
    return src.replace(anchor, anchor + '\n    ' + extra)


def prepare(d):
    for name in ('LocalPad.h', 'Gate.h'):
        (d / name).write_bytes((fw / name).read_bytes())
    roam = (fw / 'Roam.h').read_text()
    roam = insert(roam, 'const bool was_on = powered;', '''
    sample(now, phase, f, v, powered, poweredMs, rolling, tight, eyeAt, thenAt,
           eye[0],eye[1],eye[2],eyeThen[1],looks(now),settled(now));''')
    roam = insert(roam, 'else back(now, f);', '''
    fprintf(::out,",%d,%d,%.3f,%d",phase,powered,v*1000,leg().why);''')
    roam = insert(roam, 'const bool shut = looks(now) && eye[1] < (tight ? 300 : 350) && canBack;',
                  'test.start=tight ? 350 : canBack ? space(now).start : space(now).least; '
                  'test.shut=shut; test.can=canBack; test.want=wantBack;')
    roam = insert(roam, 'const bool opened = tight && rolling && path >= 250 && looks(now) && eye[1] >= 1200;',
                  '''test.back=still + 2*used + 4*close + 8*opened + 16*(seen && f>=goal)
                    + 32*(rolling && now-movedAt >= (tight ? 1500 : rush ? 2000 : 900))
                    + 64*(rush && gone+int(v*400)>=(seen ? 300 : 500)); test.gone=gone;''')
    roam = insert(roam, 'const int stop = need() - (tight || !bold(now) ? 0 : keepMm - closeMm);',
                  '''test.room=room; test.left=left; test.stop=stop; test.rush=rushing;
    test.launch=stop+(poweredMs ? pushRoom() : space(now).back);
    test.starting=starting(); test.cap=most*1000; test.floor=least*1000;
    test.speed=v*1000; test.jitter=jitters;''')
    roam = insert(roam, 'else back(now, f);', 'test.write();')
    (d / 'Roam.h').write_text(roam)
    world = (tests / 'roam.cpp').read_text().split('static World room(')[0]
    world = world.replace('../firmware/cores3/TinyRover/LocalPad.h', 'LocalPad.h')
    world = world.replace('void one() {', 'void one(void (*hook)(World&) = nullptr) {')
    world = insert(world, '    step();', 'if (hook) hook(*this);')
    world = insert(world, '    held += dt;', 'thrust=way && !stuckNow && (held > dead || v * way > 50) ? way : 0;')
    world = insert(world, '    const float d = v * dt;', 'candidate=v;')
    world = insert(world, '      if (fabsf(v) > 150) knocked = true;', 'impact=true;')
    (d / 'world.h').write_text(world)
    case = (tests / 'roam_duty.cc').read_text().split('int main()')[0]
    case = insert(case, '    const float before = w.car.v;', 'beginRow(w,base,i);')
    case = insert(case, '    peak = std::max(peak,w.car.v);', 'endRow(w,before);')
    (d / 'case.h').write_text(case.replace('#include "world.h"', ''))


if __name__ == '__main__':
    os.setpriority(os.PRIO_PROCESS, 0, 19)
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        prepare(d)
        subprocess.run(['clang++', '-std=c++17', '-O0', '-I', d, tests / 'roam_235.cc',
                        '-o', d / 'probe'], check=True)
        row = subprocess.check_output([d / 'probe', d / 'trace'])
        ref = (tests.parent / 'docs/Roam-Duty.csv').read_bytes().splitlines(True)
        if [row] != [line for line in ref if line.startswith(b'235,appear,0,')]:
            raise ValueError('235 summary changed')
        with (d / 'trace').open() as stream:
            reader = csv.DictReader(stream)
            ticks = []
            hits = []
            pending = False
            for record in reader:
                assert None not in record and None not in record.values()
                assert int(record['ms']) == len(ticks) * 3
                assert int(record['call']) == 1 + pending
                if record['action']:
                    pending = False
                    ticks.append(int(record['ms']))
                    if record['contact'] == '1':
                        hits.append(int(record['ms']))
                else:
                    assert not pending
                    pending = True
            assert not pending and ticks == list(range(0, 12000, 3)) and hits
        sys.stdout.buffer.write((d / 'trace').read_bytes())
