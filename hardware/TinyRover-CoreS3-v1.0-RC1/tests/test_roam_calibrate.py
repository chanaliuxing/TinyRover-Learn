"""Supervised measurement tooling, generated receipts only, no vehicle."""
import csv
import hashlib
import json
from pathlib import Path
import os
import subprocess
import tempfile
import unittest

from test_roam_capture import series
from roam_capture import encode
from roam_calibrate import range_report, FIELDS, ACTIONS, LEFT, inspect_one, profile, generate


def make(folder, action, i):
    folder.mkdir()
    meta = dict(field=False, device="Rover-C0DE", roam_v=2, run_id=1, budget_ms=10000,
                context={"action": action}, test_only=True)
    rows = series(origin=10000+i, action=ACTIONS.index(action)%3,
                  why=4, length=600, terminal="test_complete")
    for row in rows:
        row["imu"] = [[row["ms"],0,0,1,0,0,0]]
        if action.startswith("B"):
            row["active"] = row["active"].replace("F","B")
            for leg in row.get("roam",{}).get("legs",[]):
                leg[1] = 2
                if leg[7]:
                    leg[7] = 2
    raw = b"".join(map(encode,rows))
    receipt = dict(state="saved", issues=[], stop_seen=True, why="test_complete",
                   telemetry_sha256=hashlib.sha256(raw).hexdigest(),
                   meta_sha256=hashlib.sha256(encode(meta)).hexdigest(), at=10000+i,
                   powered_ms=900, min_front_mm=800, min_rear_mm=600)
    (folder/"DONE").touch()
    (folder/"run.json").write_bytes(encode(meta))
    (folder/"telemetry.jsonl").write_bytes(raw)
    (folder/"summary.json").write_bytes(encode(receipt))
    return dict(inspect_one(folder), review="verified", surface="flat", battery="B1",
                video_ref=folder.name, measured_start_ms=300, travel_mm=410, coast_mm=150,
                peak_mm_s=600, coast_ms=700, yaw_left_deg=LEFT.get(action,0)*12,
                recenter_ms=150, edge_mm=60, delay_ms=300)


class StaticRange(unittest.TestCase):
    def test_unique_stationary_readings(self):
        rows = [dict(type="frame", epoch="demo", session=1, active="STOP",mode="WEB_BENCH",
                     rear_status=11, ms=i*65, rear=[200,i*65]) for i in range(30)]
        self.assertTrue(range_report(rows,"rear",200,15)["within_tolerance"])
        self.assertFalse(range_report(rows[:1]*100,"rear",200,15)["within_tolerance"])
        rows[0]["rear"][0] = 106
        self.assertFalse(range_report(rows,"rear",200,15)["within_tolerance"])
        rows[0]["active"]="B"
        with self.assertRaises(ValueError):
            range_report(rows,"rear",200,15)


class Calibration(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.rows = [make(self.root/str(i),a,i) for i,a in enumerate(ACTIONS*5)]

    def test_directional_caps_and_no_extrapolation(self):
        self.rows[1]["peak_mm_s"] = 550
        self.rows[2]["coast_ms"] = 2000
        cfg = profile(self.rows)
        self.assertEqual(cfg["forwardLimit"],550)
        self.assertEqual(cfg["reverseLimit"],600)
        self.assertEqual(cfg["forwardHold"],900)
        self.assertEqual(cfg["coastMs"],2400)
        self.assertEqual(cfg["frontMm"],780)
        self.assertEqual(cfg["rearMm"],730)

    def test_missing_or_duplicate_measurements(self):
        for rows in (self.rows[:-1], self.rows+[self.rows[0]]):
            with self.assertRaises(ValueError):
                profile(rows)

    def test_bad_trials_are_not_silently_dropped(self):
        for key, value in (("yaw_left_deg",-1),("coast_mm",10000),("delay_ms",100),
                           ("review",""),("peak_mm_s","nan"),("device","SIM"),
                           ("edge_mm",-1),("power_ms",500),("front_min_mm",350)):
            rows = self.rows[:]
            rows[1] = dict(rows[1], **{key:value})
            with self.subTest(key=key), self.assertRaises(ValueError):
                profile(rows)

    def test_generated_header_and_device_binding(self):
        table = self.root/"input.csv"
        with table.open('w',newline="") as f:
            writer = csv.DictWriter(f,FIELDS)
            writer.writeheader()
            writer.writerows(self.rows)
        out = self.root/"out"
        generate(table,self.root,out)
        self.assertFalse((out/"RoamLocal.h").exists())
        out = self.root/"candidate"
        generate(table,self.root,out,True)
        fw = Path(__file__).resolve().parents[1]/"firmware/cores3/TinyRover"
        # Compile a temporary sketch tree, never touch any real local profile.
        for name in ("Gate.h","Roam.h","RoamMemory.h","RoamWire.h"):
            (out/name).write_bytes((fw/name).read_bytes())
        (out/"probe.cpp").write_text("""
#include "RoamWire.h"
#include <cassert>
int main(){
  Gate g; Data d; d.ok=true;d.az=1;d.imuAt=1000;g.beat(1000);
  d.frontStatus=0;d.rearStatus=11;d.front={3000,1000};d.rear={900,1000};
  assert(!strcmp(roamCommand(g,d,1000,g.arm,1,"AUTO",10000,1000,1,"other"),"profile_mismatch"));
  assert(!strcmp(roamCommand(g,d,1000,g.arm,1,"AUTO",10000,1000,1,"Rover-C0DE"),"accepted"));
  assert(g.roam.settings.forwardHold==900 && g.roam.settings.reverseLimit==600);
}
""")
        subprocess.run([os.environ.get("CXX","c++"),"-std=gnu++11","probe.cpp","-o","probe"],check=True,cwd=out)
        subprocess.run([str(out/"probe")],check=True,cwd=out)
        (self.root/"1"/"telemetry.jsonl").write_text("changed")
        with self.assertRaises(ValueError):
            generate(table,self.root,self.root/"new",True)
