"""Settings -> Models: pinned model rows, storage, and two-tap download confirmation.

Only a hand on the Deck (screen touch or its built-in controller) can arm and
confirm. The first tap freezes a ticket for the exact signed pin; the second
tap on the same button within CONFIRM_SECONDS starts the download unit. Any
other tap, leaving the screen, or the timeout disarms it.
"""
import os
from pathlib import Path
import time

import home_theme as T
import learn_panel
import tinyrover_menu
from wifi_panel import contains

MODELS_CARD = (356, 392, 868, 72)  # Settings > About: the row that opens Settings -> Models
# Hit boxes are at least T.MIN_HIT (48): rows every 46 px, each control a 48 px band from 1 px above it (bands
# overlap by 2 px, the upper row wins), drawn T.HEIGHT["compact"] tall; the LAN strip fits the card (to y 780).
ROW_TOP, ROW_HEIGHT = 214, 46
BUTTON = (1032, -1, 184, 48)        # inside a row
# SSD | SD card, inside a row, only when both copies are present and verified: one tap picks where the model runs from.
SOURCE_BUTTONS = {"ssd": (836, -1, 90, 48), "sd": (930, -1, 90, 48)}
SSD_BUTTON = (1032, 164, 184, 48)   # "Use SSD" / "Retry SSD" / "Reset SSD" beside the storage lines
# Left column only: x 64..SIDE_RIGHT. The status note keeps its place at (560, 184), where the
# walkthrough reads it ("下载失败 · …", progress, "下载完成，已校验").
STORAGE_Y, SSD_REASON_Y, SIDE_RIGHT = 168, 191, 496
NOTE_X, NOTE_Y = 560, 184
# The first frame after opening the page must not wait for the full view or the diagnostic line.
FIRST_POLL_SECONDS = 0.3
# Settings -> Models -> LAN API (lan_api.py). The page's card is drawn on down to the screen's edge under it.
LAN_STRIP = (64, 720, 1152, 58)    # below ten models and the Muse row, inside the card
LAN_BUTTON = (1032, 725, 184, 48)
PAIR_BUTTON = (836, 725, 184, 48)   # TinyRover pairing, in the LAN strip; only when Stage A passed and the key exists
PAIR_NOTE_SECONDS = 60              # a finished pairing keeps its result this long
CONFIRM_SECONDS = 6
POLL_SECONDS = 1.0
# No status from the fetch unit this long after the second tap: it never ran, and the screen says so.
START_SECONDS = 20
# After "Retry SSD", until the root mount's status.json "at" >= the tap or this long, the poll reads only that
# /run file (2026-12-20: a full view during the mount held input 15 s).
RETRY_WAIT_SECONDS = 35
SLOW_POLL_MS = 500  # a poll slower than this prints DECKAI_MODELS_SLOW with its parts
REASONS = {
    "external_power_required": "reason_power", "not_enough_space": "reason_space",
    "voice_worker_active_or_unverified": "reason_voice", "stock_valve_unavailable": "reason_thermal",
    "stock_fan_feedback_unready": "reason_thermal", "download_temperature_unready": "reason_thermal",
    "temperature_limit": "reason_thermal", "thermal_reading_stale": "reason_thermal",
    "invalid_thermal_feedback": "reason_thermal", "fan_feedback_invalid": "reason_thermal",
    "network": "reason_network", "deadline": "reason_network", "unexpected_model_download_redirect": "reason_network",
    "hash_or_size_mismatch": "reason_mismatch", "busy": "reason_busy", "interrupted": "reason_stopped",
    "stopped": "reason_stopped", "model_download_deadline": "reason_network",
    "release_unverified": "reason_release", "home_changed_or_ticket_stale": "reason_release",
    "safe_mode": "reason_release", "ticket_used": "reason_release", "model_not_pinned": "reason_release",
    "check_failed": "reason_check", "storage_unavailable": "reason_storage",
    "model_store_not_on_selected_device": "reason_storage", "model_directory_not_on_sd": "reason_storage",
}


# Superseded sets that sd_model_cleanup takes off the microSD (its SETS): they are never downloaded to it again.
SSD_ONLY = ("whisper-tiny", "whisper-base", "smolvlm2", "cosyvoice3")


def ssd_only(view, row):
    """True when this row has nothing to offer now: gone from the microSD, and the SSD is not in use."""
    return row["alias"] in SSD_ONLY and row["state"] == "absent" and view.get("storage") != "ssd"


LAN_STATES = ("starting", "no_wifi", "not_private_network", "port_busy", "no_runtime", "stopped")

# Why the SSD is not in use (model_storage.ssd_store / select, model_fetch.view): say() keys.
SSD_REASONS = {
    "steamos_home_not_enrolled": "ssd_not_enrolled",
    "steamos_home_enrollment_invalid": "ssd_enrollment_invalid",
    "steamos_home_enrollment_not_private": "ssd_enrollment_not_private",
    "steamos_home_enrollment_stale": "ssd_enrollment_stale",
    "steamos_home_not_internal_nvme_partition": "ssd_not_nvme",
    "steamos_home_not_mounted": "ssd_not_mounted",
    "steamos_home_mount_unsafe": "ssd_mount_unsafe",
    "steamos_home_folder_not_owned": "ssd_folder_not_owned",
    "steamos_home_unavailable": "ssd_unavailable",
    "storage_unavailable": "ssd_storage_check_failed",
}
# What the root mount step (model_storage.mount, /run/deckai-model-ssd/status.json) refused.
MOUNT_REASONS = {
    "steamos_home_needs_recovery": "mount_shutdown_steamos", "steamos_home_not_clean": "mount_shutdown_steamos",
    "steamos_home_uuid_mismatch": "mount_partition_differs", "steamos_home_label_mismatch": "mount_partition_differs",
    "steamos_home_device_missing": "mount_device_missing", "steamos_home_not_ext4": "mount_not_ext4",
    "steamos_home_not_internal_nvme_partition": "mount_not_nvme",
    "steamos_home_enrollment_invalid": "mount_enrollment_invalid",
    "steamos_home_enrollment_not_private": "mount_enrollment_invalid",
    "steamos_home_uuid_invalid": "mount_enrollment_invalid",
    "model_store_mount_point_busy": "mount_point_busy", "steamos_home_mounted_elsewhere": "mount_elsewhere",
    "model_store_mount_point_invalid": "mount_point_missing", "model_store_mount_point_missing": "mount_point_missing",
    "steamos_deck_home_missing": "mount_deck_home_missing",
    "steamos_folder_not_a_directory": "mount_folder_not_directory",
    "steamos_folder_owner_differs": "mount_owner_differs",
    "steamos_home_mount_command_failed": "mount_command_failed", "owner_user_missing": "mount_owner_differs",
}


def raw_code(code):
    return code if isinstance(code, str) and code.isascii() and code else "unknown"


def ssd_reason_text(say, view):
    """The line under the storage line when the SSD is not in use, or None while it is."""
    if view.get("storage") == "ssd":
        return None
    reason = view.get("ssd_reason")
    if reason is None:
        return None
    mount = view.get("mount")
    action = view.get("ssd_action")
    if reason == "steamos_home_not_enrolled":
        return say("ssd_not_enrolled" if view.get("ssd_candidate") else "ssd_no_candidate")
    if action == "retry" and reason == "steamos_home_not_mounted":
        # The root step's own answer is the useful one; an older root helper writes none.
        if mount is None:
            return say("ssd_not_mounted") + " · " + say("mount_unknown")
        if mount.get("state") == "refused":
            code = mount.get("reason")
            return say("mount_refused") + (say(MOUNT_REASONS[code]) if code in MOUNT_REASONS else raw_code(code))
        return say("ssd_not_mounted") + " · " + say("mount_" + mount["state"])
    return say(SSD_REASONS[reason]) if reason in SSD_REASONS else say("ssd_off") + " · " + raw_code(reason)


def fit(text, width_of, width, size=16):
    """`text`, cut with "…" so it ends within `width` pixels (the left column never reaches the note)."""
    if width_of(text, size) <= width:
        return text
    while text and width_of(text + "…", size) > width:
        text = text[:-1]
    return text.rstrip(" ·") + "…"


def space_text(say, view, row):
    """SD 卡空间不足：需要 3.2 GB（含保留 1.0 GB），剩余 1.1 GB — the store, what is needed, what is free."""
    free, keep = view.get("free"), view.get("reserve")
    keep = 1 << 30 if keep is None else keep  # model_fetch.RESERVE, the SD store's reserve
    store = say("store_ssd" if view.get("storage") == "ssd" else "store_sd")
    if free is None or row is None:
        return say("reason_space")
    text = (say("space_short").replace("{store}", store).replace("{need}", size_text(row["peak"] + keep))
            .replace("{keep}", size_text(keep)).replace("{free}", size_text(free)))
    return text


def reason_text(say, code):
    """The screen words for a BLOCKED code; an unmapped code is shown as itself after "Blocked"."""
    if code in REASONS:
        return say(REASONS[code])
    if isinstance(code, str) and code.startswith(("steamos_", "home_not_on_sd", "model_store_")):
        return say("reason_storage")
    return say("reason_blocked") + (" · " + code if isinstance(code, str) and code.isascii() and code else "")


def progress_text(say, status):
    """Downloading 45% · 150 MB / 322 MB from model-fetch-status.json; Checking files before and after."""
    total, done = status.get("total") or 0, status.get("done") or 0
    if status.get("state") != "RUNNING" or not total or done >= total:
        return say("checking_files")
    return say("downloading") + f" {int(100 * done / total)}% · {size_text(done)} / {size_text(total)}"


def size_text(n):
    if n <= 0:
        return "0 MB"
    return f"{n / (1 << 30):.1f} GB" if n >= 1 << 30 else f"{max(1, round(n / (1 << 20)))} MB"


SSD_LOG_SECONDS = 60  # repeated while Settings -> Models is open, so the lead can capture it
_ssd_logged = None  # monotonic time of the last DECKAI_MODEL_SSD line


def _names(path, limit=12, skip=()):
    """Up to `limit` sorted entry names of `path`, each [A-Za-z0-9_.-] and at most 24 chars."""
    import re
    try:
        names = sorted(n for n in os.listdir(path) if not n.startswith(skip))
    except OSError as exc:
        import errno
        return "err:" + errno.errorcode.get(exc.errno, "unknown")
    return ",".join(re.sub(r"[^A-Za-z0-9_.-]", "_", n)[:24] for n in names[:limit]) or "none"


def ssd_diagnostic_line(home, by_label=Path("/dev/disk/by-label"), by_uuid=Path("/dev/disk/by-uuid"),
                        sys_block=Path("/sys/block")):
    """One ASCII line (<= 300 bytes) saying why "Use SSD" is or is not offered. No UUIDs."""
    import re
    import model_storage as S
    _, reason = S.discover_reason(by_label, by_uuid)
    try:
        why = S.select(home)[3] or "ssd_in_use"
    except Exception as exc:  # e.g. home_not_on_sd: a categorical StorageError code
        why = exc.args[0] if isinstance(exc, S.StorageError) and exc.args and isinstance(exc.args[0], str) \
            else type(exc).__name__
    why = re.sub(r"[^A-Za-z0-9_.:-]", "_", why)[:48]
    # select= first: the button is offered only when it is steamos_home_not_enrolled.
    # loop/ram/zram devices are skipped so the disks (nvme*, mmcblk*, sd*) always fit in the 12.
    status = S.mount_status()  # None: no root result (not run yet, or an older root helper)
    mount = "unknown" if status is None else status["state"] + (":" + status["reason"] if status["reason"] else "")
    head = f"DECKAI_MODEL_SSD reason={reason} select={why} mount={mount[:72]} labels="
    tail = " blocks=" + _names(sys_block, skip=("loop", "ram", "zram"))
    labels = _names(by_label)[:max(0, 300 - len(head) - len(tail))]  # long labels give way to blocks=
    return (head + labels + tail)[:300]


def log_ssd_diagnostic(home, now=None, force=False):
    """Print the DECKAI_MODEL_SSD line at most once per SSD_LOG_SECONDS (force: Home start)."""
    global _ssd_logged
    now = time.monotonic() if now is None else now
    if not force and _ssd_logged is not None and now - _ssd_logged < SSD_LOG_SECONDS:
        return None
    _ssd_logged = now
    try:
        line = ssd_diagnostic_line(home)
    except Exception as exc:  # Home must keep running
        line = f"DECKAI_MODEL_SSD reason=diagnostic_failed:{type(exc).__name__}"
    print(line, flush=True)
    return line


class ModelsPanel:
    def __init__(self, home=None, release=None, invocation=None, launcher=None, backend=None, lan=None,
                 rover=None):
        self.home = Path.home() if home is None else Path(home)
        self.release = os.environ.get("DECKAI_RELEASE_ID", "") if release is None else release
        self.invocation = os.environ.get("INVOCATION_ID", "") if invocation is None else invocation
        self.launcher = launcher
        self.backend = backend  # the model_fetch module, imported on first use
        self.lan = lan          # the lan_api module, imported on first use
        self.lan_view = None
        self.rover = rover      # the tinyrover_station module, imported on first use
        self.muse = None        # muse_panel.MusePanel from the first poll of a release that carries it
        self.pair_ready = False
        self.pairing = None     # rover_ble.Pairing while one runs or its result is shown
        self.pairing_until = 0.0
        self.learn = learn_panel.LearnPanel(self.home)  # Teach the rover: its own page over this one
        # 小车: Drive / Observe / Learn, always there (owner requirement 1); Learn is self.learn as it was.
        self.menu = tinyrover_menu.RoverMenu(self.home, self.learn)
        self.view = None
        self.armed = None        # (target, ticket or uuid, deadline)
        self.message = None
        self.started = None      # (status when the fetch was submitted, deadline) until the unit reports
        self.next_poll = 0.0
        self.space_alias = None  # the row a "not enough space" note is about
        self.retry = None        # (wall-clock second of the Retry tap, monotonic deadline) while waiting
        self.colors = {}
        self.sources = {}        # alias -> {"ssd": bool, "sd": bool, "from": "ssd"|"sd"|None} (model_storage.copies)

    def refresh_sources(self):
        """Which store holds a verified copy of each model, and the one it runs from (the owner's choice first)."""
        import model_storage as S
        pins = self.module().catalog()
        choices = S.source_choices(self.home)
        out = {}
        for row in (self.view or {}).get("rows", []):
            pin = pins.get(row["alias"])
            try:
                found = S.copies(self.home, pin["path"], S.set_check(pin), pin["kind"] != "file")
            except Exception:  # a row it cannot check shows as before
                continue
            order = ("sd", "ssd") if choices.get(row["alias"]) == "sd" else ("ssd", "sd")
            out[row["alias"]] = {"ssd": found["ssd"] is not None, "sd": found["sd"] is not None,
                                 "from": next((k for k in order if found[k] is not None), None)}
        self.sources = out

    def module(self):
        if self.backend is None:
            import model_fetch
            self.backend = model_fetch
        return self.backend

    def lan_module(self):
        if self.lan is None:
            import lan_api
            self.lan = lan_api
        return self.lan

    def rover_module(self):
        if self.rover is None:
            import tinyrover_station
            self.rover = tinyrover_station
        return self.rover

    def key(self):
        if self.learn.open:
            return self.learn.key()
        if self.menu.open:
            return self.menu.key()
        armed = self.armed[0] if self.armed else None
        return (repr(self.view), repr(self.sources), repr(self.lan_view), armed, self.message, self.pair_ready,
                None if self.pairing is None else (self.pairing.state, self.pairing.number),
                None if self.muse is None else self.muse.key())

    def enter(self):
        """Show the page now; the full view and the DECKAI_MODEL_SSD line follow after the first frame."""
        now = time.monotonic()
        if self.view is None:
            try:
                self.view = self.module().view(self.home, quick=True)
            except Exception:  # the next poll shows the screen as unavailable
                self.view = None
        if self.lan_view is None:
            try:
                self.lan_view = self.lan_module().view(self.home)
            except Exception:
                self.lan_view = None
        self.next_poll = now + FIRST_POLL_SECONDS
        return True

    def leave(self):
        self.menu.leave()   # closes the Learn, Observe and Drive pages too
        self.armed = None
        self.message = None
        self.close_pairing()
        if self.muse is not None:
            self.muse.open = False  # connecting goes on; its page is back when the screen is

    def close_pairing(self):
        if self.pairing is not None:
            self.pairing.close()
        self.pairing = None

    def pairing_note(self):
        """The running or finished pairing speaks through the page's note line."""
        note = "tr_" + self.pairing.state
        if note == self.message:
            return False
        self.message = note
        return True

    def poll(self, now):
        if self.learn.open:
            return self.learn.poll(now)
        if self.menu.open:
            return self.menu.poll(now)
        changed = False
        if self.armed and now >= self.armed[2]:
            self.armed = None
            changed = True
        if self.pairing is not None:
            changed = self.pairing_note() or changed
            if self.pairing.busy:
                self.pairing_until = now + PAIR_NOTE_SECONDS
            elif now >= self.pairing_until:
                self.close_pairing()
                self.message = None
                changed = True
        if now < self.next_poll:
            return changed
        self.next_poll = now + POLL_SECONDS
        if self.retry is not None:
            if now < self.retry[1] and not self.root_answered(self.retry[0]):
                return changed  # the root mount is still running: no storage I/O on this thread
            self.retry = None
        started = time.monotonic()
        log_ssd_diagnostic(self.home, now)  # at most once per SSD_LOG_SECONDS while the panel is open
        diag = time.monotonic()
        try:
            view = self.module().view(self.home)
        except Exception:  # Home must keep running; show the screen as unavailable.
            view = {"storage": None, "free": None, "rows": [], "power": False, "status": None,
                    "ssd_reason": "storage_unavailable", "ssd_candidate": None}
        viewed = time.monotonic()
        if view != self.view or not self.sources:
            self.view = view
            try:
                self.refresh_sources()
            except Exception:
                self.sources = {}
            changed = True
        try:
            lan = self.lan_module().view(self.home)
        except Exception:
            lan = {"enabled": False, "key": None, "state": "off", "address": None, "port": None}
        if lan != self.lan_view:
            self.lan_view = lan
            changed = True
        try:
            ready = bool(self.rover_module().pairing_ready())
        except Exception:
            ready = False
        if ready != self.pair_ready:
            self.pair_ready = ready
            if not ready:
                self.close_pairing()
            changed = True
        changed = self.poll_muse(now) or changed
        done = time.monotonic()
        if (done - started) * 1000 >= SLOW_POLL_MS:
            print(f"DECKAI_MODELS_SLOW diag_ms={(diag - started) * 1000:.0f} view_ms={(viewed - diag) * 1000:.0f} "
                  f"lan_ms={(done - viewed) * 1000:.0f}", flush=True)
        if self.started is not None:
            if (view.get("status") or None) != self.started[0]:
                self.started = None  # the unit reported: its own state and reason show from now on
                if self.message == "requested":
                    self.message = None
                changed = True
            elif now >= self.started[1]:
                self.started = None
                self.message = "reason_not_started"
                print("DECKAI_MODEL_FETCH_UI not-started no-status", flush=True)
                changed = True
        return changed

    def poll_muse(self, now):
        try:
            if self.muse is None:
                import muse_panel
                panel = muse_panel.MusePanel(self.home, self.release)
                panel.poll(now)
                self.muse = panel
                return True
            return self.muse.poll(now)
        except Exception:  # no Muse in this release, or its state is unreadable: the page goes on without it
            return False

    def muse_row(self):
        """(top of the Muse row, its button), below the model rows; None without Muse."""
        if self.muse is None:
            return None
        y = ROW_TOP + len(self.view["rows"]) * ROW_HEIGHT
        return y, (BUTTON[0], y + BUTTON[1], BUTTON[2], BUTTON[3])

    def root_answered(self, since):
        """The root step wrote a result at or after `since` (one small read of /run, never the SSD)."""
        try:
            import model_storage
            status = model_storage.mount_status()
        except Exception:  # unreadable: wait for the deadline
            return False
        return status is not None and status["at"] >= since

    def controls(self):
        if self.learn.open:
            return self.learn.controls()
        if self.menu.open:
            return self.menu.controls()
        if not self.view:
            return ()
        if self.muse is not None and self.muse.open:
            return self.muse.controls()
        out = []
        if self.view.get("ssd_candidate"):
            out.append((SSD_BUTTON, ("ssd", self.view["ssd_candidate"])))
        elif self.view.get("ssd_action") in ("retry", "reset"):
            out.append((SSD_BUTTON, ("ssd_" + self.view["ssd_action"], None)))
        else:  # 小车, whenever the SSD button is not there (TinyRover needs the SSD; pinned Home 435d's healthcheck
            # counts rows + 2 with an SSD candidate, so the entry never adds a control beside that button)
            out.append((learn_panel.ENTRY, ("rover", ("open", None))))
        bx, by, bw, bh = BUTTON
        for i, row in enumerate(self.view["rows"]):
            y = ROW_TOP + i * ROW_HEIGHT
            # One control per row: Home 435d's --healthcheck counts rows + 2. A set that needs the SSD gets a
            # disabled "需要 SSD" button that starts nothing.
            out.append(((bx, y + by, bw, bh), ("needs_ssd" if ssd_only(self.view, row) else "fetch", row["alias"])))
            found = self.sources.get(row["alias"]) or {}
            if found.get("ssd") and found.get("sd"):
                for kind, (sx, sy, sw, sh) in SOURCE_BUTTONS.items():
                    out.append(((sx, y + sy, sw, sh), ("source", (row["alias"], kind))))
        if self.muse is not None:
            out.append((self.muse_row()[1], ("muse", "row")))
        if self.pairing is None:  # while the pairing is shown the LAN button is not drawn, so it is not hit
            out.append((LAN_BUTTON, ("lan", None)))
        elif self.pairing.state == "compare":
            out.append((LAN_BUTTON, ("pair_yes", None)))
        if self.pair_ready:
            out.append((PAIR_BUTTON, ("pair", None)))
        return tuple(out)

    def hit(self, x, y):
        for box, action in self.controls():
            if contains(box, x, y):
                return action
        return None

    def running(self):
        status = (self.view or {}).get("status") or {}
        return status.get("state") in ("CHECKING", "RUNNING")

    def act(self, action, *, local=True, now=None):
        """First tap arms, second tap on the same control confirms. Remote input never acts."""
        now = time.monotonic() if now is None else now
        if action is None:
            self.armed = None
            return False
        if action[0] == "learn" and self.learn.open:
            return self.learn.act(action[1], now, local=local)
        if action[0] == "rover" and self.menu.open:
            return self.menu.act(action[1], now, local=local)
        if not local:
            self.armed = None
            self.message = "reason_local"  # a remote keyboard or another gamepad: say why nothing starts
            return True
        kind, value = action
        if kind == "needs_ssd":
            return False  # disabled: the set is downloaded only to the SSD
        if kind == "learn":
            self.close_pairing()
            self.learn.show()
            return True
        if kind == "rover":
            self.close_pairing()
            self.menu.show()
            return True
        if kind == "lan" and (self.lan_view or {}).get("enabled"):
            return self.lan_toggle(False)  # turning it off is one tap: it only closes the port
        if kind == "muse":
            self.armed = None
            self.message = self.muse.act(value, now)
            self.next_poll = now + POLL_SECONDS
            return True
        if kind == "pair":
            return self.toggle_pairing(now)
        if kind == "source":  # one tap; Talk uses it from its next start
            self.armed = None
            try:
                import model_storage
                model_storage.set_source(self.home, *value)
                self.refresh_sources()
                self.message = "source_saved"
            except Exception as exc:
                self.message = "reason_blocked"
                print(f"DECKAI_MODEL_SOURCE_UI failed {type(exc).__name__}", flush=True)
            print(f"DECKAI_MODEL_SOURCE_UI {value[0]}={value[1]} {self.message}", flush=True)
            return True
        if kind == "pair_yes":
            if self.pairing is not None:
                self.pairing.confirm(True)
                self.pairing_note()
            return True
        if self.armed and self.armed[0] == action and now < self.armed[2]:
            _, frozen, _ = self.armed
            self.armed = None
            retry_ms = None
            try:
                if kind == "lan":
                    return self.lan_toggle(True)
                if kind == "ssd":
                    import model_storage
                    model_storage.enroll(self.home, frozen)
                    self.message = "ssd_enrolled"
                elif kind == "ssd_retry":
                    import model_storage
                    since = int(time.time())
                    begun = time.monotonic()
                    model_storage.retrigger(self.home)  # deckai-model-ssd.path runs the root mount again
                    retry_ms = (time.monotonic() - begun) * 1000
                    self.message = "ssd_retried"
                    self.retry = (since, now + RETRY_WAIT_SECONDS)
                elif kind == "ssd_reset":
                    self.module().forget_enrollment(self.home)  # "Use SSD" is offered again
                    self.message = "ssd_reset_done"
                else:
                    self.module().submit(self.launcher, frozen)
                    self.message = "requested"
                    self.started = (((self.view or {}).get("status") or None), now + START_SECONDS)
            except Exception as exc:
                self.message = "reason_not_started" if kind == "fetch" else "reason_blocked"
                print(f"DECKAI_MODEL_FETCH_UI {kind}-failed {type(exc).__name__}", flush=True)
            if kind in ("ssd_retry", "ssd_reset"):
                extra = f" retrigger_ms={retry_ms:.0f}" if retry_ms is not None else ""
                print(f"DECKAI_MODEL_SSD_UI {kind[4:]} {self.message}{extra}", flush=True)
            # Retry: the tap's frame paints first; the next poll waits for the root result (see poll).
            self.next_poll = now + POLL_SECONDS if self.retry is not None else 0.0
            return True
        self.armed = None
        self.message = None
        if kind == "fetch":
            if self.running():
                self.message = "reason_busy"
                return True
            if not self.view.get("power"):
                self.message = "reason_power"
                return True
            row = next(r for r in self.view["rows"] if r["alias"] == value)
            free = self.view.get("free")
            keep = self.view.get("reserve", self.module().RESERVE)
            if row["state"] == "absent" and free is not None and free - row["peak"] < keep:
                self.message = "reason_space"
                self.space_alias = value
                return True
            try:
                frozen = self.module().ticket(self.release, self.invocation, value)
            except Exception as exc:
                self.message = "reason_release"  # no managed Home release or invocation to bind the ticket to
                print(f"DECKAI_MODEL_FETCH_UI ticket-failed {type(exc).__name__}", flush=True)
                return True
        else:
            frozen = value
        self.armed = (action, frozen, now + CONFIRM_SECONDS)
        return True

    def toggle_pairing(self, now):
        """One tap starts looking for the CoreS3; a tap while it runs cancels. The pairing thread checks the gate."""
        self.armed = None
        if self.pairing is not None and self.pairing.busy:
            self.close_pairing()
            self.message = None
            return True
        import rover_ble
        self.pairing = rover_ble.Pairing(lambda: self.rover_module().reveal(self.home, self.launcher)).start()
        self.pairing_until = now + PAIR_NOTE_SECONDS
        self.pairing_note()
        return True

    def lan_toggle(self, on):
        """Save the toggle, then start or stop deckai-lan-api.service to match it."""
        self.armed = None
        lan = self.lan_module()
        try:
            lan.set_enabled(self.home, on)
            lan.sync(self.home, self.launcher, self.release)
            self.message = "lan_on" if on else "lan_off"
        except Exception as exc:
            self.message = "reason_lan"
            print(f"DECKAI_LAN_API_UI toggle-failed {type(exc).__name__}", flush=True)
        print(f"DECKAI_LAN_API_UI {'on' if on else 'off'}", flush=True)
        self.next_poll = 0.0
        return True

    def kit(self, put, fill, width_of):
        """The page's theme, and button(box, label, ...) through home_theme's one control."""
        c = self.colors
        theme = T.theme_of(c.get("ink"))

        def text(x, y, value, size, color):
            put(x, y, value, size, color, 48)

        def button(box, label, **options):
            options.setdefault("under", "chip" if box[1] >= ROW_TOP - 1 else "card")    # rows and the LAN strip
            return T.button(fill, text, width_of, box, label, theme=theme, names=c, **options)
        return theme, button

    def render(self, put, fill, say, width_of):
        c = self.colors
        if self.learn.open:
            return self.learn.render(put, fill, say, width_of, c)
        if self.menu.open:
            return self.menu.render(put, fill, say, width_of, c)
        theme, button = self.kit(put, fill, width_of)
        p = T.roles(theme)
        view = self.view or {"rows": [], "storage": None, "free": None}
        kind, free = view.get("storage"), view.get("free")
        if kind in ("ssd", "sd") and free is not None:
            line = say("storage_" + kind + "_free").replace("{}", size_text(free))
        else:
            line = {"ssd": say("storage_ssd"), "sd": say("storage_sd")}.get(kind, say("storage_none"))
        put(64, STORAGE_Y, fit(line, width_of, SIDE_RIGHT - 64), 16, c["muted"], 40)
        status = view.get("status") or {}
        why = ssd_reason_text(say, view)
        short = self.message == "reason_space" or (
            not self.message and status.get("state") == "BLOCKED" and status.get("reason") == "not_enough_space")
        if why and short and width_of(why + " · " + say("space_ssd_hint"), 16) <= SIDE_RIGHT - 64:
            why += " · " + say("space_ssd_hint")  # the SSD has room: say how to get there
        if why:
            put(64, SSD_REASON_Y, fit(why, width_of, SIDE_RIGHT - 64), 16,
                c["red"] if short or view.get("ssd_action") else c["muted"], 64)
        rows = {row["alias"]: row for row in view["rows"]}
        titles = {alias: row["title"] for alias, row in rows.items()}
        title = titles.get(status.get("alias"), "")
        note, tone = None, c["red"]
        if self.message == "reason_space":
            note = space_text(say, view, rows.get(self.space_alias))
        elif self.message:
            note = say(self.message)
            tone = c["accent"] if self.message in ("requested", "ssd_enrolled", "ssd_retried", "ssd_reset_done",
                                                   "lan_on", "lan_off", "tr_compare", "tr_searching", "tr_pairing",
                                                   "tr_sending", "tr_saved", "muse_disconnected", "source_saved") else c["red"]
        elif status.get("state") == "BLOCKED" and status.get("reason") == "not_enough_space":
            note = say("fetch_failed") + " · " + space_text(say, view, rows.get(status.get("alias")))  # row names it
        elif status.get("state") in ("CHECKING", "RUNNING"):
            note, tone = title + " · " + progress_text(say, status), c["accent"]
        elif status.get("state") == "VERIFIED":
            note, tone = say("fetch_done") + " · " + title, c["green"]
        elif status.get("state") == "BLOCKED":
            note = say("fetch_failed") + " · " + title + ": " + reason_text(say, status.get("reason"))
        elif not view.get("power"):
            note = say("reason_power")
        if note and not (self.muse is not None and self.muse.open):
            put(NOTE_X, NOTE_Y, note, 16, tone, 60)
        ssd = next((a for _, a in self.controls() if a[0].startswith("ssd")), None) if self.view else None
        if any(a[0] == "rover" for _, a in self.controls()):
            self.learn.button(put, fill, say, width_of, c, learn_panel.ENTRY, "tr_rover_open")
        elif ssd and not (self.muse is not None and self.muse.open):
            put(NOTE_X, NOTE_Y - 24, say("tr_rover_needs_ssd"), 16, c["muted"], 40)   # why 小车 is not offered
        if ssd:
            armed = self.armed and self.armed[0][0] == ssd[0]
            button(SSD_BUTTON, say("confirm" if armed else {"ssd": "use_ssd", "ssd_retry": "retry_ssd",
                                                             "ssd_reset": "reset_ssd"}[ssd[0]]),
                   state="armed" if armed else "normal", danger=ssd[0] == "ssd_reset")
        if self.muse is not None and self.muse.open:
            return self.muse.render_page(put, fill, say, width_of, c)
        bx, by, bw, bh = BUTTON
        for i, row in enumerate(view["rows"]):
            y = ROW_TOP + i * ROW_HEIGHT
            T.shape(fill, 64, y + 1, 1152, ROW_HEIGHT - 2, T.RADIUS["card"], p["chip"], p["card"])
            put(88, row_text_y(y, row["title"]), row["title"], 16, c["ink"], 22)
            put(340, row_text_y(y, "MB"), size_text(row["bytes"]), 16, c["muted"], 12)
            state = row["state"]
            found = self.sources.get(row["alias"]) or {}
            where = {"ssd": " SSD", "sd": " SD"}.get(found.get("from") or row.get("storage"), "")
            text, tone = say("state_" + state) + (where if state != "absent" else ""), (
                c["green"] if state == "verified" else c["red"] if state == "mismatch" else c["muted"])
            if status.get("alias") == row["alias"] and status.get("state") in ("CHECKING", "RUNNING"):
                text, tone = progress_text(say, status), c["accent"]
            elif status.get("alias") == row["alias"] and status.get("state") == "BLOCKED":
                text, tone = reason_text(say, status.get("reason")), c["red"]
            if ssd_only(view, row):
                text += " · " + say("ssd_off")
                put(520, row_text_y(y, text), text, 16, tone, 44)
                button((bx, y + by, bw, bh), say("needs_ssd"), height="compact", state="disabled")
                continue
            both = found.get("ssd") and found.get("sd")
            text = fit(text, width_of, SOURCE_BUTTONS["ssd"][0] - 528) if both else text
            put(520, row_text_y(y, text), text, 16, tone, 44)
            if both:
                for source, (sx, sy, sw, sh) in SOURCE_BUTTONS.items():
                    on = found.get("from") == source
                    button((sx, y + sy, sw, sh), say("src_" + source), height="compact",
                           role="selected" if on else "secondary")
            armed = self.armed and self.armed[0] == ("fetch", row["alias"])
            busy = status.get("alias") == row["alias"] and status.get("state") in ("CHECKING", "RUNNING")
            button((bx, y + by, bw, bh), say("confirm" if armed else "verify" if state in ("installed", "verified")
                                              else "download"), height="compact",
                   state="armed" if armed else "busy" if busy else "normal")
        if self.muse is not None:
            y, box = self.muse_row()
            self.muse.render_row(put, fill, say, width_of, c, y, ROW_HEIGHT, box)
        self.render_lan(put, fill, say, width_of)

    def render_lan(self, put, fill, say, width_of):
        c = self.colors
        theme, button = self.kit(put, fill, width_of)
        p = T.roles(theme)
        lan = self.lan_view or {"enabled": False, "state": "off"}
        x, y, w, h = LAN_STRIP
        T.shape(fill, x, y + 1, w, h - 2, T.RADIUS["card"], p["chip"], p["card"])
        if self.pairing is not None:
            return self.render_pairing(put, fill, say, width_of)
        put(88, y + 6, say("lan_api"), 16, c["ink"], 22)
        state = lan.get("state") or "starting"
        if not lan.get("enabled"):
            line, tone = say("lan_off_desc"), c["muted"]
        elif state == "listening" and lan.get("address"):
            line, tone = f"http://{lan['address']}:{lan['port']}/v1", c["green"]
        else:
            line, tone = say("lan_" + state) if state in LAN_STATES else say("lan_starting"), c["accent"]
        put(340, y + 6, line, 16, tone, 60)
        if lan.get("enabled") and lan.get("open"):
            put(88, y + 29, say("lan_no_key"), 16, c["ink"], 60)  # signed "auth": "none" (lan_api)
        elif lan.get("enabled") and lan.get("key"):
            put(88, y + 29, say("lan_key") + "  " + lan["key"], 16, c["ink"], 60)
        else:
            put(88, y + 29, say("lan_hint"), 16, c["muted"], 70)
        armed = self.armed and self.armed[0][0] == "lan"
        button(LAN_BUTTON, say("confirm" if armed else "lan_turn_off" if lan.get("enabled") else "lan_turn_on"),
               height="compact", under="chip", state="armed" if armed else "normal")
        self.render_pair_button(put, fill, say, width_of)

    def render_pair_button(self, put, fill, say, width_of):
        if not self.pair_ready:
            return
        _theme, button = self.kit(put, fill, width_of)
        cancel = self.pairing is not None and self.pairing.busy
        button(PAIR_BUTTON, say("tr_hide" if cancel else "tr_pair"), height="compact", under="chip",
               glyph="close" if cancel else "bluetooth")

    def render_pairing(self, put, fill, say, width_of):
        """The LAN strip during a pairing: the number to compare with the CoreS3's screen, and Confirm."""
        c = self.colors
        _theme, button = self.kit(put, fill, width_of)
        x, y, w, h = LAN_STRIP
        put(88, y + 18, say("tr_title"), 16, c["ink"], 24)
        if self.pairing.state == "compare":
            number = self.pairing.number
            put(340, y + 12, number[:3] + " " + number[3:], 28, c["green"], 12)
            button(LAN_BUTTON, say("tr_yes"), height="compact", under="chip", role="primary", glyph="check")
        self.render_pair_button(put, fill, say, width_of)


def row_text_y(y, value):
    """Top of a 16 px line centred in the 46 px row at y (CJK draws with the 20 px face)."""
    return y + (ROW_HEIGHT - T.text_height(value)) // 2
