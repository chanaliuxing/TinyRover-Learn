"""The 小车 page (tinyrover_menu) and its read-only Observe page (tinyrover_observe). Owner requirement 1, 2026-12-24.

Loopback only: a fake HTTP station on 127.0.0.1 and synthetic frames; no rover, no Deck, no picture kept.
"""
import ast
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.abc
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import Mock, patch
from urllib.request import OpenerDirector, HTTPHandler, HTTPDefaultErrorHandler, HTTPErrorProcessor, Request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import home_screen  # noqa: E402
import home_theme  # noqa: E402
import learn_panel as P  # noqa: E402
import tinyrover_live as L  # noqa: E402
import tinyrover_menu as M  # noqa: E402
import tinyrover_observe as O  # noqa: E402
import tinyrover_shadow_diag as D  # noqa: E402
import test_learn_panel as TP  # noqa: E402
import test_tinyrover_live as TL  # noqa: E402

HERE = Path(__file__).resolve().parent
NINE = ["STOP", "F", "B", "L", "R", "FL", "FR", "BL", "BR"]


def say_in(language):
    return lambda key: home_theme.text(key, language)


def drawn(panel, language="zh"):
    out = []
    args = (lambda x, y, text, *a: out.append(text), lambda *a: None, say_in(language), TP.width_of)
    panel.render(*args) if hasattr(panel, "menu") else panel.render(*args, TP.COLORS)     # ModelsPanel has its colours
    return " ".join(out)


def observe_snap(**kw):
    s = TL.snap(**kw)
    s["meta"].update(probs=[0.02, 0.9, 0.01, 0.01, 0.02, 0.01, 0.01, 0.01, 0.01], actions=NINE, frame_age_ms=37.4)
    return s


def observer(snap, start=None, log=None):
    state = {"snap": snap, "awake": []}
    p = O.ObservePanel("/home", read=lambda: state["snap"], start=start or (lambda: None), publish=lambda: None,
                       awake=state["awake"].append, threads=False, mono=lambda: 0.0, log=log or (lambda t: None))
    return p, state


class Blocker(importlib.abc.MetaPathFinder):
    """Fails the test the moment a drive client is imported."""
    NAMES = ("tinyrover_drive_panel", "rover_ble")

    def __init__(self):
        self.tried = []

    def find_spec(self, name, path=None, target=None):
        if name in self.NAMES:
            self.tried.append(name)
            raise ImportError("blocked in the observe test: " + name)
        return None


# ---------------------------------------------------------------- the 小车 page

def models(learner=None):
    """ModelsPanel as test_learn_panel.Hook makes it (wifi_panel needs termios: only its contains())."""
    contains = lambda box, x, y: box[0] <= x < box[0] + box[2] and box[1] <= y < box[1] + box[3]
    with patch.dict(sys.modules, {"wifi_panel": types.SimpleNamespace(contains=contains)}):
        sys.modules.pop("models_panel", None)
        import models_panel
    sys.modules.pop("models_panel", None)
    m = models_panel.ModelsPanel(home="/home", release="", invocation="", launcher="x")
    m.learn.learner = learner or TP.Learner()
    m.view = {"rows": [], "storage": "ssd", "free": 1, "power": True}
    m.next_poll = 99
    m.colors = TP.COLORS
    m.menu.drive_loader = lambda home: (None, "tr_rover_drive_off")
    m.menu.feeder_factory = lambda: Feeder()
    return m


class Feeder:
    """The Drive page's live reader, without a thread."""
    made = []

    def __init__(self):
        self.open, self.live = False, {"meta": {"seq": 7}}
        Feeder.made.append(self)

    def show(self):
        self.open = True

    def leave(self):
        self.open = False


def tap(m, box):
    """As pinned Home 435d's touch path does it: the action under the release must equal the one under the press."""
    x, y = box[0] + 5, box[1] + 5
    action = m.hit(x, y)
    if action and action == m.hit(x + 1, y + 1):
        return m.act(action, local=True)
    return None


class Entry(unittest.TestCase):
    def test_the_entry_is_there_without_pairing_and_the_ssd_button_keeps_its_place(self):
        m = models()
        self.assertFalse(m.pair_ready)
        self.assertEqual(m.hit(P.ENTRY[0] + 5, P.ENTRY[1] + 5), ("rover", ("open", None)))
        self.assertIn("小车", drawn(m))
        m.view = dict(m.view, storage="sd", ssd_candidate="0" * 8 + "-0000-0000-0000-" + "0" * 12)
        self.assertEqual(m.hit(P.ENTRY[0] + 5, P.ENTRY[1] + 5)[0], "ssd")
        self.assertIn(home_theme.text("tr_rover_needs_ssd", "zh"), drawn(m))     # the reason, not a silent gap

    def test_a_remote_tap_opens_nothing(self):
        m = models()
        m.act(("rover", ("open", None)), local=False)
        self.assertFalse(m.menu.open)

    def test_three_tiles_whatever_the_recorder_is_doing(self):
        for view, busy, listing in ((TP.RECORD, None, None), (dict(TP.RECORD, open=False), "record", None),
                                    (TP.RESULT, None, 0), (TP.RESULT, "diag", None), ({"phase": "loading"}, None, None)):
            learner = TP.Learner(view)
            learner.busy = busy
            m = models(learner)
            m.learn.list = listing
            tap(m, P.ENTRY)
            self.assertTrue(m.menu.open)
            goes = [a[1][1] for _b, a in m.controls() if a[0] == "rover" and a[1][0] == "go"]
            self.assertEqual(goes, ["drive", "observe", "learn"], (view.get("phase"), busy, listing))
            text = drawn(m)
            for word in ("驾驶", "观察", "学习", "驾驶未启用"):
                self.assertIn(word, text)
            if view.get("open") and not busy:
                self.assertIn(home_theme.text("tr_rover_learn_open", "zh"), text)

    def test_tiles_fit_and_are_big_enough(self):
        x0, y0, w0, h0 = P.PAGE
        for name, (x, y, w, h) in M.TILES.items():
            self.assertTrue(x0 <= x and y0 <= y and x + w <= x0 + w0 and y + h <= y0 + h0, name)
            self.assertGreaterEqual(min(w, h), home_theme.MIN_HIT)
        boxes = list(M.TILES.values())
        for i, a in enumerate(boxes):
            for b in boxes[i + 1:]:
                self.assertTrue(a[0] + a[2] <= b[0] or b[0] + b[2] <= a[0])
        for language in ("zh", "en", "fr", "es"):
            m = models(TP.Learner(TP.RECORD))
            m.menu.show()
            m.menu.note = ("tr_rover_drive_off", None)
            rows = []

            def put(x, y, text, size, color, limit=30):
                self.assertNotIn("{}", text)
                self.assertLessEqual(len(text), limit, text)
                self.assertLessEqual(x + TP.width_of(text, size), x0 + w0 + 4, (language, text))
                self.assertLessEqual(y + size, y0 + h0, (language, text))
                rows.append(text)
            m.render(put, lambda *a: None, say_in(language), TP.width_of)
            self.assertTrue(rows)

    def test_only_characters_of_the_installed_fonts(self):
        ui = set(range(32, 127)) | {ord("…")} | set(range(0xC0, 0x100)) | set(map(ord, "¡¿«»’ŒœŸ·"))
        for table in (M.STRINGS, O.STRINGS):
            for key, entry in table.items():
                self.assertEqual(set(entry), {"zh", "en", "fr", "es"}, key)
                for language, value in entry.items():
                    for ch in value:
                        if language == "zh" and ord(ch) not in ui:
                            ch.encode("gb2312")
                        elif language != "zh":
                            self.assertIn(ord(ch), ui, (key, language, ch))


class Learn(unittest.TestCase):
    def test_learn_is_the_old_page_with_its_old_tap_labels_and_back_returns_here(self):
        m = models(TP.Learner(TP.RECORD))
        tap(m, P.ENTRY)
        tap(m, M.TILES["learn"])
        self.assertTrue(m.learn.open)
        m.learn.learner.enter.assert_called_once()
        cell = P.cells()[1][0]
        self.assertEqual(m.hit(cell[0] + 9, cell[1] + 9), ("learn", ("record", "F")))
        tap(m, cell)
        self.assertEqual(m.learn.learner.asked, [("record", "F")])
        tap(m, P.CLOSE)                              # Back from Learn: the 小车 page again
        self.assertFalse(m.learn.open)
        self.assertTrue(m.menu.open)
        tap(m, M.CLOSE)                              # Back again: Settings -> Models
        self.assertFalse(m.menu.open)
        self.assertEqual(m.hit(P.ENTRY[0] + 5, P.ENTRY[1] + 5), ("rover", ("open", None)))

    def test_leaving_models_closes_every_page(self):
        m = models(TP.Learner(TP.RECORD))
        tap(m, P.ENTRY)
        tap(m, M.TILES["learn"])
        m.leave()
        self.assertFalse(m.learn.open or m.menu.open)


class Drive(unittest.TestCase):
    def test_a_missing_drive_module_says_so_and_nothing_breaks(self):
        with patch.dict(sys.modules, {"tinyrover_drive_panel": None}):     # import fails
            module, why = M.load_drive("/home")
        self.assertEqual((module, why), (None, "tr_rover_drive_off"))
        m = models()
        m.menu.drive_loader = M.load_drive
        with patch.dict(sys.modules, {"tinyrover_drive_panel": None}):
            tap(m, P.ENTRY)
            tap(m, M.TILES["drive"])
        self.assertTrue(m.menu.open)
        self.assertIsNone(m.menu.page())
        self.assertIn("驾驶未启用", drawn(m))

    @staticmethod
    def fake_drive(enabled, calls):
        """tinyrover_drive_panel's Home interface (docs/tinyrover-drive-interface.md): open, poll, draw, controls,
        handle_input, close, available."""
        class DrivePanel:
            def __init__(self, home, talk_busy=None, preview=None):
                calls.append(("open", talk_busy is not None, preview()))
                self.shown = None

            def poll(self, now):
                calls.append("poll")
                return False

            def controls(self):
                return (((80, 300, 200, 64), ("drive", "F")), (P.CLOSE, ("drive", "close")))

            def handle_input(self, event):
                calls.append(("input", event))
                return True

            def close(self, reason="exit"):
                calls.append(("close", reason))

            def draw(self, *a):
                calls.append("draw")
        module = types.ModuleType("tinyrover_drive_panel")
        module.open = lambda home, **kw: DrivePanel(home, **kw)
        module.available = lambda: (True, None) if enabled else (False, "manual_drive_off")
        return module

    def test_the_drive_page_opens_only_on_its_tap_and_closes_with_stop(self):
        calls = []
        m = models()
        m.menu.drive_loader = M.load_drive
        with patch.dict(sys.modules, {"tinyrover_drive_panel": self.fake_drive(True, calls)}):
            tap(m, P.ENTRY)
            self.assertEqual(calls, [])                 # the 小车 page imports it, nothing more: no sender
            self.assertNotIn("驾驶未启用", drawn(m))
            tap(m, M.TILES["drive"])
            self.assertEqual(m.menu.page(), "drive")
            m.poll(1.0)
            tap(m, (80, 300, 200, 64))                  # a tap after the release moves nothing
            drawn(m)
            tap(m, P.CLOSE)
        self.assertEqual(calls, [("open", True, {"meta": {"seq": 7}}), "poll", "draw", ("close", "exit")])
        self.assertTrue(m.menu.open)
        self.assertIsNone(m.menu.page())
        self.assertFalse(Feeder.made[-1].open)          # the live reader behind the preview ends with the page
        self.assertIsNone(m.menu.feeder)

    def test_leaving_models_on_the_drive_page_closes_it(self):
        calls = []
        m = models()
        m.menu.drive_loader = M.load_drive
        with patch.dict(sys.modules, {"tinyrover_drive_panel": self.fake_drive(True, calls)}):
            tap(m, P.ENTRY)
            tap(m, M.TILES["drive"])
            m.leave()
        self.assertEqual(calls[-1], ("close", "exit"))
        self.assertFalse(m.menu.open)

    def test_a_default_build_says_drive_is_off_and_its_page_explains(self):
        calls = []
        m = models()
        m.menu.drive_loader = M.load_drive
        with patch.dict(sys.modules, {"tinyrover_drive_panel": self.fake_drive(False, calls)}):
            tap(m, P.ENTRY)
            self.assertIn("驾驶未启用", drawn(m))
            tap(m, M.TILES["drive"])
        self.assertEqual(m.menu.page(), "drive")

    def test_a_drive_page_that_fails_is_closed_with_its_reason(self):
        calls = []
        module = self.fake_drive(True, calls)
        m = models()
        m.menu.drive_loader = M.load_drive
        with patch.dict(sys.modules, {"tinyrover_drive_panel": module}):
            tap(m, P.ENTRY)
            tap(m, M.TILES["drive"])
        m.menu.drive.draw = Mock(side_effect=RuntimeError("boom"))
        drawn(m)
        self.assertIsNone(m.menu.drive)
        self.assertEqual(calls[-1], ("close", "error"))
        self.assertIn("RuntimeError", drawn(m))


# ---------------------------------------------------------------- Observe

class ObservePage(unittest.TestCase):
    def test_opens_the_live_camera_at_once_from_the_rover_page(self):
        m = models(TP.Learner(TP.RECORD))     # a recording left unfinished
        m.menu.observe, state = observer(observe_snap())
        tap(m, P.ENTRY)
        tap(m, M.TILES["observe"])
        self.assertEqual(m.menu.page(), "observe")
        self.assertIn("meta", m.menu.observe.live)          # read in the same tap: the camera is there at once
        self.assertEqual([a for _b, a in m.controls()], [("rover", ("observe", ("close", None)))])
        tap(m, P.CLOSE)
        self.assertIsNone(m.menu.page())
        self.assertTrue(m.menu.open)
        self.assertEqual(state["awake"], [True, False])

    def test_one_frame_its_judgement_raw_confidence_age_and_model(self):
        p, _ = observer(observe_snap())
        p.show()
        text = drawn(p)
        for part in ("判断：前进", "【实时】", "模型原始首选：前进 · 置信 90.0%", "各类置信：停止 2.0% · 前进 90.0% · 后退 1.0%",
                     "左转 1.0% · 右转 2.0% · 前进左转 1.0%", "帧号 76543 · 第 812 帧 · 会话 3074737027",
                     "帧龄 37 毫秒 · 记录 0 秒前", "画面校验通过", "【诊断权重 / 非实车模型】权重 6e976488e1d2"):
            self.assertIn(part, text)
        self.assertNotIn("不是同一帧", text)
        approved = observe_snap(model_kind="approved", model_job="ab" * 32, model_sha256="cd" * 32,
                                model_data_sha256="ef" * 32, model_labels=54, model_review_seq=3,
                                model_operation="approve")
        p, _ = observer(approved)
        p.show()
        self.assertIn("【已批准模型】任务 abababababab · 权重 cdcdcdcdcdcd", drawn(p))
        bad = observe_snap()
        bad["meta"]["picture"] = dict(bad["meta"]["picture"], seq=76542)
        p, _ = observer(bad)
        p.show()
        self.assertIn("画面和判断不是同一帧", drawn(p))

    def test_old_or_stale_records_never_show_a_move(self):
        for snap in (observe_snap(age=9), observe_snap(status="stale", shown="STOP", why="stale")):
            p, _ = observer(snap)
            p.show()
            self.assertIn("判断：停止", drawn(p))
            self.assertNotIn("判断：前进", drawn(p))

    def test_refusals_and_errors_are_on_screen_and_in_the_log(self):
        lines = []
        L._REFUSED = ("gate", "steamos_home_not_mounted")
        p, state = observer({"missing": True}, start=lambda: "gate", log=lines.append)
        p.show()
        self.assertEqual(p.why, ("gate", "steamos_home_not_mounted"))
        self.assertIn("实时程序没有启动：现在不能读画面 · steamos_home_not_mounted", drawn(p))
        for word in O.WORDS:
            p.why = (word, None)
            self.assertNotIn("{}", drawn(p))

        def broken():
            raise OSError("gone")
        p.read = broken
        p.step(20.0)
        p.step(40.0)
        self.assertIn("出错：read:OSError", drawn(p))
        self.assertEqual([x for x in lines if "error=" in x], ["DECKAI_TINYROVER_OBSERVE error=read:OSError"])
        self.assertEqual(lines[0], "DECKAI_TINYROVER_OBSERVE open")
        p.read = lambda: state["snap"]
        p.step(41.0)
        self.assertIsNone(p.error)

    def test_fits_in_every_language(self):
        x0, y0, w0, h0 = P.PAGE
        for language in ("zh", "en", "fr", "es"):
            for snap in (observe_snap(), observe_snap(shown="STOP", why="low_conf", conf=0.11), {"missing": True},
                         observe_snap(raw="BR", shown="BR", conf=0.999, seq=99999999, n=99999999, session=9999999999,
                                      stalls=9999, recoveries=9999, frame_age_ms=279.9)):
                p, _ = observer(snap, start=lambda: "gate")
                p.show()
                p.why, p.error = ("diag_unsafe", "remote_drive_unproven"), "start:PermissionError"

                def put(x, y, text, size, color, limit=30):
                    self.assertNotIn("{}", text)
                    self.assertLessEqual(len(text), limit, text)
                    self.assertLessEqual(x + TP.width_of(text, size), x0 + w0 + 4, (language, text))
                    self.assertLessEqual(y + size, y0 + h0, (language, text))
                p.render(put, lambda *a: None, say_in(language), TP.width_of, TP.COLORS)


class Awake(unittest.TestCase):
    """home_screen: no idle blank while the Observe page is open; the normal blank after it closes."""

    def control(self):
        clock = {"t": 1000.0}
        blanker = Mock()
        blanker.set.return_value = "bl"
        with tempfile.TemporaryDirectory() as tmp:
            c = home_screen.Control(blanker, tmp, lambda line: None, ac=lambda: True, clock=lambda: clock["t"])
        c.runtime = Path("/nonexistent-runtime")
        return c, clock

    def test_held_while_open_then_normal(self):
        self.addCleanup(home_screen.AWAKE.clear)
        c, clock = self.control()
        if True:
            p = O.ObservePanel("/home", read=lambda: observe_snap(), start=lambda: None, publish=lambda: None,
                               threads=False, log=lambda t: None, mono=lambda: clock["t"])
            p.show()
            for _ in range(int(home_screen.IDLE_AC * 3 / 5)):        # 15 minutes, the page polled every 5 s
                clock["t"] += 5
                p.poll(clock["t"])
                c.tick(clock["t"])
            self.assertTrue(c.screen.lit)
            p.act(("close", None), clock["t"])
            self.assertEqual(home_screen.AWAKE, {})
            clock["t"] += home_screen.IDLE_AC - 1
            c.tick(clock["t"])
            self.assertTrue(c.screen.lit)
            clock["t"] += 2
            c.tick(clock["t"])
            self.assertFalse(c.screen.lit)

    def test_a_page_that_is_no_longer_polled_lets_go_by_itself(self):
        self.addCleanup(home_screen.AWAKE.clear)
        c, clock = self.control()
        home_screen.keep_awake(O.AWAKE_NAME, clock["t"] + O.AWAKE_HOLD)
        clock["t"] += O.AWAKE_HOLD + home_screen.IDLE_AC + 1
        c.tick(clock["t"])
        self.assertFalse(c.screen.lit)


# ---------------------------------------------------------------- read only: zero commands

class CountingStation:
    """The station's loopback console: GET /, /state, /image; every request of any other method is counted."""

    def __init__(self):
        self.methods, self.lock, self.seq = [], threading.Lock(), 0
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
                with station.lock:
                    station.methods.append("GET " + self.path)
                seq = int(time.monotonic() * 10)          # a new frame every 0.1 s
                pic = b"synthetic:%d" % seq
                if self.path == "/state":
                    fr = TL.frame(seq, 100_000 + seq * 100, pic=pic)
                    return self.reply(200, json.dumps({"frame": fr, "camera": "live", "drive": False,
                                                       "camera_rotation": 0}).encode())
                if self.path == "/image":
                    return self.reply(200, pic, [("X-Frame", str(seq))])
                return self.reply(200, b"ok")

            def other(self):
                with station.lock:
                    station.methods.append(self.command + " " + self.path)
                self.reply(409)
            do_POST = do_PUT = do_DELETE = do_PATCH = other

            def log_message(self, *_):
                pass
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self):
        self.http.shutdown()
        self.http.server_close()

    def commands(self):
        with self.lock:
            return [m for m in self.methods if not m.startswith("GET ")]


class FakeShadow:
    """donkey_shadow's Console, as small as the guard needs: get(path), state(), image(), an opener."""

    class Console:
        def __init__(self, url):
            self.url = url
            self.opener = OpenerDirector()
            for h in (HTTPHandler, HTTPDefaultErrorHandler, HTTPErrorProcessor):
                self.opener.add_handler(h())

        def get(self, path):
            with self.opener.open(Request(self.url + path), timeout=3) as r:
                return dict(r.headers.items()), r.read()

        def state(self):
            return json.loads(self.get("/state")[1])

        def image(self):
            headers, body = self.get("/image")
            return int(headers["X-Frame"]), body


class ReadOnly(unittest.TestCase):
    FORBIDDEN = {"tinyrover_drive_panel", "rover_ble", "tinyrover_learn", "tinyrover_menu", "models_panel",
                 "tinyrover_pipeline"}

    def test_the_observe_module_holds_no_drive_client(self):
        """Structural: what tinyrover_observe imports, and that no POST, no drive word and no recorder exists in it."""
        tree = ast.parse((HERE / "tinyrover_observe.py").read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                imported.add(node.module.split(".")[0])
        self.assertEqual(imported & self.FORBIDDEN, set())
        self.assertLessEqual(imported, {"pathlib", "subprocess", "threading", "time", "home_theme", "learn_panel",
                                        "tinyrover_live", "tinyrover_station", "tinyrover_service", "home_screen"})
        names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | \
                {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        for word in ("post", "console_post", "ask", "ask_station", "Learner", "drive", "send", "urlopen",
                     "console_open", "Request"):
            self.assertNotIn(word, names)
        strings = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
        self.assertFalse([s for s in strings if s in ("POST", "PUT") or "/input" in s or "/drive" in s])
        # learn_panel, which it reads strings and drawing helpers from, imports no station client at its top
        top = ast.parse((HERE / "learn_panel.py").read_text(encoding="utf-8")).body
        mods = {a.name for n in top if isinstance(n, ast.Import) for a in n.names}
        self.assertEqual(mods & self.FORBIDDEN, set())

    def test_the_link_gets_three_paths_and_has_no_post(self):
        station = types.SimpleNamespace(console_get=Mock(return_value=({}, b"{}")), _READY={})
        link = O.ReadOnlyLink("/home", station=station, store=lambda: Path("/s"))
        for name in ("post", "ask", "ask_station", "send"):
            self.assertFalse(hasattr(link, name), name)
        for path in O.READS:
            link.get(path, "t")
        for path in ("/input?a=F", "/input?a=FINISH&next_split=bench&next_group=x", "/drive", "/stop", "/state?x"):
            with self.assertRaises(PermissionError):
                link.get(path, "t")
        self.assertEqual([c.args[0] for c in station.console_get.call_args_list], list(O.READS))

    def test_zero_commands_from_open_to_close(self):
        """The whole Observe path against a loopback station: the page with its Starter (gates, the unit), the
        worker with its guarded console judging live frames, the page reading them, every tap, then close. The
        station sees GETs only; a drive client is never imported; the recorder's POST is never called."""
        import tinyrover_shadow_order as SO
        import tinyrover_station as S
        import tinyrover_learn
        station = CountingStation()
        self.addCleanup(station.close)
        blocker = Blocker()
        sys.meta_path.insert(0, blocker)
        self.addCleanup(sys.meta_path.remove, blocker)
        never = Mock(side_effect=AssertionError("a recorder POST from Observe"))
        runs = []
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(sys.modules), \
                patch.object(S, "CONSOLE", station.url), patch.object(S, "runtime_gate", lambda home, root: None), \
                patch.object(tinyrover_learn, "console_post", never), \
                patch.object(SO.S, "runtime", lambda root, env: ("/usr/bin/python3", "/host")), \
                patch.dict(S._READY, {"launch": (str(Path(tmp) / "app.pyz"), "r1")}):
            for name in Blocker.NAMES:
                sys.modules.pop(name, None)         # so that any import of them reaches the blocker
            root, folder = Path(tmp) / "store", Path(tmp) / "live"
            (root / "state").mkdir(parents=True)
            (root / "state" / "ui-token").write_text(TL.TOKEN)
            (root / "state" / "station.json").write_text(json.dumps({"argv": ["station.py", "--no-remote-drive"]}))
            (root / "state" / "env.json").write_text("{}")
            import zipfile
            with zipfile.ZipFile(Path(tmp) / "app.pyz", "w") as z:
                z.writestr(SO.FOLDER + "tinyrover_shadow_diag.py", "# stub\n")
                z.writestr("tinyrover_live.py", "# stub\n")
            link = O.ReadOnlyLink(tmp, store=lambda: root, run=lambda cmd, **kw: runs.append(cmd) or Mock(returncode=0))
            write = L.write_atomic

            def write_retry(path, data):        # Windows only: a reader holding the file makes os.replace fail
                for _ in range(50):
                    try:
                        return write(path, data)
                    except PermissionError:
                        time.sleep(0.01)
                return write(path, data)
            with patch.object(L, "live_dir", lambda: folder), patch.object(L, "write_atomic", write_retry):
                page = O.ObservePanel(tmp, link=link, publish=lambda: L.publish(root, folder), threads=False,
                                      log=lambda t: None, awake=lambda on: None)
                page.show()                         # no record yet: the Starter goes through the gates and starts
                self.assertIsNone(page.why, page.error)
                self.assertEqual(len(runs), 1)
                argv = [str(x) for x in runs[0]]
                self.assertEqual(argv[:2], ["/usr/bin/systemd-run", "--user"])
                self.assertIn("--console", argv)
                # the worker it starts, here in-process: the guarded console, live frames from the loopback station
                counts = {}
                console = D.guarded_console(FakeShadow, station.url, counts)
                worker = L.Worker(folder, console, TL.predict, "6e976488e1d2" + "0" * 52, policy=TL.stub_policy(),
                                  confidence=0.80, fresh_ns=2_000_000_000, digest=lambda b: hashlib.sha256(b).hexdigest(),
                                  thumb=lambda jpeg, rotation: bytes(160 * 120), watch=False)
                done = threading.Event()

                def work():
                    try:
                        worker.run(3)
                    finally:
                        done.set()
                threading.Thread(target=work, daemon=True).start()
                seen, deadline = set(), time.monotonic() + 30
                while not done.is_set() and time.monotonic() < deadline:
                    page.step(time.monotonic())
                    page.poll(time.monotonic())
                    for _box, t in page.controls():
                        if t[0] != "close":
                            page.act(t, 0)
                    meta = (page.live or {}).get("meta") or {}
                    if meta.get("probs"):
                        seen.add(meta["seq"])
                        self.assertEqual(len(meta["probs"]), 9)
                        self.assertEqual(meta["actions"], NINE)
                        self.assertEqual(max(meta["probs"]), meta["conf"])
                        drawn(page)
                    time.sleep(0.05)
                page.act(("close", None), 1)
                self.assertFalse(page.open)
                for refused in ("/input?a=STOP", "/drive"):        # the guard itself, asked directly
                    with self.assertRaises(PermissionError):
                        console.get(refused)
            self.assertGreater(len(seen), 3)
            self.assertEqual(station.commands(), [])
            self.assertEqual({k for k in counts if not k.startswith("GET ")}, {"refused"})
            self.assertEqual(sum(n for k, n in counts.items() if not k.startswith("GET ") and k != "refused"), 0)
            self.assertGreater(len(station.methods), 10)
            never.assert_not_called()
            self.assertEqual(blocker.tried, [])

    def test_the_worker_record_carries_the_probabilities_of_its_own_frame(self):
        clock = TL.Clock()
        with tempfile.TemporaryDirectory() as tmp:
            got = []

            def sample():
                r = L.read(tmp, wall=clock.wall)
                if "meta" in r and r["meta"].get("probs"):
                    got.append(r["meta"])
            w = TL.worker(tmp, clock, TL.FakeConsole(clock, sample), watch=False)
            w.run(20)
        self.assertTrue(got)
        for m in got:
            n = m["seq"]
            self.assertEqual(m["probs"], [round(x, 4) for x in TL.predict(b"synthetic:%d" % n)])    # the same frame
            self.assertEqual(m["picture"]["seq"], n)
            self.assertIsNotNone(m["frame_age_ms"])


if __name__ == "__main__":
    unittest.main()
