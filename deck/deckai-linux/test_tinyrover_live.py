"""tinyrover_live: the Learn page's live camera view and its worker. Synthetic frames only, never a real picture.

Offline parts need nothing but the standard library: a clock that runs 130 s of stream in a moment, a 15 s drop with its
recovery, the STOP filter, the label mapping and the page in four languages. With TINYROVER_HOST (the pinned host/
directory, numpy + pillow) the STOP filter is also checked against policy.allowed itself. With TINYROVER_LIVE_SECONDS
(the VM run: 125) the real worker runs that long against a fake HTTP station that drops for 12 s, with the diagnostic
weights when tensorflow is there, while the page reads it like the Deck does.
"""
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import itertools
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import unittest.mock
from urllib.error import URLError

sys.path.insert(0, str(Path(__file__).resolve().parent))
import home_theme  # noqa: E402
import learn_panel as P  # noqa: E402
import tinyrover_live as L  # noqa: E402
import tinyrover_shadow_diag as D  # noqa: E402
import test_learn_panel as TP  # noqa: E402

LIVE_BOX = (*P.LIVE_PIC, 160 * P.LIVE_SCALE, 120 * P.LIVE_SCALE)


def inside(box, outer):
    """box lies within outer (x, y, w, h)."""
    (x, y, w, h), (x0, y0, w0, h0) = box, outer
    return x0 <= x and y0 <= y and x + w <= x0 + w0 and y + h <= y0 + h0


HOST = os.environ.get("TINYROVER_HOST")
REAL_SECONDS = int(os.environ.get("TINYROVER_LIVE_SECONDS") or 0)
ACTIONS = ["STOP", "F", "B", "L", "R", "FL", "FR", "BL", "BR"]      # policy.ACTIONS, pinned fec654b
ZH = {"STOP": "停止", "F": "前进", "B": "后退", "L": "左转", "R": "右转",
      "FL": "前进左转", "FR": "前进右转", "BL": "后退左转", "BR": "后退右转"}
TOKEN = "0123456789abcdef0123456789abcdef"


def stub_policy():
    """policy's two names the worker uses; allowed() as the pinned policy.allowed reads the frame."""
    def allowed(a, m):
        if a == "STOP":
            return True
        if m["hit"] or m["tilt"] or not m["imu_ok"]:
            return False
        dist = lambda k, n=220: m[k][0] if ((m["ms"] - m[k][1]) & 0xFFFFFFFF) < n and m[k][0] > 0 else None
        if a.startswith("F"):
            return (dist("front") or 0) >= 350 and (dist("sonar", 350) or 9999) >= 350
        if a.startswith("B"):
            return (dist("rear") or 0) >= 300
        return True
    return types.SimpleNamespace(ACTIONS=ACTIONS, allowed=allowed)


def frame(seq, ms, fresh="fresh", pic=b""):
    return {"type": "frame", "epoch": "a1b2c3d4e5f60718", "session": 4242, "seq": seq, "fresh": fresh,
            "age_upper_ns": 20_000_000, "sha256": hashlib.sha256(pic).hexdigest(), "active": "STOP", "ms": ms,
            "imu_ok": True, "imu": [[ms - 5, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]], "tilt": False, "hit": False,
            "front": [600, ms - 30], "rear": [-1, ms - 40], "sonar": [800, ms - 100]}


def predict(pic):
    """Synthetic picture n: confident F when n % 3 == 0, confident B (the rear reads no echo: blocked) when 1,
    flat (below the 0.80 threshold) when 2."""
    n = int(pic.split(b":")[1])
    if n % 3 == 0:
        return [0.02, 0.9, 0.01, 0.01, 0.02, 0.01, 0.01, 0.01, 0.01]
    if n % 3 == 1:
        return [0.01, 0.01, 0.92, 0.01, 0.01, 0.01, 0.01, 0.01, 0.01]
    return [1 / 9] * 9


class Clock:
    """Monotonic and wall time that move only when the worker sleeps: 130 s run in well under a second of CPU."""

    def __init__(self):
        self.ns, self.base = 0, 1_800_000_000.0

    def mono_ns(self):
        return self.ns

    def wall(self):
        return self.base + self.ns / 1e9

    def sleep(self, seconds):
        self.ns += int(seconds * 1e9)


class FakeConsole:
    """The station console in-process: a new synthetic frame every 0.1 s of the clock. From DROP[0] to DROP[1] the
    console is gone (URLError); then for STALE seconds it answers with expired frames only."""
    DROP, STALE = (40.0, 55.0), 5.0

    def __init__(self, clock, on_state=None):
        self.clock, self.on_state, self.calls = clock, on_state, {"state": 0, "image": 0}

    def now(self):
        return self.clock.ns / 1e9

    def current(self):
        seq = int(self.now() * 10) + 1
        pic = b"synthetic:%d" % seq
        fresh = "expired" if self.DROP[1] <= self.now() < self.DROP[1] + self.STALE else "fresh"
        return seq, pic, frame(seq, 100_000 + seq * 100, fresh, pic)

    def state(self):
        self.calls["state"] += 1
        if self.on_state:
            self.on_state()
        if self.DROP[0] <= self.now() < self.DROP[1]:
            raise URLError("connection refused")
        return {"frame": self.current()[2], "camera": "live", "drive": False, "camera_rotation": 0}

    def image(self):
        self.calls["image"] += 1
        if self.DROP[0] <= self.now() < self.DROP[1]:
            raise URLError("connection refused")
        seq, pic, _ = self.current()
        return seq, pic


def worker(folder, clock, console, **kw):
    return L.Worker(folder, console, predict, "6e976488e1d2" + "0" * 52, policy=stub_policy(), confidence=0.80,
                    fresh_ns=280_000_000, digest=lambda b: hashlib.sha256(b).hexdigest(), mono_ns=clock.mono_ns,
                    wall=clock.wall, sleep=clock.sleep, thumb=lambda jpeg, rotation: bytes(range(160)) * 120, **kw)


class InvertedMount(unittest.TestCase):
    def test_live_matches_unmodified_model_input_even_with_legacy_station(self):
        from PIL import Image
        image = Image.new("L", (320, 240))
        for xy, level in zip(((0, 0), (160, 0), (0, 120), (160, 120)), (32, 96, 160, 224)):
            x, y = xy
            image.paste(level, (x, y, x + 160, y + 120))
        stream = io.BytesIO()
        image.save(stream, "JPEG")
        jpeg = stream.getvalue()
        with tempfile.TemporaryDirectory() as folder:
            for angle in (180, 0):
                clock = Clock()
                console = FakeConsole(clock)
                console.state = lambda: dict(frame=frame(1, 100, pic=jpeg), camera="live",
                                             drive=False, camera_rotation=angle)
                console.image = lambda: (1, jpeg)
                w = worker(folder, clock, console)
                w.thumb = L.grey
                seen = []
                w.models.predict = lambda pic: seen.append(pic) or predict(b"synthetic:3")
                w.step(None)
                self.assertEqual(seen, [jpeg])
                self.assertEqual(w.pixels, L.grey(jpeg, 0))
                self.assertNotEqual(w.pixels, L.grey(jpeg, 180))


class Labels(unittest.TestCase):
    def test_nine_actions_and_their_chinese_labels(self):
        self.assertEqual(D.ZH, ZH)
        self.assertEqual(list(D.ZH), ACTIONS)
        for action, zh in ZH.items():       # the page says the same word as the worker's record
            self.assertEqual(P.STRINGS["learn_diag_" + action]["zh"], zh)
        self.assertEqual(list(P.DIAG_ORDER), ACTIONS)

    @unittest.skipUnless(HOST, "TINYROVER_HOST not set")
    def test_the_pinned_policy_has_the_same_nine(self):
        _shadow, _replay, policy = D.load_host(HOST)
        self.assertEqual(policy.ACTIONS, ACTIONS)


class Packaged(unittest.TestCase):
    def test_the_page_imports_the_live_view_from_the_overlay_layout(self):
        """As build_tinyrover_overlay lays out stage-b: tinyrover_shadow_diag only under shadow-diag/."""
        import zipfile
        import build_tinyrover_overlay as B
        here = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "app.pyz"
            with zipfile.ZipFile(app, "w") as z:
                for name in B.MODULES["stage-b"]:
                    if name in ("tinyrover_live.py", "learn_panel.py", "home_theme.py"):
                        z.write(here / name, name)
                for name in B.SHADOW_SCRIPTS:
                    z.write(here / name, "shadow-diag/" + name)
            self.assertNotIn("tinyrover_shadow_diag.py", zipfile.ZipFile(app).namelist())
            code = ("import sys; sys.path[:0] = [sys.argv[1]]; import learn_panel, tinyrover_live; "
                    "print(tinyrover_live.D.MODEL_LABEL)")
            out = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(app)], capture_output=True, text=True,
                                 timeout=60, cwd=tmp)
            self.assertEqual(out.returncode, 0, out.stderr[-2000:])
            self.assertEqual(out.stdout.strip(), D.MODEL_LABEL)


class StopFilter(unittest.TestCase):
    def prediction(self, raw, conf):
        return {"status": "prediction", "raw_top1": raw, "conf": conf}

    def check(self, allowed):
        m = frame(9, 100_900)
        f = lambda status, ev, fr=m: L.stop_filter(status, ev, fr, allowed, 0.80)
        self.assertEqual(f("live", self.prediction("F", 0.9)), ("F", None))
        self.assertEqual(f("live", self.prediction("L", 0.81)), ("L", None))
        self.assertEqual(f("live", self.prediction("F", 0.79)), ("STOP", "low_conf"))
        self.assertEqual(f("live", self.prediction("B", 0.95)), ("STOP", "sensor_block"))     # rear -1: no echo
        self.assertEqual(f("live", self.prediction("F", 0.95), dict(m, front=[200, m["ms"] - 30])), ("STOP", "sensor_block"))
        self.assertEqual(f("live", self.prediction("F", 0.95), dict(m, front=[600, m["ms"] - 500])), ("STOP", "sensor_block"))
        self.assertEqual(f("live", self.prediction("R", 0.95), dict(m, hit=True)), ("STOP", "sensor_block"))
        self.assertEqual(f("live", self.prediction("F", 0.95), {}), ("STOP", "sensor_unknown"))
        self.assertEqual(f("live", self.prediction("STOP", 0.95)), ("STOP", None))
        self.assertEqual(f("stale", self.prediction("F", 0.99)), ("STOP", "stale"))
        self.assertEqual(f("offline", self.prediction("F", 0.99)), ("STOP", "offline"))
        self.assertEqual(f("live", None), ("STOP", "stale"))
        self.assertEqual(f("live", {"status": "stale_frame"}), ("STOP", "stale"))

    def test_stop_unless_live_confident_and_allowed(self):
        self.check(stub_policy().allowed)

    @unittest.skipUnless(HOST, "TINYROVER_HOST not set")
    def test_with_the_pinned_policy_allowed(self):
        _shadow, replay, policy = D.load_host(HOST)
        self.assertEqual(replay.CONFIDENCE, 0.80)
        self.check(policy.allowed)


class Record(unittest.TestCase):
    def test_pack_and_read_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            meta = {"status": "live", "n": 3, "w": 4, "h": 2, "wall": 100.0}
            L.write_atomic(Path(tmp) / L.FRAME, L.pack(meta, b"\x00\x10\x20\x30\x40\x50\x60\x70"))
            got = L.read(tmp, wall=lambda: 101.5)
            self.assertEqual((got["meta"]["n"], got["pixels"], got["age"]), (3, b"\x00\x10\x20\x30\x40\x50\x60\x70", 1.5))
            self.assertEqual(oct(os.stat(Path(tmp) / L.FRAME).st_mode & 0o777)[-3:], "600" if os.name != "nt" else
                             oct(os.stat(Path(tmp) / L.FRAME).st_mode & 0o777)[-3:])
            (Path(tmp) / L.FRAME).write_bytes(b"TRL1\x00\x00\xff\xffcut")
            self.assertEqual(L.read(tmp), {"missing": True})
            self.assertEqual(L.read(Path(tmp) / "none"), {"missing": True})
            L.write_atomic(Path(tmp) / L.FRAME, L.pack(meta, b"\x00"))      # wrong size: no picture
            self.assertIsNone(L.read(tmp)["pixels"])


class Run130(unittest.TestCase):
    """130 s of stream on a clock that is sped up: the page's reader samples the record as it goes."""

    def test_130_seconds_with_a_drop_and_its_recovery(self):
        clock = Clock()
        with tempfile.TemporaryDirectory() as tmp:
            seen = []

            def sample():           # what the page would read at that moment (every third poll)
                console.polls = getattr(console, "polls", 0) + 1
                if console.polls % 3:
                    return
                got = L.read(tmp, wall=clock.wall)
                if "meta" in got:
                    m = got["meta"]
                    seen.append((clock.ns / 1e9, m["status"], m["shown"], m["filter"], m["n"], m["seq"],
                                 got["pixels"] is not None))
            console = FakeConsole(clock, sample)
            w = worker(tmp, clock, console, watch=False)
            summary = w.run(130)
            self.assertEqual(summary["ended"], "seconds")
            self.assertGreaterEqual(summary["seconds"], 130)
            self.assertGreater(summary["predictions"], 1000)          # 10 frames a second, minus the drop
            self.assertEqual((summary["stalls"], summary["recoveries"]), (1, 1))
            self.assertGreaterEqual(summary["longest_stall_s"], 20)    # 15 s cut + 5 s expired frames
            self.assertEqual(summary["model_label"], D.MODEL_LABEL)
            self.assertEqual(set(summary["by_raw_top1"]), {"F", "B", "STOP"})     # flat: the first, STOP
            # live before the drop, offline in it, stale on expired frames, live again: seen by the reader
            phase = lambda a, b: {s[1] for s in seen if a <= s[0] < b}
            self.assertEqual(phase(1, 40), {"live"})
            self.assertEqual(phase(41.5, 55), {"offline"})
            self.assertEqual(phase(55.5, 60), {"stale"})
            self.assertEqual(phase(62, 130), {"live"})
            # never anything but STOP unless live, confident and allowed; the frame number and count always go up
            for t, status, shown, why, n, seq, pic in seen:
                if status != "live":
                    self.assertEqual((shown, why), ("STOP", status))
                elif why is not None:
                    self.assertEqual(shown, "STOP")
                    self.assertIn(why, ("low_conf", "sensor_block"))
                else:
                    self.assertNotEqual(shown, "B")       # rear no echo: B never passes
            shown = {(s[2], s[3]) for s in seen if s[1] == "live"}
            self.assertEqual(shown, {("F", None), ("STOP", "sensor_block"), ("STOP", "low_conf")})
            ns = [s[4] for s in seen]
            self.assertEqual(ns, sorted(ns))
            self.assertTrue(all(s[6] for s in seen if s[0] > 1))       # the last picture stays through the drop
            events = [json.loads(x)["status"] for x in (Path(tmp) / L.EVENTS).read_text().splitlines()]
            self.assertEqual(events, ["started", "stream_stalled", "stream_recovered", "summary"])
            end = L.read(tmp, wall=clock.wall)
            self.assertEqual((end["meta"]["ended"], end["meta"]["status"], end["pixels"]), ("seconds", "offline", None))
            self.assertEqual(console.calls["image"], summary["predictions"])     # expired frames are not fetched

    def test_it_ends_when_nobody_watches(self):
        clock = Clock()
        clock.base = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            L.touch(tmp)
            os.utime(Path(tmp) / L.WATCH, (clock.base - L.WATCH_SECONDS - 1,) * 2)
            summary = worker(tmp, clock, FakeConsole(clock)).run(130)
            self.assertEqual((summary["ended"], summary["predictions"]), ("unwatched", 0))
            L.touch(tmp)

            def keep():      # the page goes away at 30 s
                if clock.ns / 1e9 < 30:
                    os.utime(Path(tmp) / L.WATCH, (clock.wall(),) * 2)
            summary = worker(tmp, clock, FakeConsole(clock, keep)).run(130)
            self.assertEqual(summary["ended"], "unwatched")
            self.assertAlmostEqual(summary["seconds"], 30 + L.WATCH_SECONDS, delta=1)


def snap(status="live", shown="F", why=None, raw="F", conf=0.9, age=0.3, pixels=True, **kw):
    meta = {"schema": 1, "run": "r" * 32, "status": status, "n": 812, "shown": shown, "shown_zh": ZH[shown],
            "filter": why, "raw_top1": raw, "raw_zh": ZH.get(raw), "conf": conf, "seq": 76543, "session": 3074737027,
            "hash_ok": True, "picture": {"seq": 76543, "session": 3074737027, "wall": time.time() - age},
            "w": 160, "h": 120, "model_label": D.MODEL_LABEL, "model_sha256": "6e976488e1d2" + "0" * 52,
            "confidence_threshold": 0.8, "stalls": 1, "recoveries": 1, "wall": time.time() - age}
    meta.update(kw)
    noise = bytes((x * 7 + y * 13 + (x * y) % 17) % 256 for y in range(120) for x in range(160))
    return {"meta": meta, "pixels": noise if pixels else None, "age": age}


def snaps():
    yield {"loading": True}
    yield {"missing": True}
    yield snap()
    yield snap(shown="STOP", why="low_conf", conf=0.1189)
    yield snap(shown="STOP", why="sensor_block", raw="B", conf=0.99)
    yield snap(shown="STOP", why="sensor_unknown", raw="FL", conf=0.99)
    yield snap(status="stale", shown="STOP", why="stale")
    yield snap(status="offline", shown="STOP", why="offline", pixels=True)
    yield snap(status="offline", shown="STOP", why="offline", raw=None, conf=None, seq=None, pixels=False)
    yield snap(age=9)       # the worker has stopped writing
    yield snap(ended="unwatched", pixels=False)
    yield snap(raw="BR", shown="BR", conf=0.999, seq=99999999, n=99999999, session=9999999999, stalls=9999, recoveries=9999,
               model_label="some other label from a newer log")


class Page(unittest.TestCase):
    def panel(self, current, start=None):
        state = {"snap": current}
        p = P.LearnPanel("/home", learner=TP.Learner(TP.RESULT), mono=lambda: 0.0,
                         diag_read=lambda: {"shadow": None, "still": None, "running": False},
                         live_read=lambda: state["snap"], live_start=start or (lambda: None))
        p.show()
        p.act(("diag", None), 1)
        p.act(("live", None), 2)
        return p, state

    def texts(self, p, language="zh"):
        out = []
        p.render(lambda x, y, text, *a: out.append(text), lambda *a: None, lambda k: home_theme.text(k, language),
                 TP.width_of, TP.COLORS)
        return " ".join(out)

    def test_opens_from_the_shadow_results_and_closes_back_to_them(self):
        p, _ = self.panel(snap())
        self.assertIsNotNone(p.live)
        self.assertEqual([tap[1] for _b, tap in p.controls()], [("close", None)])
        p.act(("close", None), 3)
        self.assertIsNone(p.live)
        self.assertIsNotNone(p.diag)
        self.assertIn(("live", None), [tap[1] for _b, tap in p.controls()])
        p.act(("live", None), 4, local=False)           # a remote input does nothing
        self.assertIsNone(p.live)
        p.act(("live", None), 5)
        p.act(("close", None), 6)
        p.act(("close", None), 7)
        self.assertIsNone(p.diag)

    def test_every_frame_fits_in_every_language(self):
        x0, y0, w0, h0 = P.PAGE
        fit = TP.Page("test_every_view_fits_in_every_language")
        px, py = P.LIVE_PIC
        picture = (px, py, 160 * P.LIVE_SCALE, 120 * P.LIVE_SCALE)
        for language, current in itertools.product(("zh", "en", "fr", "es"), snaps()):
            p, state = self.panel(current)
            rows, fills = [], []

            def put(x, y, text, size, color, limit=30):
                self.assertNotIn("{}", text)
                self.assertLessEqual(len(text), limit, text)
                self.assertIn(color, TP.COLORS)
                self.assertLessEqual(x + TP.width_of(text, size), x0 + w0 + 4, (language, text))
                self.assertLessEqual(y + size, y0 + h0, (language, text))
                rows.append((x, y, x + TP.width_of(text, size), y + size, text))
            p.render(put, lambda *a: fills.append(a), lambda k: home_theme.text(k, language), TP.width_of, TP.COLORS)
            fit.check(rows, p, language)
            for r in rows if current.get("pixels") else ():      # no text on the picture
                self.assertFalse(r[0] < px + picture[2] and px < r[2] and r[1] < py + picture[3] and py < r[3],
                                 (language, r[4]))
            for x, y, w, h, colour in fills:
                if (x, y, w, h) in (P.CLOSE, tuple(P.PAGE)) or inside((x, y, w, h), P.CLOSE):
                    continue        # the back button above the page: home_theme draws it as rows of one shape
                self.assertTrue(x0 <= x and y0 <= y and x + w <= x0 + w0 and y + h <= y0 + h0, (x, y, w, h))
            dots = [f for f in fills if isinstance(f[4], bytes) and inside(f[:4], picture)]   # the picture's runs
            for x, y, w, h, _colour in dots:
                self.assertTrue(px <= x and py <= y and x + w <= px + picture[2] and y + h <= py + picture[3])
            if current.get("pixels"):
                self.assertLessEqual(len(dots), P.LIVE_RUNS)
                self.assertGreater(len(dots), 100)
            else:
                self.assertEqual(dots, [])

    def test_the_frame_its_judgement_and_the_marks(self):
        cases = (
            (snap(), ["判断：前进", "【实时】", "过滤：通过，显示原始首选", "模型原始首选：前进 · 置信 90.0%",
                      "帧号 76543 · 第 812 帧 · 会话 3074737027", "画面校验通过", "中断 1 次 · 已恢复 1 次",
                      "【诊断权重 / 非实车模型】权重 6e976488e1d2"]),
            (snap(shown="STOP", why="low_conf", conf=0.1189), ["判断：停止", "【实时】", "过滤：低于 80.0% 置信，显示为停止",
                                                              "模型原始首选：前进 · 置信 11.9%"]),
            (snap(shown="STOP", why="sensor_block", raw="BR", conf=0.97), ["判断：停止", "过滤：传感器不允许这个方向，显示为停止",
                                                                           "模型原始首选：后退右转 · 置信 97.0%"]),
            (snap(status="stale", shown="STOP", why="stale", age=0.5), ["判断：停止", "【画面过期】", "画面过期：显示为停止，等新画面",
                                                                         "最后画面 0 秒前"]),
            (snap(status="offline", shown="STOP", why="offline"), ["判断：停止", "【离线】", "取流中断：显示为停止，会自动重连"]),
            (snap(age=9), ["判断：停止", "【离线】", "实时程序没有运行：正在重新启动", "最后画面 9 秒前"]),
            (snap(status="live", shown="F", age=9), ["判断：停止"]),     # an old record never shows a move
        )
        for current, expected in cases:
            p, _ = self.panel(current)
            text = self.texts(p)
            for part in expected:
                self.assertIn(part, text, (current["meta"].get("status"), part))
            if current["meta"]["status"] != "live" or current["age"] >= P.LIVE_GONE or current["meta"]["filter"]:
                self.assertNotIn("判断：前进", text)

    def test_the_worker_is_started_again_when_it_is_gone(self):
        starts = []
        p, state = self.panel({"missing": True}, start=lambda: starts.append(1) or "link")
        self.assertEqual(len(starts), 1)
        self.assertIn("小车没有连上", self.texts(p))
        p.live_step(5)
        self.assertEqual(len(starts), 1)                # at most every LIVE_RESTART seconds
        p.live_step(P.LIVE_RESTART)
        self.assertEqual(len(starts), 2)
        state["snap"] = snap()
        p.live_step(30)
        self.assertEqual(len(starts), 2)                # running: not started again
        self.assertIn("【实时】", self.texts(p))
        state["snap"] = snap(age=P.LIVE_GONE + 1)
        p.live_step(31)
        self.assertEqual(len(starts), 3)
        state["snap"] = snap(ended="unwatched")
        p.live_step(31 + P.LIVE_RESTART)
        self.assertEqual(len(starts), 4)

    def test_the_screen_is_drawn_again_for_each_new_frame_only(self):
        p, state = self.panel(snap())
        self.assertTrue(p.poll(0))
        self.assertFalse(p.poll(0))
        p.live_step(1)
        self.assertFalse(p.poll(1))                     # the same frame read again
        state["snap"] = snap(n=813, seq=76544)
        p.live_step(2)
        self.assertTrue(p.poll(2))
        state["snap"] = snap(status="offline", shown="STOP", why="offline", n=813)
        p.live_step(3)
        self.assertTrue(p.poll(3))

    def test_runs_are_bounded_and_dimmed_when_not_live(self):
        fills = []
        p, state = self.panel(snap())
        p.render(lambda *a: None, lambda *a: fills.append(a), lambda k: home_theme.text(k, "zh"), TP.width_of, TP.COLORS)
        live = [f for f in fills if isinstance(f[4], bytes) and inside(f[:4], LIVE_BOX)]   # not home_theme's shapes
        self.assertLessEqual(len(live), P.LIVE_RUNS)
        self.assertEqual(sum(f[2] * f[3] for f in live), 160 * 120 * P.LIVE_SCALE ** 2)     # every pixel, once
        state["snap"] = snap(status="stale", shown="STOP", why="stale")
        p.live_step(1)
        fills.clear()
        p.render(lambda *a: None, lambda *a: fills.append(a), lambda k: home_theme.text(k, "zh"), TP.width_of, TP.COLORS)
        self.assertLessEqual(max(f[4][0] for f in fills if isinstance(f[4], bytes) and inside(f[:4], LIVE_BOX)), 255 // 3)
        flat = bytes(160 * 120)
        self.assertEqual(len(P.picture_runs(flat, 160, 120, 16)), 120)


# ---------------------------------------------------------------- the real worker against a fake HTTP station

def jpeg(seq):
    from PIL import Image
    buf = io.BytesIO()
    image = Image.new("RGB", (320, 240), ((seq * 37) % 256, 90, 140))
    for x in range(0, 320, 40):         # a moving bar: the thumbnail has edges
        image.paste((250, 250, 250), ((x + seq * 4) % 320, 0, (x + seq * 4) % 320 + 8, 240))
    image.save(buf, "JPEG", quality=80)
    return buf.getvalue()


class StarterRefusal(unittest.TestCase):
    """Deck 2026-12-25: a refused start said why on the page only; now once in the journal, per reason in a row."""

    def starter(self, answers):
        class Fake(L.Starter):
            def check(self):
                return answers.pop(0)

            def start(self, *args):
                return None
        return Fake(None, folder=tempfile.gettempdir())

    def test_a_refusal_is_printed_once_per_reason_in_a_row(self):
        L._REFUSED = None
        answers = [("talk", "talk_active"), ("talk", "talk_active"), ("gate", "thermal_hot"),
                   (None, ("launch", "root", "runner")), ("talk", "talk_active")]
        starter, out = self.starter(answers), io.StringIO()
        with unittest.mock.patch("sys.stdout", out):
            said = [starter() for _ in range(5)]
        self.assertEqual(said, ["talk", "talk", "gate", None, "talk"])
        self.assertEqual(out.getvalue().splitlines(), [
            "DECKAI_TINYROVER_LIVE refused word=talk why=talk_active",
            "DECKAI_TINYROVER_LIVE refused word=gate why=thermal_hot",
            "DECKAI_TINYROVER_LIVE refused word=talk why=talk_active"])

    def test_the_reason_is_a_short_journal_word(self):
        self.assertEqual(L.refusal_token("camera_Off line/../x" + "y" * 60), ("camera_off_line____x" + "y" * 60)[:40])
        self.assertEqual(L.refusal_token(""), "none")


class HttpStation:
    """GET /, /state, /image like station.py's loopback console; drop() closes the port, back() opens it again."""

    def __init__(self, period=0.1):
        self.period, self.port, self.bad, self.gets = period, 0, [], 0
        self.seq, self.lock, self.http = 0, threading.Lock(), None
        self.tick()
        self.back()
        self.stop = threading.Event()

        def run():
            while not self.stop.wait(period):
                self.tick()
        threading.Thread(target=run, daemon=True).start()

    def tick(self):
        with self.lock:
            self.seq += 1
            self.pic = jpeg(self.seq)
            self.frame = dict(frame(self.seq, 100_000 + self.seq * 100, pic=self.pic))

    def back(self):
        station = self

        class H(BaseHTTPRequestHandler):
            def reply(self, code, body=b"", headers=()):
                self.send_response(code)
                for k, v in headers:
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                station.gets += 1
                if self.path == "/":
                    return self.reply(200, b"<script>const h={'X-Station':'" + TOKEN.encode() + b"'}</script>")
                if self.headers.get("X-Station") != TOKEN:
                    return self.reply(403)
                with station.lock:
                    fr, pic = dict(station.frame), station.pic
                if self.path == "/state":
                    return self.reply(200, json.dumps({"frame": fr, "camera": "live", "drive": False,
                                                       "camera_rotation": 0}).encode())
                if self.path == "/image":
                    return self.reply(200, pic, [("X-Frame", str(fr["seq"]))])
                station.bad.append("GET " + self.path)
                return self.reply(409)

            def other(self):
                station.bad.append(self.command + " " + self.path)
                self.reply(409)
            do_POST = do_PUT = do_DELETE = do_PATCH = other

            def log_message(self, *_):
                pass

        ThreadingHTTPServer.allow_reuse_address = True
        self.http = ThreadingHTTPServer(("127.0.0.1", self.port), H)
        self.port = self.http.server_port
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def drop(self):
        self.http.shutdown()
        self.http.server_close()

    def close(self):
        self.stop.set()
        self.drop()


@unittest.skipUnless(HOST and REAL_SECONDS, "TINYROVER_HOST and TINYROVER_LIVE_SECONDS (the VM run) not set")
class RealRun(unittest.TestCase):
    def test_real_worker_runs_its_seconds_through_a_drop_with_the_page_reading(self):
        drop_at, drop_for = 40, 12
        station = HttpStation()
        folder = Path(f"/run/user/{os.getuid()}/tinyrover-live-test-{os.getpid()}")
        try:
            L.touch(folder)
            cmd = [sys.executable, "-B", "-s", "-E", str(Path(L.__file__)), "--host", HOST, "--console",
                   f"http://127.0.0.1:{station.port}", "--out-dir", str(folder), "--seconds", str(REAL_SECONDS)]
            env = dict(os.environ, PYTHONPATH=str(Path(L.__file__).parent), TF_CPP_MIN_LOG_LEVEL="2",
                       TF_NUM_INTRAOP_THREADS="2", TF_NUM_INTEROP_THREADS="2", OMP_NUM_THREADS="2")
            started = time.monotonic()
            proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            p = P.LearnPanel("/home", learner=TP.Learner(TP.RESULT), live_read=lambda: L.read(folder),
                             live_start=lambda: "gate", diag_read=lambda: {"shadow": None, "still": None})
            p.show()
            p.act(("diag", None), 0)
            p.act(("live", None), 0)
            marks, dropped, draws, slowest, total, texts, fills = [], False, 0, 0.0, 0.0, [], []
            while proc.poll() is None:
                t = time.monotonic() - started
                if not dropped and t >= drop_at:
                    station.drop()
                    dropped = True
                elif dropped is True and t >= drop_at + drop_for:
                    station.back()
                    dropped = "back"
                L.touch(folder)
                p.live_step(t)
                if p.poll(t):           # drawn as Home draws it: only on a change
                    texts, fills = [], []
                    t0 = time.perf_counter()
                    p.render(lambda x, y, text, *a: texts.append(text), lambda *a: fills.append(a),
                             lambda k: home_theme.text(k, "zh"), TP.width_of, TP.COLORS)
                    took = time.perf_counter() - t0
                    slowest, total, draws = max(slowest, took), total + took, draws + 1
                meta = (p.live or {}).get("meta") or {}
                marks.append((round(t, 1), P.live_marker(p.live), "判断：停止" in texts, meta.get("filter"),
                              meta.get("seq"), sum(isinstance(f[4], bytes) and inside(f[:4], LIVE_BOX) for f in fills)))
                time.sleep(P.LIVE_REFRESH)
            out, err = proc.communicate(timeout=30)
            self.assertEqual(proc.returncode, 0, err.decode()[-2000:])
            summary = json.loads((folder / L.SUMMARY).read_text())
            events = [json.loads(x) for x in (folder / L.EVENTS).read_text().splitlines()]
            phase = lambda a, b: {m[1] for m in marks if a <= m[0] < b}
            share = lambda a, b: round(sum(m[1] == "live" for m in marks if a <= m[0] < b)
                                       / max(1, sum(a <= m[0] < b for m in marks)), 3)
            first = next(m[0] for m in marks if m[1] == "live")      # the worker loads the model first
            report = {"seconds": summary["seconds"], "predictions": summary["predictions"], "stalls": summary["stalls"],
                      "recoveries": summary["recoveries"], "longest_stall_s": summary["longest_stall_s"],
                      "by_raw_top1": summary["by_raw_top1"], "by_filter": summary["by_filter"],
                      "requests": summary["requests"], "action_commands_sent": summary["action_commands_sent"],
                      "model_sha256": summary["model_sha256"][:12], "model_label": summary["model_label"],
                      "page_draws": draws, "slowest_draw_ms": round(slowest * 1000, 1),
                      "mean_draw_ms": round(total * 1000 / max(1, draws), 1), "page_reads": len(marks),
                      "first_live_s": first, "marks_start": sorted(phase(0, first)),
                      "marks_before": sorted(phase(first, drop_at)), "live_share_before": share(first, drop_at),
                      "marks_drop": sorted(phase(drop_at + 2, drop_at + drop_for)),
                      "marks_after": sorted(phase(drop_at + drop_for + 4, REAL_SECONDS - 1)),
                      "live_share_after": share(drop_at + drop_for + 4, REAL_SECONDS - 1),
                      "events": [e["status"] for e in events], "station_bad": station.bad}
            print("LIVE_RECEIPT " + json.dumps(report, sort_keys=True), flush=True)
            Path(os.environ.get("TINYROVER_LIVE_RECEIPT", os.devnull)).write_text(json.dumps(report, sort_keys=True))
            self.assertGreaterEqual(summary["seconds"], REAL_SECONDS)
            self.assertEqual(summary["ended"], "seconds")
            # The station sends 10 frames a second. A shared VM judges fewer (the Deck: about 9.5 a second, the
            # shadow diagnostic's 1142 in 120 s); the floor here is 2 a second outside the drop.
            self.assertGreater(summary["predictions"], 2 * (REAL_SECONDS - drop_for - 15))
            self.assertGreaterEqual(summary["stalls"], 1)
            self.assertEqual(summary["stalls"], summary["recoveries"])
            self.assertEqual(summary["action_commands_sent"], 0)
            self.assertEqual(set(summary["requests"]) - {"GET /", "GET /state", "GET /image"}, set())
            self.assertEqual(station.bad, [])
            self.assertLess(first, 60)
            self.assertLessEqual(set(report["marks_before"]), {"live", "stale"})     # a late frame is marked stale
            self.assertGreaterEqual(report["live_share_before"], 0.8)
            self.assertIn("offline", report["marks_drop"])
            self.assertNotIn("live", report["marks_drop"])
            self.assertLessEqual(set(report["marks_after"]), {"live", "stale"})
            self.assertGreaterEqual(report["live_share_after"], 0.8)
            for _t, mark, stop, why, _seq, _n in marks:       # STOP on the page unless live and filtered through
                if mark != "live" or why:
                    self.assertTrue(stop, (_t, mark, why))
            self.assertTrue(all(n <= P.LIVE_RUNS + 2 for *_r, n in marks))
            self.assertFalse((folder / L.FRAME).exists() and L.read(folder).get("pixels"))  # no picture left behind
        finally:
            station.close()
            for name in (L.FRAME, L.WATCH, L.EVENTS, L.SUMMARY, L.FRAME + ".tmp"):
                try:
                    (folder / name).unlink()
                except OSError:
                    pass
            try:
                folder.rmdir()
            except OSError:
                pass


if __name__ == "__main__":
    unittest.main()
