"""learn_panel: four languages in the installed fonts, big buttons, local taps only, two taps to approve."""
import itertools
from pathlib import Path
import re
import sys
import types
import unittest
from unittest.mock import Mock, patch

import home_theme
import learn_panel as P

JOB, OLD = "a" * 64, "b" * 64
COLORS = {k: k for k in ("soft", "card", "ink", "muted", "accent", "on_accent", "green", "red")}
SPACE = {"use": {"accepted": [36, 80_000_000], "bench": [9, 480_000_000], "repeat": [2, 3_000_000], "shadow": [1, 9_000_000],
                 "models": [2, 14_000_000]}, "passes": 120}
BASE = {"space": SPACE, "free": 90_000_000_000, "undo": True, "review": None}
RECORD = dict(BASE, phase="record", number=1, slot=0, slots=4, kind="train", open=True, done=["F"], link="ok", blocked={})
RESULT = dict(BASE, phase="result", undo=False, ready=JOB, shadow={"state": "none"},
              last={"job": JOB, "decision": "improved", "missed": 0, "old": {"now": 9, "n": 27, "best": 8},
                    "new": {"now": 20, "n": 27, "best": 9}})


def width_of(text, size):
    return sum(size if ord(ch) > 0x2FF and ch != "…" else 0.62 * size for ch in text)


def views():
    """Every view the learner can publish, with a clip, a finished command and a second tap where they can occur."""
    whys = [k[10:] for k in P.STRINGS if k.startswith("learn_why_")]
    yield {"phase": "loading"}, None, None, None
    yield {"phase": "unavailable", "why": "steamos_home_mount_unsafe"}, None, None, None
    for slot, kind, number, warn in ((0, "train", 1, 0), (3, "eval", 1, 4_100_000_000), (1, "train", 2, 5_100_000_000)):
        space = dict(SPACE, use=dict(SPACE["use"], accepted=[99, warn or 5]))
        yield dict(RECORD, open=False, slot=slot, kind=kind, number=number, space=space), None, (False, None, "full"), None
    for stage, action in itertools.product(("ready", "push", "save"), ("STOP", "FL")):
        yield RECORD, {"action": action, "stage": stage, "until": 3}, None, None
    for why in whys:
        yield dict(RECORD, link=why, done=[]), None, None, None
        yield dict(RECORD, blocked={"F": why, "B": why}), None, (False, "BL", why), None
    yield dict(RECORD, space={}), None, (True, "FL", "saved"), None
    for why in ("undo", "power", "talk", "waiting", "refused", "running"):
        yield dict(BASE, phase="training", why=why), None, (True, "STOP", "saved"), None
    for decision in ("improved", "tie_only", "no_improvement"):
        yield dict(RESULT, last=dict(RESULT["last"], decision=decision), ready=None, review=OLD), None, None, None
    for state in ({"state": "none"}, {"state": "running", "left": 88}, {"state": "unclean"},
                  {"state": "clean", "predictions": 812, "p95": 45.9, "age": 107.3}):
        yield dict(RESULT, shadow=state), None, (True, None, "undone"), ("approve", JOB)
    yield dict(RESULT, review=JOB), None, (True, None, "approved"), ("rollback", JOB)
    heavy = dict(SPACE, use=dict(SPACE["use"], accepted=[900, 5_000_000_000], models=[99, 900_000_000]))
    yield dict(RESULT, space=heavy), None, None, None


PLACES = [{"pass": 1 + i // 4, "slot": i % 4, "kind": "eval" if i in (2, 3) else "train", "at": 1_800_000_000 + i * 86400,
           "clips": 9, "size": 12_000_000, "used": i < 4, "going": i == 5} for i in range(9)]


class Learner:
    def __init__(self, view=RECORD):
        self.view, self.clip, self.busy, self.last, self.asked = view, None, None, None, []
        self.enter, self.leave, self.want_places = Mock(), Mock(), False

    def ask(self, *args):
        self.asked.append(args)
        return True


def panel(view=RECORD):
    p = P.LearnPanel("/home", learner=Learner(view), mono=lambda: 0.0)
    p.show()
    return p


class Texts(unittest.TestCase):
    def test_four_languages_with_the_same_places_to_fill(self):
        for key, text in P.STRINGS.items():
            self.assertEqual(set(text), {"zh", "en", "fr", "es"}, key)
            self.assertEqual(len({v.count("{}") for v in text.values()}), 1, key)
            self.assertIs(home_theme.STRINGS[key], text)

    def test_only_characters_of_the_installed_fonts(self):
        ui = set(range(32, 127)) | {ord("…")} | set(range(0xC0, 0x100)) | set(map(ord, "¡¿«»’ŒœŸ·"))  # coverage_font.UI_POINTS
        for key, text in P.STRINGS.items():
            for language, value in text.items():
                for ch in value:
                    if language == "zh" and ord(ch) not in ui:
                        ch.encode("gb2312")         # every caption size holds GB2312
                    elif language != "zh":
                        self.assertIn(ord(ch), ui, (key, language, ch))
        source = Path(P.__file__).read_text(encoding="utf-8")
        self.assertNotRegex(source.lower().split("strings = {")[1].split("\n}")[0], r"\bdriv|驾驶|conduc|\bmanej")

    def test_every_reason_has_a_sentence(self):
        import inspect
        import tinyrover_learn
        import tinyrover_ready
        words = set(re.findall(r'Repeat\("(\w+)"', inspect.getsource(tinyrover_learn)))
        words |= {f"{n}_{w}" for n in ("front", "rear") for w in ("silent", "no_echo", "close")}
        words |= {"sonar_close", "stale", "imu_lost", "impact", "tilt", "frame_gap", "link_lost", "car_button"}
        self.assertIn("sonar_close", inspect.getsource(tinyrover_ready))
        for word in words - {"busy", "gate", "failed"}:     # those three read as "try again"
            self.assertIn("learn_why_" + P.SAME.get(word, word), P.STRINGS)


class Page(unittest.TestCase):
    def test_every_view_fits_in_every_language(self):
        x0, y0, w0, h0 = P.PAGE
        for language in ("zh", "en", "fr", "es"):
            say = lambda key: home_theme.text(key, language)
            for view, clip, last, armed in views():
                p = panel(view)
                p.learner.clip, p.learner.last = clip, last
                p.learner.busy = "record" if clip else None
                p.armed = armed and (*armed, 9)
                texts, rows = [], []

                def put(x, y, text, size, color, limit=30):
                    texts.append(text)
                    self.assertNotIn("{}", text)
                    self.assertLessEqual(len(text), limit, text)
                    self.assertIn(color, COLORS)
                    end = 1216 if y < y0 or x >= P.SIDE_X else x0 + w0
                    self.assertLessEqual(x + width_of(text, size), end + 4, (language, view["phase"], text))
                    self.assertLessEqual(y + size, y0 + h0, text)
                    rows.append((x, y, x + width_of(text, size), y + size, text))
                for shown in (None, 0, P.ROWS) if view["phase"] in ("training", "result") else (None,):
                    rows.clear()
                    p.list = shown
                    p.learner.view = dict(view, places=PLACES) if shown is not None else view
                    p.render(put, lambda *a: None, say, width_of, COLORS)
                    self.check(rows, p, language)

    def check(self, rows, p, language):
        view = p.learner.view
        for a, b in itertools.combinations(rows, 2):
            if a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]:
                self.fail((language, view["phase"], a, b))
        boxes = [box for box, _action in p.controls()]
        for (ax, ay, aw, ah), (bx, by, bw, bh) in itertools.combinations(boxes, 2):
            self.assertFalse(ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah)

    def test_nine_large_direction_buttons(self):
        p = panel()
        grid = {tap[1][1]: box for box, tap in p.controls() if tap[1][0] == "record"}
        self.assertEqual(set(grid), {"STOP", "F", "B", "L", "R", "FL", "FR", "BL", "BR"})
        self.assertTrue(all(w >= 240 and h >= 140 for _x, _y, w, h in grid.values()))
        self.assertLess(grid["F"][1], grid["STOP"][1])
        self.assertLess(grid["L"][0], grid["R"][0])
        for view, commands in ((dict(RECORD, link="link"), {"undo"}), (dict(RECORD, open=False), {"begin", "undo"}),
                               (dict(BASE, phase="training", why="running", undo=False), set()),
                               (RESULT, {"shadow", "again"}), (dict(RESULT, shadow={"state": "running"}), set()),
                               (dict(RESULT, shadow={"state": "clean"}), {"approve", "again"}),
                               (dict(RESULT, shadow={"state": "clean"}, review=JOB), {"rollback", "again"}),
                               (dict(RESULT, ready=None), {"again"})):
            with self.subTest(view=view):
                self.assertEqual({tap[1][0] for _b, tap in panel(view).controls()} - {"close", "list", "diag"}, commands)
        busy = panel()
        busy.learner.busy = "record"
        self.assertEqual([tap[1][0] for _b, tap in busy.controls()], ["close"])

    def test_the_list_of_places_deletes_practice_only_with_two_local_taps(self):
        p = panel(dict(RESULT, places=PLACES))
        self.assertIn(("learn", ("list", None)), [tap for _b, tap in p.controls()])
        self.assertNotIn(("learn", ("list", None)), [tap for _b, tap in panel().controls()])     # not while recording a place
        p.act(("list", None), 1)
        self.assertTrue(p.learner.want_places)
        taps = [tap[1] for _b, tap in p.controls()]
        self.assertEqual([t[1] for t in taps if t[0] == "delete"], [(1, 0), (1, 1), (2, 0), (2, 2)])  # no test place, none going
        self.assertIn(("more", None), taps)
        p.act(("delete", (1, 0)), 2)
        p.act(("delete", (1, 1)), 3)        # another place: arms that one
        p.act(("delete", (1, 1)), 4, local=False)
        self.assertEqual(p.learner.asked, [])
        p.act(("delete", (1, 1)), 5), p.act(("delete", (1, 1)), 6)
        self.assertEqual(p.learner.asked, [("delete", (1, 1))])
        p.act(("more", None), 7)
        self.assertEqual([t[1][1] for _b, t in p.controls() if t[1][0] == "delete"], [(2, 3), (3, 0)])
        p.act(("more", None), 8)
        self.assertEqual(p.list, 0)
        p.act(("close", None), 9)
        self.assertTrue(p.open)             # back to the page first
        self.assertFalse(p.learner.want_places)
        p.act(("close", None), 10)
        self.assertFalse(p.open)

    def test_the_page_warns_about_clips_and_models(self):
        say = lambda key: home_theme.text(key, "zh")
        rows = lambda **use: P.LearnPanel.space(say, dict(RESULT, space=dict(SPACE, use=dict(SPACE["use"], **use))))
        red = lambda found: [text for text, tone in found if tone == "red"]
        self.assertEqual(red(rows()), [])
        self.assertEqual(red(rows(accepted=[9, 4_000_000_000], models=[9, 799_000_000])), [say("learn_space_warn")])
        self.assertEqual(red(rows(models=[9, 800_000_000])), [say("learn_space_models")])

    def test_one_tap_records_and_two_approve(self):
        p = panel()
        self.assertTrue(p.act(("record", "F"), 10))
        self.assertEqual(p.learner.asked, [("record", "F")])
        for command, view in (("approve", dict(RESULT, shadow={"state": "clean"})), ("rollback", dict(RESULT, review=JOB))):
            p = panel(view)
            p.act((command, JOB), 10)
            self.assertEqual(p.learner.asked, [])
            p.act((command, JOB), 20)               # too late: arms again
            self.assertEqual(p.learner.asked, [])
            p.act((command, JOB), 21)
            self.assertEqual(p.learner.asked, [(command, JOB)])
        p = panel(RESULT)
        p.act(("approve", JOB), 10)
        p.act(("approve", OLD), 11)                 # the version on screen changed in between
        self.assertEqual(p.learner.asked, [])

    def test_a_remote_input_does_nothing(self):
        for view, tap in ((RECORD, ("record", "F")), (RECORD, ("undo", None)), (RESULT, ("shadow", None)), (RESULT, ("again", None))):
            p = panel(view)
            p.act(tap, 10, local=False)
            p.act(tap, 11, local=False)
            self.assertEqual(p.learner.asked, [])
        p = panel(dict(RESULT, shadow={"state": "clean"}))
        p.act(("approve", JOB), 10)
        p.act(("approve", JOB), 11, local=False)
        p.act(("approve", JOB), 12)                 # a remote tap in between disarms
        self.assertEqual(p.learner.asked, [])

    def test_the_screen_is_drawn_again_only_on_a_change(self):
        p = panel()
        self.assertTrue(p.poll(1))
        self.assertFalse(p.poll(2))
        p.learner.clip = {"action": "F", "stage": "push", "until": 2.5}
        self.assertTrue(p.poll(3))
        p.mono = lambda: 0.7
        self.assertTrue(p.poll(4))                  # the countdown went from 3 to 2


class Hook(unittest.TestCase):
    """The few lines in models_panel."""

    def setUp(self):
        contains = lambda box, x, y: box[0] <= x < box[0] + box[2] and box[1] <= y < box[1] + box[3]
        with patch.dict(sys.modules, {"wifi_panel": types.SimpleNamespace(contains=contains)}):
            sys.modules.pop("models_panel", None)
            import models_panel
        self.addCleanup(sys.modules.pop, "models_panel", None)
        self.models = models_panel.ModelsPanel(home="/home", release="", invocation="", launcher="x")
        self.models.learn.learner = Learner()
        self.models.view = {"rows": [], "storage": "ssd", "free": 1, "power": True}
        self.models.next_poll = 99
        self.models.colors = COLORS

    def test_opens_only_when_paired_and_by_a_local_tap(self):
        x, y = P.ENTRY[0] + 5, P.ENTRY[1] + 5
        self.assertIsNone(self.models.hit(x, y))
        self.models.pair_ready = True
        action = self.models.hit(x, y)
        self.assertEqual(action, ("learn", ("open", None)))
        self.models.act(action, local=False)
        self.assertFalse(self.models.learn.open)
        self.models.act(action)
        self.assertTrue(self.models.learn.open)
        self.models.learn.learner.enter.assert_called_once()
        cell = P.cells()[1][0]
        self.models.act(self.models.hit(cell[0] + 9, cell[1] + 9))
        self.assertEqual(self.models.learn.learner.asked, [("record", "F")])
        self.assertIsNone(self.models.hit(P.PAGE[0] + 1, P.PAGE[1] + 1))
        self.models.render(lambda *a: None, lambda *a: None, lambda k: home_theme.text(k, "zh"), width_of)
        self.models.poll(1)
        self.models.key()
        self.models.leave()
        self.assertFalse(self.models.learn.open)
        self.models.learn.learner.leave.assert_called_once()

    def test_a_set_that_left_the_microsd_is_not_offered_for_it_again(self):
        row = {"alias": "whisper-tiny", "title": "Whisper tiny", "bytes": 77691713, "peak": 77691713, "state": "absent", "storage": None}
        offers = lambda: [a for _b, a in self.models.controls() if a[0] == "fetch"]
        drawn = []

        def draw():
            drawn.clear()
            self.models.render(lambda _x, _y, text, *a: drawn.append(text), lambda *a: None, lambda k: home_theme.text(k, "zh"), width_of)
            return " ".join(drawn)
        self.models.view = {"rows": [row], "storage": "sd", "free": 10**9, "power": True}       # the SSD is not mounted
        self.assertEqual(offers(), [])
        self.assertIn(home_theme.text("state_absent", "zh") + " · " + home_theme.text("ssd_off", "zh"), draw())
        self.assertNotIn(home_theme.text("download", "zh"), draw())
        for change in (dict(state="installed", storage="ssd"), dict(alias="kokoro")):           # its SSD copy; another model
            self.models.view["rows"] = [dict(row, **change)]
            self.assertEqual(len(offers()), 1)
        self.models.view = dict(self.models.view, rows=[row], storage="ssd")
        self.assertEqual(len(offers()), 1)                                                      # to the SSD it may come

    def test_home_435d_healthcheck_counts_one_control_per_row_plus_two(self):
        """Pinned Home 435d's --healthcheck (__main__ ~2728): SD storage, all ten rows absent, an SSD candidate."""
        with patch.dict(sys.modules, {"fcntl": types.ModuleType("fcntl")}):
            import model_fetch
            pins = model_fetch.catalog()
        self.assertEqual(len(pins), 10)
        self.models.view = {"storage": "sd", "free": 5 << 30, "ssd_reason": "steamos_home_not_enrolled",
                            "reserve": 10 << 30, "ssd_candidate": "0" * 8 + "-0000-0000-0000-" + "0" * 12, "power": False,
                            "status": {"alias": "kokoro", "state": "RUNNING", "done": 1, "total": 2},
                            "rows": [{"alias": a, "title": p["title"], "bytes": p["bytes"], "peak": p["peak"],
                                      "state": "absent", "storage": None} for a, p in pins.items()]}
        self.models.lan_view = {"enabled": True, "key": "dk-" + "A" * 43, "state": "listening",
                                "address": "192.168.1.20", "port": 8766}
        self.models.render(lambda *a: None, lambda *a: None, lambda k: home_theme.text(k, "zh"), width_of)
        controls = self.models.controls()
        self.assertEqual(len(controls), len(pins) + 2)
        disabled = [a for _b, a in controls if a[0] == "needs_ssd"]
        self.assertEqual(len(disabled), 4)
        self.assertFalse(self.models.act(disabled[0]))     # starts nothing
        self.assertIsNone(self.models.armed)

    def test_the_automatic_copy_never_goes_to_the_microsd(self):
        with patch.dict(sys.modules, {"fcntl": types.ModuleType("fcntl")}):
            import model_fetch
        import sd_model_cleanup
        self.assertFalse(set(model_fetch.WANTED) & set(sd_model_cleanup.SETS))
        self.assertEqual(self.models.controls.__func__.__globals__["SSD_ONLY"], tuple(sd_model_cleanup.SETS))
        auto = model_fetch.AutoFetch("/home", "x", "", "", wanted=(), backend=Mock())
        self.assertIsNone(auto.target({name: {"state": "absent", "storage": None} for name in sd_model_cleanup.SETS}))

    def test_an_ssd_button_keeps_its_place(self):
        self.models.pair_ready = True
        self.models.view["ssd_action"] = "retry"
        self.assertEqual(self.models.hit(P.ENTRY[0] + 5, P.ENTRY[1] + 5), ("ssd_retry", None))


LABEL = "diagnostic weights - not a real-car model"
NINE = ("STOP", "F", "B", "L", "R", "FL", "FR", "BL", "BR")
LAST = {"status": "prediction", "epoch": "a1b2c3d4e5f60718", "session": 3663863043, "seq": 123456, "hash_ok": True,
        "action": "STOP", "action_zh": "停止", "conf": 0.1166, "raw_top1": "F", "fallback": True}
SUMMARY = {"status": "summary", "predictions": 1088, "by_action": {a: 1088 if a == "STOP" else 0 for a in NINE},
           "by_raw_top1": {a: 1088 if a == "F" else 0 for a in NINE}, "fallbacks": 1088, "hash_mismatch": 0,
           "stale": 21, "inference_p95_ms": 61.2, "action_commands_sent": 0}
WIDE = dict(SUMMARY, predictions=99999, by_action={a: 99999 for a in NINE}, by_raw_top1={a: 99999 for a in NINE},
            fallbacks=99999, hash_mismatch=99999, stale=99999, inference_p95_ms=9999)
STILL = {"status": "still_summary", "rows": 300, "active_all_stop": True, "imu_ready": 300, "tilt": 0, "crash": 0,
         "front": {"rows": 300, "valid": 300, "mm_min": 412, "mm_max": 2000, "age_ms_max": 219},
         "rear": {"rows": 300, "valid": 0, "mm_min": None, "mm_max": None, "age_ms_max": None}}


def snapshots():
    shadow = lambda **kw: dict({"last": LAST, "summary": SUMMARY, "label": LABEL, "at": 1_800_000_000, "age": 3}, **kw)
    yield {"loading": True}
    yield {"error": "steamos_home_mount_unsafe"}
    yield {"shadow": None, "still": None, "running": False}
    yield {"shadow": shadow(summary=None), "still": None, "running": True}
    yield {"shadow": shadow(), "still": {"summary": STILL, "at": 1}, "running": False}
    yield {"shadow": shadow(summary=WIDE, last=dict(LAST, action="BR", raw_top1="FL", fallback=False, conf=0.999,
                                                   seq=99999999, hash_ok=False)),
           "still": {"summary": dict(STILL, rows=99999, imu_ready=99999, tilt=99999, crash=99999,
                                     front=dict(STILL["front"], rows=99999, valid=99999, mm_min=8190, mm_max=8191),
                                     rear=dict(STILL["front"], rows=99999, valid=99999)), "at": 1}, "running": False}
    yield {"shadow": shadow(label="some other label from a newer log"), "still": None, "running": False}


class ShadowResults(unittest.TestCase):
    def test_every_snapshot_fits_in_every_language(self):
        x0, y0, w0, h0 = P.PAGE
        fit = Page("test_every_view_fits_in_every_language")
        for language in ("zh", "en", "fr", "es"):
            say = lambda key: home_theme.text(key, language)
            for snap in snapshots():
                for last in (None, (True, None, "diag_started"), (False, None, "diag_running"),
                             (False, None, "diag_unsafe"), (False, None, "talk")):
                    p = panel(RESULT)
                    p.learner.last = last
                    p.diag = snap
                    rows = []

                    def put(x, y, text, size, color, limit=30):
                        self.assertNotIn("{}", text)
                        self.assertLessEqual(len(text), limit, text)
                        self.assertIn(color, COLORS)
                        self.assertLessEqual(x + width_of(text, size), x0 + w0 + 4, (language, text))
                        self.assertLessEqual(y + size, y0 + h0, (language, text))
                        rows.append((x, y, x + width_of(text, size), y + size, text))
                    p.render(put, lambda *a: None, say, width_of, COLORS)
                    fit.check(rows, p, language)
                    for box, _tap in p.controls():     # no text under a button
                        bx, by, bw, bh = box
                        for r in rows:
                            if r[4] in (say("learn_diag_run"), say("learn_close")):
                                continue
                            self.assertFalse(r[0] < bx + bw and bx < r[2] and r[1] < by + bh and by < r[3],
                                             (language, r[4], box))

    def test_stop_forward_back_always_in_the_counts_and_the_raw_choice_in_brackets(self):
        say = lambda key: home_theme.text(key, "zh")
        p = panel(RESULT)
        p.diag = next(s for s in snapshots() if (s.get("still") or {}).get("summary") is STILL)
        texts = []
        p.render(lambda x, y, text, *a: texts.append(text), lambda *a: None, say, width_of, COLORS)
        joined = " ".join(texts)
        self.assertIn("次数：停止 1088 · 前进 0 · 后退 0", joined)
        self.assertIn("原始首选：停止 0 · 前进 1088 · 后退 0", joined)
        self.assertIn("停止 11.7% · 帧 123456 【原始：前进】", joined)
        self.assertIn("诊断权重 / 非实车模型", joined)
        self.assertIn("前 ToF：有效 300/300 · 412-2000 毫米 · 最久 219 毫秒", joined)
        self.assertIn("后 ToF：有效 0/300 · - 毫米 · 最久 - 毫秒", joined)
        self.assertIn("画面校验通过", joined)

    def test_open_run_and_close(self):
        snap = {"shadow": None, "still": None, "running": False}
        p = P.LearnPanel("/home", learner=Learner(RESULT), mono=lambda: 0.0, diag_read=lambda: snap)
        p.show()
        self.assertIn(("learn", ("diag", None)), [tap for _b, tap in p.controls()])
        p.act(("diag", None), 1)
        self.assertIs(p.diag, snap)
        taps = [tap[1] for _b, tap in p.controls()]
        self.assertEqual(taps, [("close", None), ("diag_run", None)])
        p.act(("diag_run", None), 2, local=False)        # a remote input does nothing
        self.assertEqual(p.learner.asked, [])
        p.act(("diag_run", None), 3)
        self.assertEqual(p.learner.asked, [("diag",)])
        p.diag = dict(snap, running=True)
        self.assertEqual([tap[1] for _b, tap in p.controls()], [("close", None)])
        p.act(("close", None), 4)
        self.assertIsNone(p.diag)
        self.assertTrue(p.open)
        grid = panel(RECORD)
        self.assertNotIn(("learn", ("diag", None)), [tap for _b, tap in grid.controls()])   # not inside a place


if __name__ == "__main__":
    unittest.main()
