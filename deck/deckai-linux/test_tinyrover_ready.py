"""tinyrover_ready: the training rules on a sampled stream, and the short lines it prints."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import tinyrover_ready as R

S = R.S
MS = 1_000_000


def frame(n, **change):
    """Frame n of a healthy 10 fps stream, as /state shows it."""
    ms = 5000 + 100 * n
    m = {"type": "frame", "session": 7, "epoch": "0123456789ABCDEF", "seq": n, "capture_us": ms * 1000, "ms": ms,
         "front": [900, ms - 50], "rear": [600, ms - 50], "sonar": [-1, ms - 60], "imu_ok": 1, "imu": [[ms, 0, 0, 1, 0, 0, 0]],
         "imu_drop": 0, "hit": 0, "tilt": 0, "why": "ready", "active": "STOP", "fresh": "fresh", "gap": 0,
         "age_upper_ns": 90 * MS, "ingress_ns": ms * MS}
    m.update(change)
    return {k: v for k, v in m.items() if v is not ...}


def stream(count=120, **change):
    return [frame(n, **{k: v(n) if callable(v) else v for k, v in change.items()}) for n in range(1, count + 1)]


class Station:
    """A /state and /image that serve `frames` one each 100 ms of a fake clock."""

    def __init__(self, frames, split="bench", image=b""):
        self.frames, self.split, self.image, self.t, self.asked = frames, split, image, 0, []

    def mono(self):
        return self.t

    def sleep(self, seconds):
        self.t += int(seconds * 1e9)

    def get(self, path, ui):
        self.asked.append(path)
        if path == "/image":
            return {}, self.image
        n = self.t // (100 * MS)
        m = self.frames[n] if n < len(self.frames) else {}
        if isinstance(m, Exception):
            raise m
        return {}, json.dumps({"frame": m, "capture": {"split": self.split} if m else None}).encode()


class Report(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name in ("state", "captures"):
            (self.root / name).mkdir()
        (self.root / "state/ui-token").write_text("ab" * 16)
        self.now = 1_800_000_000

    def report(self, frames, **kw):
        station = self.station = Station(frames, **kw)
        with patch.object(S.T, "store", return_value=self.root):
            lines = R.report("home", {}, get=station.get, now=lambda: self.now,
                             sampler=lambda ui, get: R.sample(ui, get, station.sleep, station.mono, 12))
        for line in lines:
            self.assertLessEqual(len(line), S.MAX_LINE)
            for secret in ("ab" * 16, "0123456789ABCDEF", "127.0.0.1", str(self.root)):
                self.assertNotIn(secret, line)
        return lines

    def verdict(self, frames, **kw):
        return self.report(frames, **kw)[-1].partition("verdict ")[2]

    def test_a_healthy_stream(self):
        lines = self.report(stream(), split="train")
        self.assertEqual(len(lines), 6)
        self.assertIn("1/6 dist front_ok=100% min=0.9m med=0.9m rear_ok=100% min=0.6m med=0.6m", lines[0])
        self.assertIn("read=120 fps=10.0 fresh=100% windows=112 pass_move=100% pass_stop=100% seen=100%", lines[1])
        self.assertIn("imu_ok=100% imu_drop=0% tilt=0% impact=0%", lines[2])
        self.assertTrue(lines[-1].endswith("verdict good=STOP,L,R,F,FL,FR,B,BL,BR blocked=none run=train"))
        self.assertEqual(self.station.asked.count("/image"), 1)

    def test_distance_sensors_block_only_their_own_actions(self):
        for change, blocked in (
                ({"rear": [-1, 0]}, "B,BL,BR:rear_silent"),
                ({"rear": lambda n: [-1, 5000 + 100 * n - 40]}, "B,BL,BR:rear_no_echo"),
                ({"rear": lambda n: [299, 5000 + 100 * n]}, "B,BL,BR:rear_close"),
                ({"front": lambda n: [900, 5000 + 100 * n - 220]}, "F,FL,FR:front_silent"),
                ({"front": lambda n: [349, 5000 + 100 * n]}, "F,FL,FR:front_close"),
                ({"sonar": lambda n: [200, 5000 + 100 * n - 349]}, "F,FL,FR:sonar_close")):
            text = self.verdict(stream(**change))
            self.assertIn(f"blocked={blocked} run=bench_not_trained", text)
            self.assertIn("good=STOP,L,R,", text)

    def test_every_fifth_frame_stale_leaves_only_stop(self):
        lines = self.report(stream(fresh=lambda n: "expired" if n % 5 == 0 else "fresh",
                                   age_upper_ns=lambda n: 400 * MS if n % 5 == 0 else 90 * MS))
        self.assertIn("fresh=80%", lines[1])
        self.assertIn("pass_move=0%", lines[1])
        self.assertIn("good=STOP blocked=L,R:stale;F,FL,FR:stale;B,BL,BR:stale", lines[-1])

    def test_a_frame_that_expired_only_while_waiting_was_fresh(self):
        self.assertEqual(R.arrival_fresh(frame(1, fresh="expired", age_upper_ns=300 * MS, ingress_ns=0), 100 * MS), "fresh")
        self.assertEqual(R.arrival_fresh(frame(1, fresh="expired", age_upper_ns=300 * MS, ingress_ns=0), 10 * MS), "expired")
        self.assertEqual(R.arrival_fresh(frame(1, fresh="no_sync", ingress_ns=0), 0), "no_sync")
        self.assertEqual(R.arrival_fresh({"fresh": "expired"}, 0), "expired")

    def test_car_state_blocks_moves(self):
        for change, word in (({"tilt": 1}, "tilt"), ({"hit": 1}, "impact"), ({"imu_drop": 3}, "imu_lost"),
                             ({"why": "link_timeout"}, "safety_stop")):
            self.assertIn(f"good=STOP blocked=L,R:{word};", self.verdict(stream(**change)))
        self.assertIn("good=none blocked=STOP:imu_lost;", self.verdict(stream(imu_ok=0)))
        self.assertIn("good=none blocked=STOP:imu_lost;", self.verdict(stream(imu=[])))

    def test_link_drops(self):
        frames = stream()
        frames[40:45] = [{}] * 5
        for i in range(45, 120):
            frames[i] = dict(frames[i], session=8, seq=i - 44)
        station = Station(frames)
        seen = R.sample("", station.get, station.sleep, station.mono, 12)["frames"]
        self.assertEqual(R.judge(seen, 30), (None, None))
        self.assertEqual(R.judge(seen, 38), ("link_lost", "link_lost"))
        self.assertIsNone(R.judge(seen, len(seen) - 2))             # the sample ended, not the link
        started = self.now - 1800
        found = [(started + at, f"e-{at}", "") for at in (5, 600, 900)] + [(started - 50, "before", "")]
        self.assertEqual(R.link(found, {"started_at": started}, self.now), "link drops=2 in_min=30 per_h=4.0")
        self.assertEqual(R.link([], None, self.now), "link drops=0 in_min=60 per_h=0.0")

    def test_frames_missed_by_this_check_are_not_judged_and_real_gaps_fail(self):
        frames = stream(20)
        self.assertIsNone(R.judge(frames[:5] + frames[6:], 2))
        frames[5]["gap"], frames[5]["fresh"] = 1, "gap"
        self.assertEqual(R.judge(frames[:4] + frames[5:], 2), ("frame_gap", "frame_gap"))
        slow = [frame(n, capture_us=n * 401_000) for n in range(1, 9)]
        self.assertEqual(R.judge(slow, 0), ("frame_gap", "frame_gap"))

    def test_missing_fields(self):
        text = self.verdict(stream(front=..., why=..., gap=..., tilt=..., sonar="x"))
        self.assertIn("good=none blocked=STOP:field_missing;L,R:field_missing;F,FL,FR:front_silent;", text)
        self.assertIn("too_few_frames", self.verdict(stream(seq=...)))
        self.assertIn("too_few_frames", self.verdict(stream(type="state")))

    def test_station_down_car_offline_and_no_ssd(self):
        for frames, word in (([ConnectionRefusedError()] * 200, "station_down"), ([], "car_offline")):
            lines = self.report(frames)
            self.assertEqual(len(lines), 3)
            self.assertIn(f"now={word}", lines[0])
            self.assertIn(f"good=none blocked=STOP:{word};L,R:{word};F,FL,FR:{word};B,BL,BR:{word}", lines[-1])
            self.assertLess(len(self.station.asked), 20)
        (self.root / "state/ui-token").unlink()
        self.assertIn("STOP:station_down", self.verdict(stream()))
        self.assertEqual(self.station.asked, [])
        with patch.object(S.T, "store", side_effect=S.T.Stop("x")):
            self.assertEqual(R.report("home", {}), ["DECKAI_TINYROVER_READY 1/1 verdict good=none blocked=all:no_ssd run=unknown"])

    def test_picture(self):
        sof = b"\x08" + (240).to_bytes(2, "big") + (320).to_bytes(2, "big") + b"\1\1\x11\0"
        jpeg = b"\xff\xd8\xff\xc0" + (len(sof) + 2).to_bytes(2, "big") + sof + b"\xff\xda\0\2x\xff\xd9"
        for output, text in ((b"20 5\n", "mean=20/255 contrast=5 kb=0.0 view=dark"), (b"90 5", "view=blank"),
                             (b"90 40", "view=ok"), (b"", "view=not_measured")):
            def run(argv, **kw):
                self.assertEqual((argv[:4], kw["input"]), (["/usr/bin/nice", "-n", "19", "python"], jpeg))
                return subprocess.CompletedProcess(argv, 0, output)
            with patch.object(S, "runtime", return_value=("python", None)):
                self.assertIn(text, R.picture(self.root, "", lambda *_a: ({}, jpeg), run))
        self.assertIn("view=none", R.picture(self.root, "", lambda *_a: ({}, b"")))
        self.assertIn("view=not_measured", R.picture(self.root, "", lambda *_a: ({}, jpeg)))     # no env.json

    def folder(self, start, frames, seconds):
        path = self.root / "captures" / f"{start * 10**9}-0123456789ABCDEF-{start % 1000}"
        path.mkdir()
        log = path / "events.jsonl"
        log.write_text("".join(json.dumps(frame(n)) + "\n" for n in range(1, frames + 1)) + '{"type":"ack","seq":1}\n')
        for n in {1, (frames + 1) // 2, frames}:
            (path / f"{n}.jpg").write_bytes(b"x" * 4096)
        os.utime(log, (start + seconds, start + seconds))

    def test_disk_use_without_walking_the_pictures(self):
        self.folder(self.now - 3 * R.DAY, 50, 3600)
        self.folder(self.now - 7200, 100, 7200)
        (self.root / "captures/other").mkdir()
        found, cache = R.runs(self.root), {}
        self.assertEqual(len(found), 2)
        real = R.run_size
        with patch.object(R, "run_size", side_effect=lambda p: (1e9 * real(p)[1], *real(p)[1:])) as sized:
            text = R.disk(self.root, found, cache, self.now)
            self.assertIn("used~150.0GB per_day~100.0GB pictures~0k runs=2/2 free=", text)
            R.disk(self.root, found, cache, self.now)
            self.assertEqual(sized.call_count, 3)           # the finished run is not measured again
            with patch.object(R, "NEW_RUNS", 1):
                self.assertIn("runs=1/2", R.disk(self.root, found, {}, self.now))
        size, frames, _end = real(found[0][2])
        self.assertEqual(frames, 100)
        self.assertGreaterEqual(size, 100 * 4096)

    def test_loop_spaces_the_lines_and_survives_an_error(self):
        said, slept = [], []
        with patch.object(R, "report", side_effect=[["a", "b"], KeyError("x")]):
            R.loop("home", said.append, slept.append, rounds=2)
        self.assertEqual(said, ["a", "b", "DECKAI_TINYROVER_READY failed=KeyError"])
        self.assertEqual(slept, [R.FIRST, 12, 12, R.REPEAT, 12, R.REPEAT])

    def test_only_reads_of_state_and_image(self):
        source = Path(R.__file__).read_text()
        self.assertEqual(sorted(set(R.re.findall(r'get\("([^"]+)", ui', source))), ["/image", "/state"])
        for word in (".write", "_write", "Request(", "urlopen", "systemctl", "systemd-run"):
            self.assertNotIn(word, source)


class RoundSize(unittest.TestCase):
    def test_a_round_after_a_finish_counts_only_its_own_pictures(self):
        import tempfile
        for first in (1, 50_001):
            with tempfile.TemporaryDirectory() as tmp, patch.object(R, "allocated", lambda p: os.lstat(p).st_size):
                folder = Path(tmp)
                rows = [{"type": "state"}] + [{"type": "frame", "seq": n} for n in range(first, first + 5)]
                (folder / "events.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
                for n in range(first, first + 5):
                    (folder / f"{n}.jpg").write_bytes(b"j" * 100)
                size, frames, _end = R.run_size(folder)
                self.assertEqual((frames, size), (5, 500 + (folder / "events.jsonl").stat().st_size))


if __name__ == "__main__":
    unittest.main()
