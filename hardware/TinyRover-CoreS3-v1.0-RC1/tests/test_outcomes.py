"""What happened to a drive, by the owner's questions: pushed? moved? anything in view? Nothing is guessed."""
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

import outcomes
from roam_labels import WHY


class Outcomes(unittest.TestCase):
    def leg(self, moves=True, shakes=.2, front=1500, status=0, active="F", why="moved", hit=None, lies=False, ahead=2., came=0, holds=None, ended=""):
        """One forward leg from 1000 to 3000 ms in a recording of 6 s. The car's clock wraps in the middle."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder, rng = Path(temp.name) / "c", np.random.default_rng(0)
        folder.mkdir()
        view, at = rng.integers(0, 255, (24, 200), np.uint8), lambda ms: (0xffffffff - 2000 + ms) & 0xffffffff
        rows = []
        for i, ms in enumerate(range(0, 6000, 100)):
            on = 1000 <= ms < 3000
            shift = min(max(ms - 1000, 0), holds or 2000) // 40 if moves else 0       # and stays where it came to
            Image.fromarray(np.kron(view[:, shift:shift + 32], np.ones((10, 10), np.uint8))).save(folder / f"{i}.jpg")
            imu = [[at(ms + k * 15), float(rng.normal(0, shakes / 2 if on else .001)), .2 if lies and ms > 3000 else .98,
                    .97 if lies and ms > 3000 else -.1, 0, 0, 0] for k in range(6)]
            legs = [[1, 1, 0, at(1000), at(3000) if ms >= 3000 else 0, 0, WHY.index(why) if ms >= 3000 else 0]] if ms >= 1000 else []
            row = dict(type="frame", epoch="E", ms=at(ms), seq=i, capture_us=at(ms) * 1000, imu=imu, active=active if on else "STOP",
                       front=[front - came * min(max(ms - 1000, 0), 2000) // 2000, at(ms)], front_status=status, hit=0,
                       roam=dict(run=1, at=at(0), legs=legs, why=ended if ms >= 3000 else ""))
            if hit is not None and hit <= ms < hit + 1000:
                row.update(hit=1, hit_ms=at(hit))
            rows.append(row)
        (folder / "events.jsonl").write_text("\n".join(map(json.dumps, rows)))
        seen = Path(temp.name) / "seen"
        seen.mkdir()
        if ahead:
            np.savez(seen / "c.npz", at=[at(2600)], ahead=np.full((1, 20), float(ahead)))
        (row,) = outcomes.sort(folder, seen)
        return row["outcome"], row["cause"]

    def test_the_owners_questions(self):
        self.assertEqual(self.leg()[0], "drove")
        self.assertEqual(self.leg(moves=False, came=400)[0], "drove")                   # a bare wall looks the same, the laser knows
        self.assertEqual(self.leg(moves=False)[0], "edge?")                             # pushes, shakes, stands, nothing in view
        self.assertEqual(self.leg(moves=False, front=-1, status=2)[0], "edge?")
        self.assertEqual(self.leg(moves=False, ahead=.3)[0], "blocked")
        self.assertEqual(self.leg(moves=False, front=100, ahead=None)[0], "blocked")
        self.assertEqual(self.leg(moves=False, shakes=0)[0], "no power")
        self.assertEqual(self.leg(lies=True, hit=2900)[0], "tipped")

    def test_how_it_ended_counts(self):
        self.assertEqual(self.leg(holds=400)[0], "edge?")                               # drove, then was held
        self.assertEqual(self.leg(holds=400, ahead=.3)[0], "blocked")
        self.assertEqual(self.leg(why="stood")[0], "unknown")                           # signs that disagree teach nothing
        self.assertEqual(self.leg(lies=True)[0], "unknown")                             # lifted by a hand
        self.assertEqual(self.leg(lies=True, why="halted", ended="tilt")[0], "tipped")
        self.assertEqual(self.leg(lies=True, why="halted", ended="stop")[0], "unknown")

    def test_what_nobody_can_say(self):
        self.assertEqual(self.leg(moves=False, ahead=None)[0], "unknown")               # was anything in view?
        self.assertEqual(self.leg(moves=False, front=-1, status=0)[0], "unknown")       # the laser had a fault
        self.assertEqual(self.leg(moves=False, ahead=.6)[0], "unknown")                 # near, but not touching
        self.assertEqual(self.leg(moves=False, active="STOP"), ("unknown", "not pushed"))
        self.assertEqual(self.leg(active="STOP", hit=2500)[0], "unknown")               # a hand

    def test_a_knock_and_who_had_seen_it(self):
        self.assertEqual(self.leg(hit=2900, ahead=.4), ("knock", "camera only: thin or low?"))
        self.assertEqual(self.leg(hit=2900), ("knock", "nobody saw it"))
        self.assertEqual(self.leg(hit=2900, front=500, ahead=.5), ("knock", "both"))
        self.assertEqual(self.leg(why="bumped", ahead=None), ("knock", "unknown"))
        self.assertEqual(self.leg(hit=200)[0], "drove")                                 # before this leg


if __name__ == "__main__":
    unittest.main()
