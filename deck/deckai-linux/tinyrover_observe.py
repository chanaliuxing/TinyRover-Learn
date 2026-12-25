"""TinyRover -> Observe (观察): the rover's camera, live, with the model's judgement on the same frame. Read only.

Owner requirement 1 (2026-12-24, via Codex): a direct Observe entry that is always reachable, even with a recording
left unfinished; it opens the live camera at once and shows, from one record of one frame, the filtered judgement, the
raw confidence of every class, the frame number and age, the model's identity (approved model or diagnostic weights)
and every error or refusal, on screen and in the log. It keeps the screen lit while it is open (home_screen.keep_awake;
normal blanking returns when it closes).

Read only by construction: this module holds no drive client. It never imports tinyrover_learn (the recorder's
FINISH and label POSTs), rover_ble or tinyrover_drive_panel, and its link to the station (ReadOnlyLink) has a GET of
/, /state and /image only and no post at all. The picture comes from tinyrover_live's worker, whose console refuses
everything but those GETs (tinyrover_shadow_diag.guarded_console), started through the shadow diagnostic's own gates
(Talk idle, drive=false, the station's --no-remote-drive). test_tinyrover_observe proves zero commands.

    DECKAI_TINYROVER_OBSERVE open|close frames=<n>
    DECKAI_TINYROVER_OBSERVE error=<where>:<ExceptionName>      once per change
(a refused start is the worker's own DECKAI_TINYROVER_LIVE refused word=.. why=.. line)
"""
from pathlib import Path
import subprocess
import threading
import time

import home_theme
import learn_panel as P

CLOSE = P.CLOSE
PAGE = P.PAGE
REFRESH = P.LIVE_REFRESH        # at most five reads (and pictures) a second
AWAKE_NAME, AWAKE_HOLD = "tinyrover_observe", 10.0     # renewed by every poll; lapses by itself if never polled again
READS = ("/", "/state", "/image")
STEP = 26                       # line spacing of the text beside the picture

STRINGS = {
    "obs_title": {"zh": "观察 · 实时画面和模型判断 · 只看不动", "en": "Observe · live camera and the model · watch only",
                  "fr": "Observer · caméra en direct et modèle · lecture seule",
                  "es": "Observar · cámara en vivo y modelo · solo mira"},
    "obs_probs": {"zh": "各类置信：{}", "en": "Per class: {}", "fr": "Par classe : {}", "es": "Por clase: {}"},
    "obs_age": {"zh": "帧龄 {} 毫秒 · 记录 {} 秒前", "en": "Frame age {} ms · record {} s ago",
                "fr": "Âge image {} ms · relevé il y a {} s", "es": "Edad del cuadro {} ms · registro hace {} s"},
    "obs_sync_bad": {"zh": "画面和判断不是同一帧", "en": "Picture and judgement are not the same frame",
                     "fr": "Image et jugement ne sont pas la même image", "es": "Imagen y juicio no son el mismo cuadro"},
    "obs_error": {"zh": "出错：{}", "en": "Error: {}", "fr": "Erreur : {}", "es": "Error: {}"},
    "obs_refused": {"zh": "实时程序没有启动：{}", "en": "The live reader did not start: {}",
                    "fr": "Le lecteur en direct n'a pas démarré : {}", "es": "El lector en vivo no arrancó: {}"},
    "obs_why_busy": {"zh": "还没和小车同步，稍等", "en": "not synced with the rover yet, wait",
                     "fr": "pas encore synchronisé, patientez", "es": "aún sin sincronizar, espera"},
    "obs_why_talk": {"zh": "正在对话，对话结束后自动打开", "en": "Talk is running; it opens after the talk",
                     "fr": "conversation en cours ; après elle", "es": "hay una conversación; se abre después"},
    "obs_why_link": {"zh": "小车没有连上，会自己连回来", "en": "rover not connected; it comes back by itself",
                     "fr": "rover déconnecté ; il revient seul", "es": "rover sin conexión; vuelve solo"},
    "obs_why_diag_running": {"zh": "影子诊断正在运行，结束后自动打开", "en": "the shadow check is running; it opens after it",
                             "fr": "le test ombre tourne ; après lui", "es": "la prueba sombra está en curso"},
    "obs_why_diag_unsafe": {"zh": "没能确认遥控已关闭，所以不读画面", "en": "remote control not proven off, so no picture",
                            "fr": "commande à distance non prouvée coupée", "es": "control remoto sin confirmar apagado"},
    "obs_why_gate": {"zh": "现在不能读画面", "en": "the picture cannot be read now", "fr": "image illisible pour l'instant",
                     "es": "la imagen no se puede leer ahora"},
    "obs_awake": {"zh": "观察时屏幕保持常亮", "en": "The screen stays on while observing",
                  "fr": "L'écran reste allumé pendant l'observation", "es": "La pantalla sigue encendida al observar"},
}
home_theme.STRINGS.update(STRINGS)
WORDS = ("busy", "talk", "link", "diag_running", "diag_unsafe", "gate")     # tinyrover_live.Starter.check's words


def token(text, limit=40):
    return "".join(c if c.isascii() and (c.isalnum() or c == "_") else "_" for c in str(text))[:limit] or "none"


class ReadOnlyLink:
    """What tinyrover_live.Starter reads from (S._READY, home, store(), run, get): the station's loopback console by GET
    of READS only, and no post. `run` starts the worker's transient unit (systemd-run); it is not a station client."""

    def __init__(self, home, station=None, store=None, run=subprocess.run):
        if station is None:
            import tinyrover_station as station
        self.S, self.home, self.run, self._store = station, Path(home), run, store

    def store(self):
        if self._store is not None:
            return self._store()
        import tinyrover_service as T
        return T.store(self.home)

    def get(self, path, ui_token, timeout=3):
        if path not in READS:
            raise PermissionError("observe is read only: " + str(path)[:32])
        return self.S.console_get(path, ui_token, timeout)


class ObservePanel:
    """The page: draws tinyrover_live's FRAME record, restarts the worker when it is gone. Taps: Back only."""

    def __init__(self, home, *, link=None, read=None, start=None, publish=None, awake=None, mono=time.monotonic,
                 threads=True, log=None):
        self.home, self.mono, self.threads = Path(home), mono, threads
        self.link = link            # ReadOnlyLink, made on first open
        self.read, self.start, self.publish, self.awake = read, start, publish, awake     # injectable for tests
        self.log = log or (lambda text: print(text, flush=True))
        self.open, self.live, self.thread = False, None, None
        self.tried = self.published = None
        self.why = None             # (Starter word, the gate's own reason) of the last refused start
        self.error = None           # "where:ExceptionName" of the last failure, None once a read works again
        self.logged_error = None
        self.live_runs = None       # learn_panel.LearnPanel.picture's cache
        self.frames = 0
        self.local = None

    # learn_panel's drawing helpers, shared as they are
    picture = P.LearnPanel.picture
    lines = P.LearnPanel.lines

    # ---- open / close
    def show(self):
        self.open, self.live, self.tried, self.why, self.error, self.local = True, {"loading": True}, None, None, None, None
        self.frames, self.live_runs = 0, None
        self.hold(self.mono())
        self.log("DECKAI_TINYROVER_OBSERVE open")
        if not self.threads:
            self.step(self.mono())
        elif self.thread is None or not self.thread.is_alive():
            self.thread = threading.Thread(target=self.loop, daemon=True, name="tinyrover-observe")
            self.thread.start()

    def leave(self):
        if not self.open:
            return
        self.open, self.live, self.live_runs = False, None, None
        self.release()
        self.log(f"DECKAI_TINYROVER_OBSERVE close frames={self.frames}")

    def hold(self, now):
        try:
            if self.awake is not None:
                self.awake(True)
            else:
                import home_screen
                home_screen.keep_awake(AWAKE_NAME, self.mono() + AWAKE_HOLD)   # Home's loop: monotonic too
        except Exception as exc:  # noqa: BLE001 - a Home without the screen thread: nothing to hold
            self.fail("awake", exc)

    def release(self):
        try:
            if self.awake is not None:
                self.awake(False)
            else:
                import home_screen
                home_screen.let_sleep(AWAKE_NAME)
        except Exception:  # noqa: BLE001
            pass

    # ---- reading
    def fail(self, where, exc):
        self.error = where + ":" + token(type(exc).__name__, 24)
        if self.error != self.logged_error:
            self.logged_error = self.error
            self.log("DECKAI_TINYROVER_OBSERVE error=" + self.error)

    def step(self, now):
        """One read of the worker's record; the worker started again when it is gone, at most every LIVE_RESTART s.
        Never raises: every failure is on the page and, once per change, in the log."""
        import tinyrover_live as L
        folder = L.live_dir() if self.read is None else None
        if self.link is None and (self.start is None or self.publish is None):
            self.link = ReadOnlyLink(self.home)
        if folder is not None:
            try:
                L.touch(folder)
            except Exception as exc:  # noqa: BLE001
                self.fail("watch", exc)
            if self.published is None or now - self.published >= L.POINTER_EVERY:
                self.published = now        # approve and roll back reach the worker within seconds
                try:
                    (self.publish or (lambda: L.publish(self.link.store(), folder)))()
                except Exception as exc:  # noqa: BLE001
                    self.fail("model", exc)
        try:
            snap = self.read() if self.read is not None else L.read(folder)
        except Exception as exc:  # noqa: BLE001
            snap = {"missing": True}
            self.fail("read", exc)
        else:
            if self.error and self.error.startswith("read:"):
                self.error = None
        if P.live_marker(snap) == "gone" and (self.tried is None or now - self.tried >= P.LIVE_RESTART):
            self.tried = now
            try:
                word = (self.start or L.Starter(self.link))()
                refused = getattr(L, "_REFUSED", None)
                self.why = None if word is None else (word, refused[1] if refused and refused[0] == word else None)
                if word is None and self.error and self.error.startswith("start:"):
                    self.error = None
            except Exception as exc:  # noqa: BLE001
                self.fail("start", exc)
        elif P.live_marker(snap) == "live":
            self.why = None
        meta = snap.get("meta") or {}
        old = ((self.live or {}).get("meta") or {}).get("n")
        if meta.get("n") is not None and meta.get("n") != old:
            self.frames += 1
        if self.open:
            self.live = snap
        return snap

    def loop(self):
        while self.open:
            self.step(self.mono())
            time.sleep(REFRESH)

    # ---- the Home's calls
    def key(self):
        live = self.live or {}
        meta = live.get("meta") or {}
        mark = P.live_marker(live)
        return (mark, meta.get("n"), meta.get("status"), meta.get("filter"), meta.get("stalls"), meta.get("recoveries"),
                self.why, self.error, int(live.get("age") or 0) if mark != "live" else 0, meta.get("model_sha256"),
                meta.get("model_why"), meta.get("model_review_seq"), self.local is not None)

    def poll(self, now):
        """True when the screen must be drawn again. Renews the screen hold: the Home polls only a page it draws."""
        if self.open:
            self.hold(now)
        if self.local is not None and now >= self.local:
            self.local = None
        key = self.key()
        changed, self.shown = key != getattr(self, "shown", None), key
        return changed

    def controls(self):
        return ((CLOSE, ("close", None)),)

    def act(self, tap, now, *, local=True):
        """Back is the only tap. Nothing here reaches the rover."""
        if not local:
            self.local = now + P.CONFIRM_SECONDS
            return True
        if tap and tap[0] == "close":
            self.leave()
            return True
        return False

    # ---- drawing
    def why_text(self, say):
        word, why = self.why
        key = "obs_why_" + str(word)
        text = say(key) if key in STRINGS else str(word)
        return P.fill_in(say("obs_refused"), text + (" · " + token(why, 32) if why and why != word else ""))

    def render(self, put, fill, say, width_of, c):
        p = home_theme.roles(home_theme.theme_of(c.get("ink")))
        home_theme.shape(fill, *PAGE, home_theme.RADIUS["card"], p["chip"], p["card"])
        home_theme.button(fill, lambda tx, ty, text, size, color: put(tx, ty, text, size, color, 48), width_of, CLOSE,
                          say("learn_close"), theme=home_theme.theme_of(c.get("ink")), role="secondary",
                          under="card", names=c, glyph="back")
        live = self.live or {"loading": True}
        meta = live.get("meta") or {}
        mark = P.live_marker(live)
        act = lambda a: say("learn_diag_" + a) if a in P.DIAG_ORDER else P.short(a)
        put(80, 240, say("obs_title"), 16, c["muted"], 80)
        x0, y0 = P.LIVE_PIC
        w, h = meta.get("w") or 160, meta.get("h") or 120
        pixels = live.get("pixels")
        if pixels:
            picture = meta.get("picture") or {}
            self.picture(fill, pixels, w, h, dim=mark != "live",
                         key=(meta.get("run"), picture.get("seq"), picture.get("session"), picture.get("wall")))
        else:
            fill(x0, y0, w * P.LIVE_SCALE, h * P.LIVE_SCALE, c["soft"])
            put(x0 + 20, y0 + 20, say("learn_loading" if live.get("loading") else "learn_live_no_picture"), 16,
                c["muted"], 40)
        tag = {"live": "learn_live_tag_live", "stale": "learn_live_tag_stale"}.get(mark, "learn_live_tag_offline")
        put(x0, y0 + h * P.LIVE_SCALE + 14, say(tag), 28, c["green"] if mark == "live" else c["red"], 24)
        put(x0, y0 + h * P.LIVE_SCALE + 52, say("obs_awake"), 16, c["muted"], 60)
        shown = meta.get("shown") if mark == "live" else "STOP"     # an old record never shows a move
        y = self.lines(put, width_of, P.LIVE_X, y0, P.LIVE_W, [(P.fill_in(say("learn_live_shown"), act(shown or "STOP")),
                                                                c["ink"] if mark == "live" else c["muted"])], 38, 28)
        rows = []
        why = meta.get("filter") if mark == "live" else {"stale": "stale"}.get(mark, "offline")
        if why == "low_conf":
            rows.append((P.fill_in(say("learn_live_filter_low_conf"), P.percent(meta.get("confidence_threshold"))),
                         c["accent"]))
        elif why:
            rows.append((say("learn_live_filter_" + why), c["red"] if why in ("stale", "offline") else c["accent"]))
        else:
            rows.append((say("learn_live_pass"), c["green"]))
        if meta.get("raw_top1"):
            rows.append((P.fill_in(say("learn_live_raw"), act(meta.get("raw_top1")), P.percent(meta.get("conf"))),
                         c["ink"]))
        probs, actions = meta.get("probs"), meta.get("actions")
        if isinstance(probs, list) and isinstance(actions, list) and len(probs) == len(actions):
            table = dict(zip(actions, probs))
            parts = [f"{act(a)} {P.percent(table[a])}" for a in P.DIAG_ORDER if a in table]
            for i in range(0, len(parts), 3):
                rows.append(((P.fill_in(say("obs_probs"), "") if i == 0 else "") + " · ".join(parts[i:i + 3]),
                             c["ink"]))
        if meta.get("seq") is not None:
            rows.append((P.fill_in(say("learn_live_frame"), P.short(meta.get("seq")), P.short(meta.get("n")),
                                   P.short(meta.get("session"))), c["ink"]))
            picture = meta.get("picture") or {}
            if pixels and (picture.get("seq"), picture.get("session")) != (meta.get("seq"), meta.get("session")):
                rows.append((say("obs_sync_bad"), c["red"]))
        if meta:
            frame_ms = meta.get("frame_age_ms")
            rows.append((P.fill_in(say("obs_age"), "-" if frame_ms is None else round(frame_ms),
                                   "-" if live.get("age") is None else max(0, int(live["age"]))), c["muted"]))
            if meta.get("hash_ok") is not None:
                rows.append((say("learn_diag_hash_ok" if meta.get("hash_ok") else "learn_diag_hash_bad"),
                             c["green"] if meta.get("hash_ok") else c["red"]))
            rows.append((P.fill_in(say("learn_live_drops"), meta.get("stalls", 0), meta.get("recoveries", 0)),
                         c["muted"]))
        rows.extend(P.LearnPanel.live_model(say, meta, c))
        if mark == "gone" and not self.why:
            rows.append((say("learn_live_gone"), c["red"]))
        if self.why:
            rows.append((self.why_text(say), c["red"]))
        if self.error:
            rows.append((P.fill_in(say("obs_error"), self.error), c["red"]))
        if self.local is not None:
            rows.append((say("learn_why_local"), c["red"]))
        self.lines(put, width_of, P.LIVE_X, y + 4, P.LIVE_W, rows, STEP)
