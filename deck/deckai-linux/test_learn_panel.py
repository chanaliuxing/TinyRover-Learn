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

    def test_opens_through_the_rover_page_by_a_local_tap(self):
        """Owner requirement 1 (2026-12-24): 小车 is always there (not only once paired); Learn is one of its three."""
        import tinyrover_menu
        x, y = P.ENTRY[0] + 5, P.ENTRY[1] + 5
        self.assertFalse(self.models.pair_ready)
        action = self.models.hit(x, y)
        self.assertEqual(action, ("rover", ("open", None)))
        self.models.act(action, local=False)
        self.assertFalse(self.models.menu.open)
        self.models.act(action)
        self.assertTrue(self.models.menu.open)
        learn = tinyrover_menu.TILES["learn"]
        self.models.act(self.models.hit(learn[0] + 5, learn[1] + 5))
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
RECENT = [dict(LAST, seq=123456 - 3 * i, conf=0.1149, t_utc=f"2026-12-23T02:39:{40 - i:02d}.123+00:00")
          for i in range(5)]       # newest first, as tinyrover_shadow_order.latest gives them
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
    for age, event in ((0.4, "prediction"), (0.4, "stale_frame"), (99999, "prediction")):      # live, then expired
        yield {"shadow": shadow(summary=None, recent=RECENT, age=age, event=event), "still": {"summary": STILL, "at": 1},
               "running": True}
    nine = [dict(LAST, seq=76230 + i, conf=0.1149, t_utc=f"2026-12-23T05:00:00.{i:03d}+00:00") for i in range(9)]
    for summary in (None, WIDE):
        yield {"shadow": shadow(summary=summary, recent=nine, last=nine[-1], age=0.2, event="prediction"),
               "still": {"summary": STILL, "at": 1}, "running": summary is None}
    wide = [dict(r, seq=99999999, session=9999999999, conf=0.999, action="BR", raw_top1="FL", fallback=False)
            for r in RECENT]
    yield {"shadow": shadow(summary=None, recent=wide, last=dict(LAST, **wide[0]), age=0.2, event="prediction"),
           "still": {"summary": dict(STILL, rows=99999, imu_ready=99999), "at": 1}, "running": True}


class ShadowResults(unittest.TestCase):
    def test_every_snapshot_fits_in_every_language(self):
        x0, y0, w0, h0 = P.PAGE
        fit = Page("test_every_view_fits_in_every_language")
        lasts = (None, (True, None, "diag_started"), (False, None, "diag_running"), (False, None, "diag_unsafe"),
                 (False, None, "talk"))
        for language in ("zh", "en", "fr", "es"):
            say = lambda key: home_theme.text(key, language)
            for snap, last, back in itertools.product(snapshots(), lasts, (False, True)):
                p = panel(RESULT)
                p.learner.last = last
                p.diag = snap
                p.merge(snap)
                if back and not p.older():      # an earlier page only where there is one
                    continue
                if back:
                    p.act(("diag_older", None), 0)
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
                labels = {say(label) for _b, _t, label in p.buttons()} | {say("learn_close")}
                for box, _tap in p.controls():     # no text under a button
                    bx, by, bw, bh = box
                    for r in rows:
                        if r[4] in labels:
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
        self.assertIn("停止 · 帧 123456【已过期】", joined)          # the run has ended: its summary is there
        self.assertIn("已过期：这一轮已结束，显示为停止", joined)
        self.assertIn("原始首选：前进 11.7% · 低置信，回退为停止", joined)
        self.assertIn("会话 3663863043 · ", joined)
        self.assertIn("【诊断 / 未训练】诊断权重 / 非实车模型", joined)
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
        self.assertEqual(taps, [("close", None), ("live", None), ("diag_run", None)])
        p.act(("diag_run", None), 2, local=False)        # a remote input does nothing
        self.assertEqual(p.learner.asked, [])
        p.act(("diag_run", None), 3)
        self.assertEqual(p.learner.asked, [("diag",)])
        p.diag = dict(snap, running=True)
        self.assertEqual([tap[1] for _b, tap in p.controls()], [("close", None), ("live", None)])
        p.act(("close", None), 4)
        self.assertIsNone(p.diag)
        self.assertTrue(p.open)
        grid = panel(RECORD)
        self.assertNotIn(("learn", ("diag", None)), [tap for _b, tap in grid.controls()])   # not inside a place


class LiveShadow(unittest.TestCase):
    """The page follows a running shadow log: each new prediction is drawn, one after another, and it says expired
    (shown as 停止) as soon as the data stops."""

    def texts(self, p):
        out = []
        p.render(lambda x, y, text, *a: out.append(text), lambda *a: None, lambda k: home_theme.text(k, "zh"),
                 width_of, COLORS)
        return " ".join(out)

    def test_each_prediction_is_drawn_then_expired(self):
        state = {}
        p = P.LearnPanel("/home", learner=Learner(RESULT), mono=lambda: 0.0, diag_read=lambda: state["snap"])
        p.show()
        p.poll(0)
        seen = []
        for i in range(4):     # four new predictions, a read each
            rows = [dict(LAST, seq=1000 + j, conf=0.1149, action="STOP", raw_top1="F", fallback=True,
                         t_utc=f"2026-12-23T02:39:{j:02d}.000+00:00") for j in range(i + 1)]
            state["snap"] = {"shadow": {"log": "shadow-diag-a.jsonl", "last": rows[-1], "recent": rows,
                                        "event": "prediction", "summary": None, "label": LABEL, "at": 1, "age": 0.2,
                                        "last_age": 0.2}, "still": None, "running": True}
            p.act(("diag", None), 1)
            self.assertTrue(p.poll(1 + i), i)      # a new prediction redraws the page
            text = self.texts(p)
            self.assertIn(f"停止 · 帧 {1000 + i}【实时】", text)
            self.assertIn("原始首选：前进 11.5% · 低置信，回退为停止", text)
            self.assertIn("会话 3663863043 · ", text)
            self.assertIn("【诊断 / 未训练】", text)
            seen.append(re.findall(r"帧 (\d+) · 停止 · 原始 前进 11.5%", text))
        self.assertEqual(seen, [["1000"], ["1000", "1001"], ["1000", "1001", "1002"], ["1000", "1001", "1002", "1003"]])
        self.assertFalse(p.poll(9))         # nothing new: no redraw
        state["snap"] = dict(state["snap"], shadow=dict(state["snap"]["shadow"], last_age=P.STALE_SECONDS + 1))
        p.diag = state["snap"]
        self.assertTrue(p.poll(10))
        text = self.texts(p)
        self.assertIn("停止 · 帧 1003【已过期】", text)
        self.assertIn(f"已过期：{P.STALE_SECONDS + 1} 秒没有新数据，显示为停止", text)
        self.assertNotIn("【实时】", text)

    def test_a_confident_raw_choice_is_shown_as_stop_once_expired(self):
        last = dict(LAST, action="FL", raw_top1="FL", fallback=False, conf=0.93)
        for event, last_age, summary, why in (("prediction", 0.2, None, None), ("stale_frame", 0.2, None, "frame"),
                                              ("console_unavailable", 0.2, None, "frame"),
                                              ("prediction", 30, None, "quiet"), ("prediction", 0.2, SUMMARY, "ended")):
            shadow = {"last": last, "recent": [last], "event": event, "summary": summary, "label": LABEL, "age": 0.1,
                      "last_age": last_age}
            self.assertEqual(P.expired(shadow), why)
            p = panel(RESULT)
            p.diag = {"shadow": shadow, "still": None, "running": summary is None}
            text = self.texts(p)
            self.assertIn("原始首选：前进左转 93.0% · 置信够高，直接显示", text)
            self.assertIn("前进左转 · 帧 123456【实时】" if why is None else "停止 · 帧 123456【已过期】", text)

    def test_the_real_reader_follows_a_growing_log(self):
        import json
        import tempfile
        import time
        from datetime import datetime, timezone
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "logs").mkdir()
            log = Path(temp) / "logs" / "shadow-diag-local-20261223023900.jsonl"
            learner = Learner(RESULT)
            learner.store = lambda: Path(temp)
            p = P.LearnPanel("/home", learner=learner, mono=lambda: 0.0)
            p.show()
            with patch.object(P, "DIAG_REFRESH", 0.02), open(log, "w", encoding="utf-8") as out:
                out.write(json.dumps({"status": "started", "model_label": LABEL}) + "\n")
                out.flush()
                p.act(("diag", None), 1)
                newest = lambda: (((p.diag or {}).get("shadow") or {}).get("last") or {}).get("seq")
                for seq in range(7):
                    stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
                    out.write(json.dumps(dict(LAST, seq=seq, t_utc=stamp, model_label=LABEL)) + "\n")
                    out.flush()
                    end = time.monotonic() + 5
                    while time.monotonic() < end and newest() != seq:
                        time.sleep(0.01)
                    self.assertEqual(newest(), seq)
                    self.assertEqual([r["seq"] for r in p.page()], list(range(max(0, seq - 4), seq + 1)))
                    self.assertIn(f"帧 {seq}【实时】", self.texts(p))
                p.act(("close", None), 2)       # leaving the results ends the reads
                p.diag_thread.join(2)
                self.assertFalse(p.diag_thread.is_alive())
                self.assertEqual(p.history, [])


class CodexReplay(unittest.TestCase):
    """Codex's re-test of 520d142: 9 predictions, seq 76230-76238, within 0.88 s; 6 s later the console is cut."""

    SEQS = list(range(76230, 76239))
    START = 1_798_000_000.0     # the first prediction's own time, epoch seconds

    def stamp(self, i):
        from datetime import datetime, timezone
        return datetime.fromtimestamp(self.START + 0.11 * i, timezone.utc).isoformat(timespec="milliseconds")

    def write_log(self, temp):
        import json
        logs = Path(temp) / "logs"
        logs.mkdir()
        log = logs / "shadow-diag-local-20261223050000.jsonl"
        rows = [{"status": "started", "model_label": LABEL}] + [
            {"status": "prediction", "epoch": "e", "session": 641595921, "seq": seq, "hash_ok": True, "action": "STOP",
             "action_zh": "停止", "conf": 0.1149, "raw_top1": "F", "raw_top1_zh": "前进", "fallback": True,
             "t_utc": self.stamp(i), "model_label": LABEL} for i, seq in enumerate(self.SEQS)]
        log.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        return log

    def cut(self, log):
        import json
        with open(log, "a", encoding="utf-8") as out:
            out.write(json.dumps({"status": "console_unavailable", "t_utc": self.stamp(0.88 / 0.11 + 6 / 0.11),
                                  "model_label": LABEL}) + "\n")

    def texts(self, p):
        return LiveShadow.texts(self, p)

    def test_all_nine_reachable_in_seq_order_with_their_own_times_then_expired_at_once(self):
        import os
        import tempfile
        import tinyrover_shadow_order as O
        with tempfile.TemporaryDirectory() as temp:
            log = self.write_log(temp)
            end = self.START + 0.88
            os.utime(log, (end, end))
            # one page read 0.1 s after the 9th: all nine arrived between two 1 s refreshes
            state = {"snap": O.latest(temp, now=lambda: end + 0.1)}
            p = P.LearnPanel("/home", learner=Learner(RESULT), mono=lambda: 0.0, diag_read=lambda: state["snap"])
            p.show()
            p.act(("diag", None), 1)
            self.assertEqual([r["seq"] for r in p.history], self.SEQS)
            own = {r["seq"]: r["t_utc"] for r in p.history}
            self.assertEqual(own, {seq: self.stamp(i) for i, seq in enumerate(self.SEQS)})
            text = self.texts(p)
            self.assertIn("停止 · 帧 76238【实时】", text)
            # 3: the raw top-1 and the fall-back, each on its own, on every listed prediction
            self.assertIn("原始首选：前进 11.5% · 低置信，回退为停止", text)
            listed = re.findall(r"帧 (\d+) · 停止 · 原始 前进 11\.5% · (\d\d:\d\d:\d\d)", text)
            self.assertEqual([int(s) for s, _ in listed], self.SEQS[-5:])
            # 4: page back to the first: every frame once, in seq order, no gaps, no duplicates
            pages = [[int(s) for s, _ in listed]]
            while ("learn", ("diag_older", None)) in [tap for _b, tap in p.controls()]:
                p.act(("diag_older", None), 2)
                pages.insert(0, [int(s) for s in re.findall(r"帧 (\d+) · 停止 · 原始 前进 11\.5%", self.texts(p))])
                self.assertIn("较早的帧：", self.texts(p))
            self.assertEqual([seq for page in pages for seq in page], self.SEQS)
            self.assertIn("较早的帧：76230 到 76233，共 9 帧", self.texts(p))
            self.assertEqual(p.act(("diag_older", None), 3), True)
            self.assertEqual([r["seq"] for r in p.page()], self.SEQS[:4])      # no further back than the first
            while p.window is not None:
                p.act(("diag_newer", None), 4)
            self.assertEqual([r["seq"] for r in p.page()], self.SEQS[-5:])
            # 2: the console is cut 6 s later: expired at once, not refreshed by the error row
            self.cut(log)
            cut_at = end + 6
            os.utime(log, (cut_at, cut_at))
            state["snap"] = O.latest(temp, now=lambda: cut_at + 0.05)
            self.assertEqual(state["snap"]["shadow"]["event"], "console_unavailable")
            self.assertLess(state["snap"]["shadow"]["age"], 1)          # the file time is fresh ...
            self.assertGreater(state["snap"]["shadow"]["last_age"], 5)   # ... the prediction is not
            p.act(("diag", None), 5)
            self.assertEqual([r["seq"] for r in p.history], self.SEQS)   # nothing added, nothing doubled
            self.assertEqual({r["seq"]: r["t_utc"] for r in p.history}, own)    # 1: the times stay their own
            self.assertEqual(P.expired(state["snap"]["shadow"]), "frame")
            text = self.texts(p)
            self.assertIn("停止 · 帧 76238【已过期】", text)
            self.assertIn("已过期：画面断了或太旧，显示为停止", text)
            self.assertNotIn("【实时】", text)
            self.assertIn(P.clock(self.stamp(8)), text)                   # the 9th's own time, not the cut's
            self.assertNotIn(P.clock(self.stamp(0.88 / 0.11 + 6 / 0.11)), text)

    def test_age_alone_expires_it_too(self):
        import os
        import tempfile
        import tinyrover_shadow_order as O
        with tempfile.TemporaryDirectory() as temp:
            log = self.write_log(temp)
            os.utime(log, (self.START + 0.88, self.START + 0.88))
            for after, why in ((0.5, None), (P.STALE_SECONDS + 0.1, "quiet")):
                snap = O.latest(temp, now=lambda: self.START + 0.88 + after)
                self.assertEqual(P.expired(snap["shadow"]), why, after)


class LookBack(unittest.TestCase):
    """Codex's look-back holes in 63faa18: every prediction of the run can be paged, read from the run log with
    bounded reads, whether the run ended, the page opened mid-run or was reopened, and a page held back stays put."""

    def setUp(self):
        import tempfile
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "logs").mkdir()
        self.log = self.root / "logs" / "shadow-diag-local-20261223060000.jsonl"
        self.next = 76230

    def tearDown(self):
        self.temp.cleanup()

    def append(self, n, summary=False):
        import json
        with open(self.log, "a", encoding="utf-8") as out:
            if self.next == 76230:
                out.write(json.dumps({"status": "started", "model_label": LABEL}) + "\n")
            for _ in range(n):
                out.write(json.dumps({"status": "prediction", "epoch": "e", "session": 641595921, "seq": self.next,
                                      "hash_ok": True, "action": "STOP", "action_zh": "停止", "conf": 0.1149,
                                      "raw_top1": "F", "raw_top1_zh": "前进", "fallback": True,
                                      "frame_sha256": "0" * 64, "inference_ms": 61.2, "frame_age_upper_ms": 180.4,
                                      "t_utc": "2026-12-23T06:00:00.000+00:00", "model_label": LABEL,
                                      "model_sha256": "6" * 64}, ensure_ascii=False) + "\n")
                self.next += 1
            if summary:
                out.write(json.dumps(dict(SUMMARY, predictions=self.next - 76230, model_label=LABEL)) + "\n")

    def opened(self):
        learner = Learner(RESULT)
        learner.store = lambda: self.root
        p = P.LearnPanel("/home", learner=learner, mono=lambda: 0.0)
        p.show()
        p.diag = {"loading": True}      # as open_diag, without its thread: the reads are stepped by hand
        return p

    def step(self, p):
        while True:     # a finished run may need more than one bounded read
            before = len(p.history)
            p.diag_step(self.root)
            if len(p.history) == before:
                return

    def seqs(self, p):
        return [r["seq"] for r in p.page()]

    def back_to_start(self, p):
        pages = [self.seqs(p)] if p.window is not None or p.listed_live() else []
        while p.older():
            p.act(("diag_older", None), 1)
            pages.insert(0, self.seqs(p))
        return [s for page in pages for s in page]

    def forward_to_newest(self, p):
        seen = []
        while p.window is not None:
            seen += self.seqs(p)
            p.act(("diag_newer", None), 1)
        return seen + [s for s in self.seqs(p) if not seen or s > seen[-1]]

    def everything(self, p, total):
        want = list(range(76230, 76230 + total))
        self.assertEqual(self.back_to_start(p), want)
        self.assertEqual(self.seqs(p), want[:len(self.seqs(p))])
        self.assertEqual(self.forward_to_newest(p), want)
        self.assertIsNone(p.window)

    def test_nine_with_the_summary(self):
        self.append(9, summary=True)
        p = self.opened()
        self.step(p)
        self.assertFalse(p.listed_live())       # the summary is shown first, the frames on demand
        p.act(("diag_older", None), 1)
        self.assertEqual(self.seqs(p), list(range(76234, 76239)))     # the newest five first, none skipped
        p.act(("diag_newer", None), 1)
        self.assertIsNone(p.window)
        self.everything(p, 9)

    def test_a_finished_1088_run_reopened(self):
        import tinyrover_shadow_order as O
        self.append(1088, summary=True)
        self.assertGreater(self.log.stat().st_size, O.TAIL)       # more than the tail the head reads
        p = self.opened()
        self.step(p)
        self.everything(p, 1088)
        p.act(("close", None), 2)
        self.assertEqual(p.history, [])
        p.diag = {"loading": True}
        self.step(p)
        self.assertEqual(len(p.history), 1088)
        self.everything(p, 1088)

    def test_1088_mid_run_with_frames_arriving_while_browsing(self):
        self.append(1088)
        p = self.opened()
        self.step(p)
        self.assertTrue(p.listed_live())
        for _ in range(3):
            p.act(("diag_older", None), 1)
        held = self.seqs(p)
        self.assertEqual(held, list(range(76230 + 1088 - 20, 76230 + 1088 - 15)))
        self.append(40)                 # the run goes on
        self.step(p)
        self.assertEqual(self.seqs(p), held)        # the page held back does not move
        self.assertEqual(len(p.history), 1128)
        self.assertEqual(self.back_to_start(p), list(range(76230, held[-1] + 1)))
        self.assertEqual(self.forward_to_newest(p), list(range(76230, 76230 + 1128)))
        self.append(7, summary=True)    # and it ends
        self.step(p)
        self.everything(p, 1135)

    def test_the_reads_are_bounded_and_rows_are_cut_anywhere(self):
        import tinyrover_shadow_order as O
        self.append(300)
        follow, rows, sizes = O.Follow(), [], []
        real = open

        def counted(path, mode="r", *a, **kw):
            stream = real(path, mode, *a, **kw)
            read = stream.read
            stream.read = lambda n=-1: sizes.append(n) or read(n)
            return stream
        with patch.object(O.Follow, "CHUNK", 4096), patch("builtins.open", counted):
            while True:
                got = follow.read(self.log)
                rows += got
                if not got and follow.offset == self.log.stat().st_size:
                    break
        self.assertEqual([r["seq"] for r in rows], list(range(76230, 76530)))
        self.assertTrue(sizes and all(n == 4096 for n in sizes))
        self.assertEqual(set(rows[0]), set(O.KEEP))     # no picture hash, no other field


if __name__ == "__main__":
    unittest.main()
