"""Settings -> Models -> 小车 (TinyRover): the rover's page with three entries that are always there: 驾驶 Drive,
观察 Observe and 学习 Learn (owner requirement 1, 2026-12-24 via Codex).

No entry is ever hidden: not by a recording left unfinished, a busy recorder, an open clip list or pairing. When one
cannot run now, its tile says why. Each opens its own page; Back on that page comes back here, Back here goes back
to Settings -> Models.

- Drive: tinyrover_drive_panel (docs/tinyrover-drive-interface.md on tinyrover/manual-drive), imported on the first
  open of this page only; the panel itself (drive.open, which may start its sender) only when Drive is tapped, and
  closed (drive close: STOP) when its page is left. If the import fails the tile says 「驾驶未启用」 and opening it
  does nothing; when drive.available() says off, the tile says so too and its page explains. Its preview is the
  live picture of a read-only Observe reader (tinyrover_observe, no page) that runs while the Drive page is open.
  This page never sends anything to the rover itself; directions move only through the panel's handle_input.
- Observe: tinyrover_observe.ObservePanel, read only (no drive client in its code path).
- Learn: learn_panel.LearnPanel as it was (records, trains, results, shadow results), with its old tap labels.

models_panel owns the screen and passes taps on as ("rover", tap); the Learn page keeps its own ("learn", tap).
"""
import time

import home_theme
import learn_panel as P

CLOSE = P.CLOSE
PAGE = P.PAGE
TILE_Y, TILE_W, TILE_H = 300, 340, 220
TILES = {"drive": (80, TILE_Y, TILE_W, TILE_H), "observe": (470, TILE_Y, TILE_W, TILE_H),
         "learn": (860, TILE_Y, TILE_W, TILE_H)}
ORDER = ("drive", "observe", "learn")
NOTE_Y = TILE_Y + TILE_H + 16

WEB = (860, 680, 340, 72)
STRINGS = {
    "tr_web": {"zh": "网页控制台", "en": "Web console", "fr": "Console web", "es": "Consola web"},
    "tr_web_code": {"zh": "访问码", "en": "Access code", "fr": "Code", "es": "Código"},
    "tr_web_check": {"zh": "输入访问码前，请核对证书 SHA-256", "en": "Check certificate SHA-256 before entering code",
                     "fr": "Vérifier le SHA-256 avant de saisir le code", "es": "Verifica SHA-256 antes de ingresar el código"},
    "tr_web_error": {"zh": "启动失败，请检查 Wi-Fi、SSD 和端口", "en": "Check Wi-Fi, SSD and port",
                     "fr": "Vérifier Wi-Fi, SSD et port", "es": "Comprueba wifi, SSD y puerto"},
    "tr_web_close": {"zh": "离开本页会停止网页遥控并断开所有网页连接", "en": "Leaving stops web control and ends all sessions",
                     "fr": "Quitter arrête la commande web et les sessions", "es": "Salir interrumpe el control web y las sesiones"},
    "tr_rover_open": {"zh": "小车", "en": "TinyRover", "fr": "TinyRover", "es": "TinyRover"},
    "tr_rover_needs_ssd": {"zh": "小车需要先用上 SSD", "en": "TinyRover needs the SSD first",
                           "fr": "TinyRover demande d'abord le SSD", "es": "TinyRover necesita antes el SSD"},
    "tr_rover_title": {"zh": "小车 · 选一项", "en": "TinyRover · pick one", "fr": "TinyRover · choisissez",
                       "es": "TinyRover · elige una"},
    "tr_rover_drive": {"zh": "驾驶", "en": "Drive", "fr": "Conduire", "es": "Conducir"},
    "tr_rover_observe": {"zh": "观察", "en": "Observe", "fr": "Observer", "es": "Observar"},
    "tr_rover_learn": {"zh": "学习", "en": "Learn", "fr": "Apprendre", "es": "Aprender"},
    "tr_rover_drive_mark": {"zh": "手动开小车", "en": "Drive by hand", "fr": "À la main", "es": "A mano"},
    "tr_rover_observe_mark": {"zh": "实时画面，只看", "en": "Live, watch only", "fr": "En direct, lecture",
                              "es": "En vivo, solo mira"},
    "tr_rover_learn_mark": {"zh": "录制和训练", "en": "Record and train", "fr": "Filmer, entraîner",
                            "es": "Grabar y entrenar"},
    "tr_rover_drive_off": {"zh": "驾驶未启用", "en": "Drive is not enabled", "fr": "Conduite non activée",
                           "es": "Conducción no activada"},
    "tr_rover_learn_open": {"zh": "这一轮还没录完，点进去接着录", "en": "A pass is not finished: open to go on",
                            "fr": "Série non finie : ouvrez pour continuer", "es": "Serie sin terminar: abre y sigue"},
    "tr_rover_learn_busy": {"zh": "正在处理上一个操作", "en": "Finishing the last step", "fr": "Étape précédente en cours",
                            "es": "Terminando el paso anterior"},
    "tr_rover_failed": {"zh": "这一页出错了：{}", "en": "This page failed: {}", "fr": "Page en erreur : {}",
                        "es": "La página falló: {}"},
}
home_theme.STRINGS.update(STRINGS)


def load_drive(home):
    """(the tinyrover_drive_panel module or None, the tile's say key or None). Imports only: no panel, no sender."""
    try:
        import tinyrover_drive_panel as drive
    except Exception as exc:  # noqa: BLE001 - missing or broken: the tile says so, the rest goes on
        print(f"DECKAI_TINYROVER_MENU drive=off why={type(exc).__name__[:24]}", flush=True)
        return None, "tr_rover_drive_off"
    try:
        on, _why = drive.available()
    except Exception:  # noqa: BLE001
        on = False
    return drive, None if on else "tr_rover_drive_off"


def talk_busy():
    """For the Drive panel: True while Talk owns the Deck; True too when that cannot be read (no move then)."""
    try:
        from lan_api import talk_active
        return bool(talk_active())
    except Exception:  # noqa: BLE001
        return True


class RoverMenu:
    def __init__(self, home, learn, *, observe=None, drive_loader=load_drive, feeder=None):
        self.home, self.learn = home, learn
        self.web = None
        self.observe = observe          # tinyrover_observe.ObservePanel, made on first use
        self.drive_loader, self.drive_module, self.drive_why, self.drive_tried = drive_loader, None, None, False
        self.drive = None               # the open DrivePanel while its page is on screen, else None
        self.feeder = None              # the live reader behind the Drive page's preview
        self.feeder_factory = feeder or self.new_feeder
        self.open, self.note, self.local = False, None, None

    # ---- pages
    def new_feeder(self):
        import tinyrover_observe
        return tinyrover_observe.ObservePanel(self.home, log=lambda text: print(text.replace("OBSERVE", "PREVIEW"),
                                                                                 flush=True))

    def observer(self):
        if self.observe is None:
            import tinyrover_observe
            self.observe = tinyrover_observe.ObservePanel(self.home)
        return self.observe

    def page(self):
        """The page on screen over this one: "learn", "observe", "drive" or None."""
        if self.web:
            return "web"
        if self.learn.open:
            return "learn"
        if self.observe is not None and self.observe.open:
            return "observe"
        if self.drive is not None:
            return "drive"
        return None

    def show(self):
        self.open, self.note, self.local = True, None, None
        if not self.drive_tried:
            self.drive_tried = True
            self.drive_module, self.drive_why = self.drive_loader(self.home)

    def close_web(self):
        if self.web:
            import home_screen
            self.web.close()
            self.web = None
            home_screen.let_sleep("rover_web")

    def leave(self):
        self.close_web()
        self.open, self.note = False, None
        self.learn.leave()
        if self.observe is not None:
            self.observe.leave()
        self.close_drive("exit")

    def open_drive(self):
        """The Drive panel, with the live picture as its preview: its interface leaves starting the live worker to
        the caller, so a read-only Observe reader (no page of its own) runs while the Drive page is open."""
        feeder = self.feeder = self.feeder_factory()
        try:
            feeder.show()
            make = getattr(self.drive_module, "open", None) or self.drive_module.DrivePanel   # its doc names open()
            self.drive = make(self.home, talk_busy=talk_busy, preview=lambda: feeder.live or {"missing": True})
        except Exception as exc:  # noqa: BLE001
            self.drive = None
            self.stop_feeder()
            print(f"DECKAI_TINYROVER_MENU drive_failed=open:{type(exc).__name__[:24]}", flush=True)
            self.note = ("tr_rover_failed", type(exc).__name__[:24])

    def stop_feeder(self):
        feeder, self.feeder = self.feeder, None
        if feeder is not None:
            feeder.leave()

    def close_drive(self, reason):
        """Leave the Drive page: its close() sends STOP and ends its sender. Never raises."""
        panel, self.drive = self.drive, None
        self.stop_feeder()
        if panel is not None:
            try:
                panel.close(reason)
            except Exception as exc:  # noqa: BLE001
                print(f"DECKAI_TINYROVER_MENU drive_failed=close:{type(exc).__name__[:24]}", flush=True)

    def drive_call(self, name, *args, **kw):
        """A call into the Drive page; a failure closes it (STOP) and says why instead of stopping the Home."""
        if self.drive is None:
            return None
        try:
            return getattr(self.drive, name)(*args, **kw)
        except Exception as exc:  # noqa: BLE001
            print(f"DECKAI_TINYROVER_MENU drive_failed={name}:{type(exc).__name__[:24]}", flush=True)
            self.note = ("tr_rover_failed", type(exc).__name__[:24])
            self.close_drive("error")
            return None

    def tile_why(self, name):
        """(say key, colour) under a tile: why it cannot run now, or what is waiting in it; None when nothing."""
        if name == "drive":
            return (self.drive_why, "red") if self.drive_why else None
        if name == "learn":
            learner = self.learn.learner
            view = getattr(learner, "view", None) or {}
            if getattr(learner, "busy", None):
                return "tr_rover_learn_busy", "muted"
            if view.get("phase") == "record" and view.get("open"):
                return "tr_rover_learn_open", "accent"
        return None

    # ---- the Home's calls, through models_panel
    def key(self):
        page = self.page()
        if self.web:
            return ("web", bool(self.web.server), self.web.failed)
        if page == "learn":
            return self.learn.key()
        if page == "observe":
            return ("observe", self.observe.key())
        if page == "drive":
            return ("drive", repr(getattr(self.drive, "shown", None)))
        view = getattr(self.learn.learner, "view", None)
        return ("menu", self.drive_why, self.note, self.local is not None, repr(view),
                getattr(self.learn.learner, "busy", None))

    def poll(self, now):
        if self.web:
            import home_screen
            self.web.last_poll = time.monotonic()
            home_screen.keep_awake("rover_web", self.web.last_poll + 2)
        if self.local is not None and now >= self.local:
            self.local = None
        page = self.page()
        if page == "learn":
            return self.learn.poll(now)
        if page == "observe":
            return self.observe.poll(now)
        if page == "drive":
            return bool(self.drive_call("poll", now))
        key = self.key()
        changed, self.shown = key != getattr(self, "shown", None), key
        return changed

    def controls(self):
        if self.web:
            return ((CLOSE, ("rover", ("end_web", None))),)
        page = self.page()
        if page == "learn":
            return self.learn.controls()
        if page == "observe":
            return tuple((box, ("rover", ("observe", tap))) for box, tap in self.observe.controls())
        if page == "drive":
            return tuple((box, ("rover", ("drive", tap))) for box, tap in (self.drive_call("controls") or ()))
        return ((CLOSE, ("rover", ("close", None))),
                (WEB, ("rover", ("web", None))),
                *((TILES[name], ("rover", ("go", name))) for name in ORDER))

    def act(self, tap, now, *, local=True):
        kind, value = tap
        if kind == "observe" and self.page() == "observe":
            return self.observe.act(value, now, local=local)
        if kind == "drive" and self.page() == "drive":
            # Its own controls: ("drive", "close") leaves it; a direction moves only while held, through the panel's
            # handle_input (touch down/up, DrivePad), never from a tap the Home reports after the release.
            if value[1] == "close":
                self.close_drive("exit")
            return True
        if not local:
            self.local = now + P.CONFIRM_SECONDS        # "tap on the Deck itself"
            return True
        self.local, self.note = None, None
        if kind == "close":
            self.leave()
            return True
        if self.web:
            if kind == "end_web":
                self.close_web()
            return True
        if self.page() is not None:
            return False
        if kind == "web":
            from tinyrover_web import WebPage
            self.web = WebPage(self.home, talk_busy)
            return True
        if kind != "go":
            return False
        if value == "learn":
            self.learn.show()
        elif value == "observe":
            self.observer().show()
        elif value == "drive":
            if self.drive_module is None:
                self.note = (self.drive_why or "tr_rover_drive_off", None)
            else:
                self.open_drive()
        return True

    def render(self, put, fill, say, width_of, c):
        page = self.page()
        if page == "learn":
            return self.learn.render(put, fill, say, width_of, c)
        if page == "observe":
            return self.observe.render(put, fill, say, width_of, c)
        if page == "drive":
            return self.drive_call("draw", put, fill, say, width_of, c)
        p = home_theme.roles(home_theme.theme_of(c.get("ink")))
        home_theme.shape(fill, *PAGE, home_theme.RADIUS["card"], p["chip"], p["card"])
        self.learn.button(put, fill, say, width_of, c, CLOSE, "learn_close")
        if self.web:
            return self.web.render(put, say, c)
        self.learn.button(put, fill, say, width_of, c, WEB, "tr_web")
        put(80, 240, say("tr_rover_title"), 16, c["muted"], 60)
        for name in ORDER:
            off = name == "drive" and self.drive_why is not None
            self.learn.button(put, fill, say, width_of, c, TILES[name], "tr_rover_" + name,
                              tone=c["muted"] if off else c["ink"], mark=say("tr_rover_" + name + "_mark"))
            why = self.tile_why(name)
            if why:
                x = TILES[name][0]
                self.learn.lines(put, width_of, x, NOTE_Y, TILE_W, [(say(why[0]), c[why[1]])], 26)
        notes = []
        if self.note:
            key, extra = self.note
            notes.append((P.fill_in(say(key), extra) if extra else say(key), c["red"]))
        if self.local is not None:
            notes.append((say("learn_why_local"), c["red"]))
        if notes:
            self.learn.lines(put, width_of, 80, NOTE_Y + 72, 1110, notes, 26)
