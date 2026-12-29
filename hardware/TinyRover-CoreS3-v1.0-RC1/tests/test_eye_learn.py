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


BASIS = dict(mean=np.zeros(384, np.float32), ways=np.eye(384, el.KEPT, dtype=np.float32))


def world(rng, n=1200, recordings=8, useful=True):
    """Pictures whose plain estimate is short of open floor, with the truth hidden in the inner picture."""
    truth = rng.uniform(.3, 1.95, n)
    short = np.repeat(rng.uniform(.45, 1., (n, 2)), 10, 1)             # left and right wrong by themselves: the laser alone cannot mend it
    ahead = truth[:, None] * np.where(truth > .7, 1, 0)[:, None] * short + np.where(truth > .7, 0, truth)[:, None]
    z = rng.normal(0, .3, (n, 13, 24, el.KEPT)).astype(np.float16)
    if useful:
        z[..., :8] += np.log(truth)[:, None, None, None].astype(np.float16)
    mm = np.where(np.arange(n) % 3 == 0, -1, truth * 1000)          # every third time the laser is silent
    mm = np.where((mm < 0) & (truth < 1.1), truth * 1000, mm)
    return dict(z=z, x=rng.normal(0, .3, (n, 20, 20)), ahead=ahead, rough=np.full(n, .02), mm=mm, at=np.arange(n),
                knock=np.zeros(n), g=np.sort(rng.integers(0, recordings, n)))


def said(net, d, use=slice(None)):
    return net.said(*(d[k][use] for k in ("z", "x", "ahead", "rough")))



class WithoutTorch(unittest.TestCase):
    def test_the_same_answer_from_the_numbers_alone(self):
        try:
            import torch
        except ImportError:
            self.skipTest("no torch")
        import numpy as np
        from eye_learn import KEPT, WIDE, NumpyNet, network
        torch.manual_seed(3)
        net = network().eval()
        torch.nn.init.normal_(net.last.weight, std=.1)
        dice = np.random.default_rng(1)
        z, a = dice.normal(size=(3, KEPT, 13, WIDE)).astype(np.float32), dice.normal(size=(3, 22, WIDE)).astype(np.float32)
        with torch.inference_mode():
            want = net(torch.from_numpy(z), torch.from_numpy(a)).numpy()
        got = NumpyNet({k: v.tolist() for k, v in net.state_dict().items()})(z, a)
        self.assertGreater(np.abs(want).max(), .01)
        self.assertLess(np.abs(want - got).max(), 1e-4)


class Correct(unittest.TestCase):
    """What was learned may only move the plain estimate so far."""
    laser = np.array([1.5])

    def test_together_and_bounded(self):
        a = np.full((1, 20), .8)
        out = el.correct(a, np.full((1, 20), 1.4), self.laser)
        self.assertTrue(np.allclose(out, 1.2))                                  # 1.5 times at most
        self.assertTrue(np.allclose(el.correct(a, np.full((1, 20), .5), self.laser), .5))      # nearer always
        self.assertTrue(np.allclose(el.correct(a, np.full((1, 20), 1.1), np.array([.9])), .9)) # not beyond the laser
        self.assertTrue(np.allclose(el.correct(a, np.full((1, 20), 1.1), np.array([.5])), .8)) # nor nearer than either says
        self.assertTrue((el.correct(np.full((1, 20), FAR), np.full((1, 20), 2.4), self.laser) == FAR).all())

    def test_a_thin_leg_stays_before_the_wall(self):
        for leg in (.3, .4, .5, .7):
            for laser in (1.5, 0.):
                a = np.full((1, 20), 1.)
                a[0, 9] = leg
                out = el.correct(a, np.full((1, 20), 1.9), np.array([laser]))[0]
                self.assertLess(out[9], out[8] - .1)
                self.assertLessEqual(out[9], leg * (1.5 if laser else 1.2) + 1e-9)
                if leg <= (.3 if laser else .5):
                    self.assertAlmostEqual(out[9], leg)


@unittest.skipIf(torch is None, "needs the Python with torch")
class Exam(unittest.TestCase):
    def setUp(self):
        self.few, el.FEWEST = el.FEWEST, 800
        self.addCleanup(setattr, el, "FEWEST", self.few)

    def test_learns_what_can_be_learned_and_refuses_the_rest(self):
        net, report = el.exam(world(np.random.default_rng(0)), BASIS)
        self.assertTrue(report["passed"], report)
        self.assertTrue(all(report["learned"]["error"] < p["error"] for p in report["pushed"]))
        self.assertLessEqual(report["learned"]["past"], report["held"] + .01)
        self.assertFalse(el.better(report["plain"], {**report["learned"], "missed": report["plain"]["missed"] + .02}))
        self.assertLess(report["learned"]["error"], .85 * report["plain"]["error"])
        self.assertGreaterEqual(report["learned"]["noticed"], report["plain"]["noticed"] - .01)
        right = world(np.random.default_rng(1), useful=False)
        right["ahead"] = np.repeat(np.where(right["mm"] > 0, right["mm"] / 1000, 1.9)[:, None], 20, 1)
        self.assertFalse(el.exam(right, BASIS)[1]["passed"])    # nothing to improve
        names = [f"new{i}" for i in range(8)]
        d = world(np.random.default_rng(2))
        good = el.exam(d, BASIS, net, names)[1]
        self.assertFalse(good["withdraw"], good)
        net.recordings = tuple(names)                       # it has seen them all: nothing fair to compare on
        report = el.exam(d, BASIS, net, names)[1]
        self.assertFalse(report["passed"] or report["withdraw"], report)
        net.recordings = ()
        with torch.no_grad():
            net.net.last.bias -= 2                          # calls everything near
        bad = el.exam(d, BASIS, net, names)[1]
        self.assertTrue(bad["withdraw"], bad)

    def test_the_car_gets_it_only_with_the_owners_yes(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / "seen").mkdir()
            (t / "captures").mkdir()
            np.savez(t / "basis.npz", **BASIS)
            d = world(np.random.default_rng(0))
            for g in range(8):
                np.savez(t / "seen" / f"{g}.npz", size=1, **{k: v[d["g"] == g] for k, v in d.items() if k != "g"})
            self.assertFalse(el.lesson("none", t, t / "captures"))
            self.assertTrue((t / "candidate.json").exists())
            self.assertFalse((t / "current.json").exists())
            (t / "auto").touch()
            (t / "seen" / "0.npz").rename(t / "seen" / "0.bad")     # one recording less changes nothing
            self.assertTrue(el.lesson("none", t, t / "captures"))
            net = el.load(t / "current.json")
            self.assertEqual(len(net.recordings), 7)
            self.assertFalse((t / "previous.json").exists())        # there was none before
            self.assertEqual(len((t / "exams.jsonl").read_text().splitlines()), 2)
            # What was saved answers as in the exam, and one picture at a time like many.
            one = np.concatenate([said(net, d, slice(i, i + 1)) for i in range(5)])
            np.testing.assert_allclose(one, said(net, d, slice(0, 5)), rtol=1e-3)
            inner = np.zeros((13, 24, 384), np.float32)
            plain, ahead, rough, told = net.look(np.repeat(INVERSE[:, None] * 3 + 1, 320, 1), inner, 0)
            self.assertTrue(np.isfinite(ahead).all() and (ahead > 0).all() and (ahead <= FAR).all())
            self.assertEqual(told.shape, (20,))
            self.assertIsNone(net.look(np.zeros((240, 320)), inner, 0)[1])      # a picture without a floor: as before


class ByHand(unittest.TestCase):
    def test_it_steps_as_torchs_own_does(self):
        import torch
        torch.manual_seed(1)
        mine = torch.nn.Sequential(torch.nn.Linear(6, 5), torch.nn.SiLU(), torch.nn.Linear(5, 1))
        theirs = torch.nn.Sequential(torch.nn.Linear(6, 5), torch.nn.SiLU(), torch.nn.Linear(5, 1))
        theirs.load_state_dict(mine.state_dict())
        opt, own = torch.optim.AdamW(theirs.parameters(), 1.5e-3, weight_decay=.05), el.AdamW(mine, 41)
        plan = torch.optim.lr_scheduler.OneCycleLR(opt, 2e-3, total_steps=41)
        for i in range(40):
            x = torch.randn(8, 6)
            self.assertAlmostEqual(el.one_cycle(i, 41)[0], opt.param_groups[0]["lr"], 12)
            self.assertAlmostEqual(el.one_cycle(i, 41)[1], opt.param_groups[0]["betas"][0], 12)
            opt.zero_grad()
            theirs(x).square().mean().backward()
            opt.step(), plan.step()
            mine(x).square().mean().backward()
            own.step()
        for a, b in zip(mine.parameters(), theirs.parameters()):
            self.assertLess(float((a - b).abs().max()), 1e-6)

    def test_it_learns_without_what_the_deck_has_not(self):
        import subprocess
        code = ("import sys\nfor n in ('sympy','mpmath','networkx','jinja2','fsspec','setuptools','filelock'): sys.modules[n] = None\n"
                "import numpy as np, eye_learn as el\nel.device = lambda: 'cpu'\nr = np.random.default_rng(0)\nn = 200\n"
                "d = dict(z=r.standard_normal((n,13,24,64)).astype('f4'), x=r.random((n,20,20)).astype('f4'), ahead=r.random((n,20))+.2,"
                " rough=np.zeros(n), mm=r.integers(200,2500,n).astype(float), at=np.arange(n), knock=np.zeros(n), g=np.zeros(n))\n"
                "assert np.isfinite(el.fit(d, np.ones(n, bool)).said(d['z'], d['x'], d['ahead'], d['rough'])).all()\nprint('ok')")
        ran = subprocess.run([sys.executable, "-B", "-c", code], cwd=Path(el.__file__).parent, capture_output=True, text=True)
        self.assertEqual(ran.stdout.strip()[-2:], "ok", ran.stderr[-600:])


class Back(unittest.TestCase):
    def test_no_torch_no_rollback_to_bad_weights(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as t:
            folder = Path(t)
            good = el.Learned(el.network(), BASIS).plain()
            el.save(folder / "current.json", good)
            before = (folder / "current.json").read_bytes()
            with mock.patch.dict(sys.modules, torch=None):
                for bad in (dict(good, net={}), dict(good, net={**good["net"], "last.bias": [float("nan")]}),
                            dict(good, net={**good["net"], "last.bias": [1000.]}),
                            dict(good, net={**good["net"], "near.1.weight": []}),
                            dict(good, basis={**good["basis"], "mean": [float("inf")] * 384})):
                    el.save(folder / "previous.json", bad)
                    self.assertFalse(el.back(folder))
                    self.assertEqual((folder / "current.json").read_bytes(), before)
                el.save(folder / "previous.json", good)
                self.assertTrue(el.back(folder))

    def test_one_step_and_only_new_recordings_can_replace_it_again(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            whole = lambda *names: dict(el.Learned(el.network(), BASIS).plain(), recordings=list(names))
            self.assertFalse(el.back(t))
            old, new = whole("a"), whole("a", "b")
            el.save(t / "current.json", new)
            self.assertFalse(el.back(t))
            (t / "previous.json").write_text("{")
            self.assertFalse(el.back(t))            # a broken one is never put into the car
            self.assertEqual(json.loads((t / "current.json").read_text()), new)
            el.save(t / "previous.json", old)
            self.assertTrue(el.back(t))
            self.assertEqual(json.loads((t / "current.json").read_text()), dict(old, recordings=["a", "b"]))
            self.assertTrue(el.back(t))             # and forward again
            self.assertEqual(json.loads((t / "current.json").read_text())["net"], new["net"])
            (t / "current.json").unlink()           # withdrawn meanwhile
            self.assertTrue(el.back(t))
            self.assertEqual(json.loads((t / "current.json").read_text())["net"], old["net"])
            self.assertFalse((t / "previous.json").exists())


class Reading(unittest.TestCase):
    def test_bare_floor_and_bad_files(self):
        depth = np.repeat(INVERSE[:, None] * 3 + 1, 320, 1)
        x, rough = el.profile(depth)
        self.assertLess(np.abs(x).max(), 1e-3)
        with tempfile.TemporaryDirectory() as t:
            for text in ("", "{", "{}", '{"net": 3}', '{"net": {}}', '{"net": {"mean": [1]}, "basis": {}}'):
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
        calls, interrupted = [], []

        async def learn(captures, busy):
            calls.append(captures)
            for _ in range(60):
                if busy():
                    interrupted.append((bool(s.bench_hold), s.held()))
                    return False
                await asyncio.sleep(.05)
            return True
        s = SimpleNamespace(teaching=None, roam=None, nonstop=None, bench_hold=None, eyes=SimpleNamespace(learn=learn),
                            paused=False, resting=lambda: False)
        s.held = lambda: mac_preview.Watch.held(s)
        job = asyncio.create_task(mac_preview.Watch.learn_after_runs(s, "c", pause=.2))
        self.addCleanup(job.cancel)
        await asyncio.sleep(1.2)
        self.assertEqual(calls, [])                 # nothing was driven
        s.roam = object()
        await asyncio.sleep(1.2)
        self.assertEqual(calls, [])                 # not during a run
        s.roam, s.nonstop = None, object()
        await asyncio.sleep(1.2)
        self.assertEqual(calls, [])                 # nor in a pause between two runs
        s.nonstop, s.paused = None, True
        await asyncio.sleep(1.3)
        self.assertEqual(calls, [])                 # Home still asks the rover to stand
        s.paused = False
        await asyncio.sleep(1.3)
        self.assertEqual(len(calls), 1)
        s.bench_hold = object()
        await asyncio.sleep(1.2)
        self.assertEqual(interrupted, [(True, False)])    # a manual press alone interrupted the lesson
        self.assertEqual(len(calls), 1)                   # it must not restart during the press
        s.bench_hold = None                         # cut short: once more
        await asyncio.sleep(1.5)
        self.assertEqual(len(calls), 2)
        s.paused = True
        await asyncio.sleep(1.2)
        self.assertEqual(interrupted, [(True, False), (False, True)])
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
