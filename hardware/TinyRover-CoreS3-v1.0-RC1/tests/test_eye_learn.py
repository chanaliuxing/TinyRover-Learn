"""The laser teaches the camera: made-up pictures, the exam, and that driving always comes first. No depth model needed."""
import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "host"))
import eye_learn as el    # noqa: E402
from depth_view import FAR, INVERSE    # noqa: E402
from roam_eyes import RoamEyes    # noqa: E402

try:
    import torch
except ImportError:
    torch = None


def world(rng, n=2400, recordings=8, useful=True):
    """Pictures whose plain estimate is short of open floor, with a hint of the truth in the strips."""
    truth = rng.uniform(.3, 1.95, n)
    ahead = np.repeat(np.where(truth > .7, truth * rng.uniform(.45, 1., n), truth)[:, None], 20, 1)
    x = rng.normal(0, .3, (n, 20, 20)) + (1 / truth[:, None, None] if useful else 0)
    return dict(x=x, ahead=ahead, rough=np.full(n, .02), mm=truth * 1000, at=np.arange(n), knock=np.zeros(n),
                g=np.sort(rng.integers(0, recordings, n)))


@unittest.skipIf(torch is None, "needs the Python with torch")
class Exam(unittest.TestCase):
    def test_learns_what_can_be_learned_and_refuses_the_rest(self):
        net, report = el.exam(world(np.random.default_rng(0)))
        self.assertTrue(report["passed"], report)
        self.assertLess(report["learned"]["stops"], .5 * report["plain"]["stops"])
        self.assertGreaterEqual(report["learned"]["noticed"], report["plain"]["noticed"] - .01)
        self.assertFalse(el.exam(world(np.random.default_rng(1), useful=False))[1]["passed"])
        names = [f"new{i}" for i in range(8)]
        d = world(np.random.default_rng(2))
        good = el.exam(d, net, names)[1]
        self.assertFalse(good["withdraw"], good)
        net.recordings = tuple(names)                       # it has seen them all: nothing fair to compare on
        report = el.exam(d, net, names)[1]
        self.assertFalse(report["passed"] or report["withdraw"], report)
        net.recordings = ()
        net.w["scale"] = np.float64(3)                      # calls everything far
        bad = el.exam(d, net, names)[1]
        self.assertTrue(bad["withdraw"], bad)

    def test_it_can_never_move_a_near_thing_away(self):
        d = world(np.random.default_rng(0))
        i = np.where(d["mm"] > 1500)[0][:40]
        d["ahead"][i, 3] = .4                       # a chair leg beside the laser, only the plain estimate shows it
        d["knock"][i] = np.arange(1, 41)
        net, report = el.exam(d)
        self.assertEqual((report["plain"]["seen"], report["learned"]["seen"]), (40, 40))
        out = net(d["x"], d["ahead"], d["rough"])
        near = d["ahead"] <= el.KEEP_M
        self.assertTrue((out[near] <= d["ahead"][near]).all())

    def test_the_car_gets_it_only_with_the_owners_yes(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / "data").mkdir()
            (t / "captures").mkdir()
            d = world(np.random.default_rng(0))
            for g in range(8):
                np.savez(t / "data" / f"{g}.npz", size=1, **{k: v[d["g"] == g] for k, v in d.items() if k != "g"})
            self.assertFalse(el.lesson("none", t, t / "captures"))
            self.assertTrue((t / "candidate.json").exists())
            self.assertFalse((t / "current.json").exists())
            (t / "auto").touch()
            (t / "data" / "0.npz").rename(t / "data" / "0.bad")     # one recording less changes nothing
            self.assertTrue(el.lesson("none", t, t / "captures"))
            net = el.load(t / "current.json")
            out = net(d["x"][:50], d["ahead"][:50], d["rough"][:50])
            self.assertTrue((out > 0).all() and (out <= FAR).all())
            self.assertEqual(len((t / "exams.jsonl").read_text().splitlines()), 2)


class Reading(unittest.TestCase):
    def test_bare_floor_and_bad_files(self):
        depth = np.repeat(INVERSE[:, None] * 3 + 1, 320, 1)
        x, rough = el.profile(depth)
        self.assertLess(np.abs(x).max(), 1e-3)
        with tempfile.TemporaryDirectory() as t:
            for text in ("", "{", "{}", '{"net": 3}', '{"net": {}}'):
                (Path(t) / "c.json").write_text(text)
                self.assertIsNone(el.load(Path(t) / "c.json"))

    def test_pairs_and_knocks(self):
        with tempfile.TemporaryDirectory() as t:
            t, rows = Path(t), []
            for i in range(60):
                ms = 1000 + i * 100
                legs = [[1, 1, 0, 1000, 5000 if ms >= 5000 else 0, 300, 9 if ms >= 5000 else 0]]
                rows.append(dict(type="frame", epoch="E", ms=ms, seq=i, mode="ROAM", active="F", front_status=2, vbus=int(i > 55), jpeg_mode="RGB",
                                 capture_us=(ms - 40) * 1000, front=[1500 - 10 * i, ms if i != 10 else 0], rear=[-1, ms],
                                 roam=dict(run=1, at=1000, tight=0, legs=legs)))
                (t / f"{i}.jpg").touch()
            (t / "events.jsonl").write_text("\n".join(map(json.dumps, rows)))
            got = el.pictures(t)
            self.assertTrue(all(mm == 1500 - 10 * int(f.stem) for f, mm, _, _ in got if f.stem != "10"))
            self.assertEqual([int(f.stem) for f, _, _, k in got if k], list(range(32, 39)))
            self.assertLess(len(got), 35)                           # near copies are left out
            self.assertFalse([f for f, *_ in got if int(f.stem) > 55])      # and pictures taken on USB


    def test_no_reading_is_open_floor_only_when_the_sensor_says_so_and_standing_teaches_once(self):
        for status, active, most, least in ((2, "F", 9, 2), (0, "F", 0, 0), (-1, "F", 0, 0), (2, "STOP", 1, 1)):
            with self.subTest(status=status, active=active), tempfile.TemporaryDirectory() as t:
                t, rows = Path(t), []
                for i in range(80):
                    ms = 1000 + i * 100
                    rows.append(dict(type="frame", ms=ms, seq=i, active=active, jpeg_mode="RGB", front_status=status,
                                     capture_us=(ms - 40) * 1000, front=[-1, ms]))
                    (t / f"{i}.jpg").touch()
                (t / "events.jsonl").write_text("\n".join(map(json.dumps, rows)))
                self.assertTrue(least <= len(el.pictures(t)) <= most, len(el.pictures(t)))


class AfterRuns(unittest.IsolatedAsyncioTestCase):
    async def test_driving_comes_first(self):
        import mac_preview
        calls = []

        async def learn(captures, busy):
            calls.append(captures)
            for _ in range(60):
                if busy():
                    return False
                await asyncio.sleep(.05)
            return True
        s = SimpleNamespace(roam=None, bench_hold=None, eyes=SimpleNamespace(learn=learn))
        job = asyncio.create_task(mac_preview.Watch.learn_after_runs(s, "c", pause=.2))
        self.addCleanup(job.cancel)
        await asyncio.sleep(1.2)
        self.assertEqual(calls, [])                 # nothing was driven
        s.roam = object()
        await asyncio.sleep(1.2)
        self.assertEqual(calls, [])                 # not during a run
        s.roam = None
        await asyncio.sleep(1.3)
        self.assertEqual(len(calls), 1)
        s.bench_hold = object()
        await asyncio.sleep(1.2)
        s.bench_hold = None                         # cut short: once more
        await asyncio.sleep(1.5)
        self.assertEqual(len(calls), 2)

    async def test_the_learner_is_stopped_at_once(self):
        with tempfile.TemporaryDirectory() as t:
            slow = Path(t) / "python"
            slow.write_text("#!/bin/sh\nexec sleep 30\n")
            slow.chmod(0o700)
            e = RoamEyes(slow, "none", Path(t) / "eye")
            start = time.monotonic()
            self.assertFalse(await e.learn("c", lambda: time.monotonic() - start > .6))
            self.assertLess(time.monotonic() - start, 2)
            slow.write_text('#!/bin/sh\ntouch "$4/current.json"\n')
            self.assertTrue(await e.learn("c", lambda: False))


    async def test_it_ends_with_the_console(self):
        code = ("import os,sys,threading,time;sys.path.insert(0,sys.argv[1]);import eye_learn as e;"
                "print(os.getpid(),flush=True);threading.Thread(target=e.leave_with,args=(os.getppid(),),daemon=True).start();time.sleep(30)")
        host = str(Path(__file__).resolve().parent.parent / "host")
        sh = await asyncio.create_subprocess_exec("/bin/sh", "-c", '"$0" -c "$1" "$2" & wait', sys.executable, code, host, stdout=-1)
        pid = int(await sh.stdout.readline())
        sh.terminate()
        await sh.wait()
        await asyncio.sleep(2)
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)


if __name__ == "__main__":
    unittest.main()
