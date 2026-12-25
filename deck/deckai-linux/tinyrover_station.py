"""TinyRover Stage B, the static bench: the station and watcher user units, started by Home's TinyRover sync.

Spec: docs/tinyrover-deck-standalone.md sections 3, 7 and 18. The car's motor power is physically disconnected.

`sync` (every 30 s from home_standby.tinyrover_loop):
- Gate: state/acceptance-<key>.json result=PASS with four checks PASS (station_gate), then
  tinyrover_service.gate_reason (no safe mode, Talk idle, real-temperature limit, space). The watcher also needs
  external power; the station does not.
- Station: the pinned station.py, bound to the Deck's Wi-Fi IPv4 on the rover port with --no-remote-drive; a
  changed address restarts it, a busy port refuses it (port_8765_busy). Its pairing key is
  <store>/state/keys/rover-key (0600), passed by path, never printed.
- Watcher: `app.pyz --tinyrover watch <release> <store>` (PrivateNetwork, Nice 19, CPUQuota 200 %, MemoryMax 3G),
  after the station is up.
- Journal (<= 200 chars, re-printed at each Home start): DECKAI_TINYROVER_STATION, _WATCHER, _LINK, three _FRAME
  lines per station process, _RECEIPT, _SESSION and _REJECT. A frame counts only when frame_check holds every
  binding; receipts go to <store>/state/stage-b/receipts-<boot>-<pid>.json.
- Pairing screen (models_panel): after two local taps, reveal() shows the key and IPv4 for 60 s, never logged.
- Restart op: a signed tinyrover.json {"restart_station": "<8-32 hex>"} stops the station once per nonce.

All state stays in the SSD store (TINYROVER_MOUNT). Only GET /state and GET /image are ever called on the car.
"""
import contextlib
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import subprocess
import sys
import threading
import time

import tinyrover_service as T

STATION_UNIT, WATCH_UNIT = T.STAGE_B_UNITS
ROVER_PORT = 8765                 # compiled into the CoreS3 (Link.h:242)
CONSOLE = "http://127.0.0.1:8787"  # the station's own loopback console
FRAMES = 3                        # FRAME lines per station process
LINKS = 3                         # LINK lines per station process (the CoreS3 reconnects by itself)
FRESH_NS = 280_000_000            # donkey_shadow.py:19 FRESH_NS = station.py FRAME_MAX_AGE_NS
RECEIPT_REJECTS = 50              # rejection receipts kept per station process (the counters keep counting)
REJECT_LINE_SECONDS = 60          # at most one DECKAI_TINYROVER_REJECT summary per minute (and one at the end)
MAX_LINE = 200
STATION_RETRY = 60                # a station that ended is not restarted sooner (unless the op asks)
WATCH_RETRY = 300
# run_watch's argv version: a watcher an older release started (data straight from captures/) is stopped once and
# started again at once with this release's argv (tinyrover_pipeline's human-only view). Bump when that argv changes.
WATCH_VERSION = 2


def watch_version():
    """WATCH_VERSION, marked in the manual-drive build: a watcher that build started runs its snapshot, so any other
    build (a rollback included, whose code compares with the bare number) stops it once and starts its own (F2)."""
    return f"{WATCH_VERSION}-manual" if manual_hold() else WATCH_VERSION
STATION_DOWN = ("station_down", "port_8765_busy", "start_failed")
RELEASE_MEMBER = "tinyrover.json"  # optional signed-Home member: {"restart_station": "<8-32 hex>"}
NONCE = re.compile(r"[0-9a-f]{8,32}")
PROC_NET = Path("/proc/net")
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
ACTIVE = ("active", "activating", "reloading")
ROUTES = {"old": ["heldout-old"], "new": ["heldout-new"]}  # vision_service native_start's seed
# station.py's own pair(): O_EXCL 0600, 32 lowercase hex. Imported from the snapshot, nothing printed.
PAIR = ("import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); import station; "
        "station.pair(Path(sys.argv[2]))")


# ---------------------------------------------------------------- the hard gate

def station_gate(root, key):
    """None only when acceptance-<key>.json is a full PASS: result PASS and every one of the four checks PASS."""
    record = T.read_json(Path(root) / "state" / f"acceptance-{key}.json") if key else None
    if not isinstance(record, dict):
        return "acceptance_missing"
    if record.get("key") != key:
        return "acceptance_key_mismatch"
    if record.get("result") != "PASS":
        return "acceptance_not_pass"
    checks = record.get("checks")
    if not isinstance(checks, dict) or any(checks.get(name) != "PASS" for name in T.CHECKS):
        return "acceptance_checks_incomplete"
    return None


def runtime_gate(home, root):
    """Station gates: safe mode, Talk, thermal, space (no power: capture is not training)."""
    return T.gate_reason(home, root=root, need=1, power=False)


def sync_gate(home, root):
    """runtime_gate beside a parked Talk worker (lead 2026-12-23); a tap still makes the rover yield."""
    return T.gate_reason(home, root=root, need=1, power=False, parked_ok=True)


def watch_gate(home, root):
    return T.gate_reason(home, root=root, need=1, parked_ok=True)   # learns beside a warm, idle Talk worker


# ---------------------------------------------------------------- commands

def bind_address(value):
    """A literal unicast IPv4 for --rover-bind; never 0.0.0.0, loopback or anything else."""
    try:
        ip = ipaddress.IPv4Address(value)
    except (ipaddress.AddressValueError, ValueError, TypeError):
        raise T.Stop("no_wifi_ipv4") from None
    if ip.is_unspecified or ip.is_loopback or ip.is_multicast or ip.is_link_local or str(ip) != value:
        raise T.Stop("no_wifi_ipv4")
    return value


def runtime(root, env_state):
    """(venv python, snapshot host dir) named by state/env.json, both inside the store."""
    if not isinstance(env_state, dict):
        raise T.Stop("not_provisioned")
    env, snap = str(env_state.get("env", "")), str(env_state.get("snapshot", ""))
    if not re.fullmatch(r"[0-9a-f]{64}", env) or not re.fullmatch(r"[0-9a-f]{12}-[0-9a-f]{12}", snap):
        raise T.Stop("not_provisioned")
    python, host = root / "env" / env / "bin/python", root / "src" / snap / T.PACKAGE / "host"
    if not (host / "station.py").is_file() or not (host / "donkey_queue.py").is_file():
        raise T.Stop("not_provisioned")
    return python, host


def key_path(root):
    return root / "state" / "keys" / "rover-key"


# Lead 2026-12-24 (Deck 9c2): the station starting (its TF load) beside Talk held up Home's frames for over 3 s.
# Home and these units are separate cgroups, which share the CPU and disk by weight, not by nice: both count here.
LOWEST = ("-p", "Nice=19", "-p", "IOSchedulingClass=idle", "-p", "CPUWeight=1", "-p", "IOWeight=1")


def manual_hold():
    """True only in the separate manual-drive build (build_tinyrover_overlay --manual-drive packs it so)."""
    try:
        import tinyrover_drive_build
    except ImportError:
        return False
    return tinyrover_drive_build.MANUAL_DRIVE is True


def station_command(root, env_state, bind, manual=None):
    """The station unit. Exactly one bind address, the key by path only, remote drive always off. In the manual-drive
    build only, --manual-hold is added: hold-to-drive by a human, each hold checked by the station (docs:
    tinyrover-manual-drive.md); --no-remote-drive stays, so pulses and model drive stay refused and no model output
    can reach the car. This module itself still only reads the console."""
    python, host = runtime(root, env_state)
    argv = ["/usr/bin/systemd-run", "--user", "--quiet", "--unit", STATION_UNIT,
            "-p", "Type=exec", "-p", "UMask=0077", "-p", "NoNewPrivileges=yes", "-p", "KillMode=control-group",
            "-p", "TimeoutStopSec=10", "-p", "MemoryMax=1G", *LOWEST,
            f"--working-directory={root / 'state'}",
            "--setenv", f"HOME={root / 'tmp'}", "--setenv", f"TMPDIR={root / 'tmp'}",
            "--", str(python), "-B", "-s", "-E", str(host / "station.py"),
            "--data", str(root / "captures"), "--models", str(root / "models"),
            "--pair-key", str(key_path(root)), "--rover-bind", bind_address(bind), "--no-remote-drive",
            "--ui-token-file", str(root / "state" / "ui-token"), "--split", "bench", "--group", "bench"]
    if manual_hold() if manual is None else manual:
        argv.append("--manual-hold")
    context = root / "state" / "capture-context.json"
    if context.is_file():   # existing file only; never generated here
        argv += ["--capture-context", str(context)]
    return argv


def watch_command(launcher, release, root, python=None):
    """The watcher unit: this signed app re-checks the store path and the gate, then execs the queue."""
    return ["/usr/bin/systemd-run", "--user", "--quiet", "--unit", WATCH_UNIT,
            "-p", "Type=exec", "-p", "UMask=0077", "-p", "NoNewPrivileges=yes", "-p", "KillMode=control-group",
            "-p", "TimeoutStopSec=30", "-p", "PrivateNetwork=yes", "-p", "Nice=19",
            "-p", "IOSchedulingClass=idle", "-p", "CPUQuota=200%", "-p", "MemoryMax=3G", "-p", "CPUWeight=1",
            "-p", "IOWeight=1",
            # donkey_queue.py watch answers SIGTERM with exit 128+15 on purpose: a stop by Home, Keep or a label
            # is a success, not a failed unit. Any other non-zero exit (a traceback is 1) still fails the unit.
            "-p", "SuccessExitStatus=143",
            "--", python or sys.executable, "-I", "-B", str(Path(launcher).resolve(strict=True)),
            "--tinyrover", "watch", release, str(root)]


def ensure_key(root, python, host, run=subprocess.run):
    """The pairing key file, made once by station.pair(); checked by mode and shape, never echoed."""
    keys = root / "state" / "keys"
    keys.mkdir(mode=0o700, exist_ok=True)
    info = os.lstat(keys)
    if not stat.S_ISDIR(info.st_mode):
        raise T.Stop("pair_key_invalid")
    os.chmod(keys, 0o700)
    path = key_path(root)
    if not os.path.lexists(path):
        try:
            run([str(python), "-B", "-s", "-E", "-c", PAIR, str(host), str(path)], check=True, timeout=300,
                cwd=str(keys), env={"HOME": str(root / "tmp"), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            raise T.Stop("pair_key_failed") from None
    read_key(path)
    return path


def read_key(path):
    """The key text from a private regular 32-hex file (Stop pair_key_invalid otherwise). Never printed."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as f:
            info = os.fstat(f.fileno())
            data = f.read(33)
        ok = (stat.S_ISREG(info.st_mode) and info.st_size == 32
              and (not hasattr(os, "geteuid") or info.st_uid == os.geteuid())
              and (os.name != "posix" or not info.st_mode & 0o077))
        ok = ok and re.fullmatch(rb"[0-9a-f]{32}", data) is not None
    except OSError:
        ok = False
    if not ok:
        raise T.Stop("pair_key_invalid")
    return data.decode("ascii")


_READY = {"pairing": False}  # set by sync: Stage A full PASS and the key file exists (no I/O for the screen);
# for tinyrover_learn also "launch" (launcher, release), "reason" (station) and "watch" (watcher) of the last sync


def pairing_ready():
    return _READY["pairing"]


def reveal(home, launcher, read=None, address=None):
    """(key, Deck Wi-Fi IPv4 or None) for the pairing screen, only after the full gate passes again now."""
    root = T.store(Path(home))
    _step, key = T.next_step(Path(home), read or T.launcher_reader(T.own_launcher(launcher)), root)
    reason = station_gate(root, key)
    if reason:
        raise T.Stop(reason)
    text = read_key(key_path(root))
    bind = (address or wifi_address)()
    try:
        bind_address(bind)
    except T.Stop:
        bind = None
    return text, bind


# ---------------------------------------------------------------- what the system says

def boot_id(path=BOOT_ID):
    try:
        return re.sub(r"[^0-9a-f]", "", path.read_text().lower())[:12] or "na"
    except OSError:
        return "na"


def unit_props(unit, run=subprocess.run):
    try:
        out = run(["/usr/bin/systemctl", "--user", "show", unit, "-p",
                   "ActiveState,MainPID,ExecMainStartTimestampMonotonic,Result,ExecMainCode,ExecMainStatus"], capture_output=True, text=True,
                  timeout=4, stdin=subprocess.DEVNULL).stdout
        return dict(row.partition("=")[::2] for row in str(out).splitlines() if "=" in row)
    except (OSError, subprocess.SubprocessError, AttributeError):
        return {}


def is_active(props):
    return props.get("ActiveState") in ACTIVE


def pid_of(props):
    value = props.get("MainPID") or "0"
    return int(value) if value.isdigit() else 0


def started_epoch(props, now=time.time, mono=time.monotonic):
    """The unit's ExecMainStart as an epoch (systemd and Python share CLOCK_MONOTONIC), 0 when unknown."""
    us = props.get("ExecMainStartTimestampMonotonic") or "0"
    if not us.isdigit() or not int(us) or not is_active(props):
        return 0
    return int(now() - (mono() - int(us) / 1e6))


def systemctl(run, *args, timeout=15):
    try:
        run(["/usr/bin/systemctl", "--user", *args], timeout=timeout, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        pass


def wifi_address():
    import lan_api
    return lan_api.wifi_address()[1]


def hex_ipv4(ip):
    """/proc/net/tcp writes an IPv4 as the host-order (little-endian on x86) hex of its network bytes."""
    return "%08X" % struct.unpack("<I", socket.inet_aton(ip))[0]


def tcp_rows(proc=PROC_NET, names=("tcp", "tcp6")):
    for name in names:
        try:
            rows = (Path(proc) / name).read_text().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            fields = row.split()
            if len(fields) > 3 and ":" in fields[1] and ":" in fields[2]:
                yield fields[1], fields[2], fields[3]


def port_busy(port=ROVER_PORT, proc=PROC_NET):
    """Any listener on the rover port, on any address (IPv4 or IPv6)."""
    for local, _remote, state in tcp_rows(proc):
        if state == "0A" and int(local.rsplit(":", 1)[1], 16) == port:
            return True
    return False


def peer(bind, port=ROVER_PORT, proc=PROC_NET):
    """The IPv4 of the established connection to bind:port (the CoreS3), else None."""
    try:
        want = f"{hex_ipv4(bind)}:{port:04X}"
    except (OSError, TypeError):
        return None
    for local, remote, state in tcp_rows(proc, ("tcp",)):
        if state == "01" and local.upper() == want:
            try:
                return socket.inet_ntoa(struct.pack("<I", int(remote.split(":")[0], 16)))
            except (ValueError, struct.error):
                return None
    return None


# ---------------------------------------------------------------- lines

def cut(text):
    return text[:MAX_LINE]


def station_line(boot, props, memo, reason=None, now=time.time, mono=time.monotonic):
    active = is_active(props)
    argv = memo.get("argv") if isinstance(memo, dict) and isinstance(memo.get("argv"), list) else []
    bind = memo.get("bind") if active and isinstance(memo, dict) else None
    drive = "off" if not active or "--no-remote-drive" in argv else "UNKNOWN"
    text = (f"DECKAI_TINYROVER_STATION boot={T.token(boot, 12)} unit={T.token(props.get('ActiveState') or 'unknown', 16)}"
            f" pid={pid_of(props) if active else 0} started={started_epoch(props, now, mono)}"
            f" bind={T.token(bind or 'none', 15)}:{ROVER_PORT} remote_drive={drive}"
            + (" manual_hold=on" if active and "--manual-hold" in argv else ""))
    return cut(text + (f" gate={T.token(reason, 40)}" if reason else ""))


def watcher_line(boot, props, reason=None, now=time.time, mono=time.monotonic):
    active = is_active(props)
    text = (f"DECKAI_TINYROVER_WATCHER boot={T.token(boot, 12)} unit={T.token(props.get('ActiveState') or 'unknown', 16)}"
            f" pid={pid_of(props) if active else 0} started={started_epoch(props, now, mono)} net=private")
    return cut(text + (f" gate={T.token(reason, 40)}" if reason else ""))


def watcher_end(boot, before, after, why, wait, by, now=time.time, mono=time.monotonic, emit=None):
    """Once for every watcher process Home saw running and that is gone: how it ended, who stopped it, what next.
    result: failed units keep their systemd Result (exit-code, signal, oom-kill...) and status; a unit that ended
    as a success is unloaded by systemd, so it reads `clean` with status na (a planned stop exits 143 = success)."""
    seen = _SHOWN.get("watch_seen")
    pid = pid_of(before) if is_active(before) else 0
    if seen and seen[0] != pid:
        state = before.get("ActiveState") or "unknown"
        if state == "failed":
            result, status = before.get("Result") or "na", before.get("ExecMainStatus") or "na"
        else:
            result, status = ("clean" if state == "inactive" else state), "na"
        up = int(now() - seen[1]) if seen[1] else -1
        nxt = "restarted" if is_active(after) else (f"retry_in_{int(wait)}s" if why == "retry_later" else why or "none")
        (emit or print)(cut(f"DECKAI_TINYROVER_WATCHER_END boot={T.token(boot, 12)} pid={int(seen[0])}"
                            f" result={T.token(result, 16)} status={T.token(status, 8)} by={T.token(by or 'none', 40)}"
                            f" up_s={up} next={T.token(nxt, 40)}"))
        _SHOWN.pop("watch_seen", None)
        _SHOWN.pop("watch_by", None)
    if is_active(after) and pid_of(after) and (_SHOWN.get("watch_seen") or (0,))[0] != pid_of(after):
        _SHOWN["watch_seen"] = (pid_of(after), started_epoch(after, now, mono))
        _SHOWN.pop("watch_by", None)


def stop_watcher(run, by, timeout=15):
    """Every planned stop of the watcher goes through here, so its END line can say who stopped it."""
    _SHOWN["watch_by"] = by
    systemctl(run, "stop", WATCH_UNIT, timeout=timeout)


def link_line(session, epoch, peer_ip, connected):
    return cut(f"DECKAI_TINYROVER_LINK session={T.token(session, 12)} epoch={T.token(epoch, 16)}"
               f" peer={T.token(peer_ip or 'na', 15)} connected={int(connected)}")


def frame_line(n, session, seq, sha256_hex, size, first_ms=None):
    """An accepted frame (frame_check): every binding held, so active=STOP and match=ok are literal."""
    text = (f"DECKAI_TINYROVER_FRAME n={int(n)} session={T.token(session, 12)} seq={int(seq)}"
            f" sha256={T.token(sha256_hex, 64)[:16]} bytes={int(size)} active=STOP match=ok")
    return cut(text + (f" first_frame_ms={int(first_ms)}" if first_ms is not None else ""))


def reject_line(pid, counts):
    listed = ",".join(f"{T.token(k, 24)}:{int(v)}" for k, v in sorted(counts.items()))
    return cut(f"DECKAI_TINYROVER_REJECT pid={int(pid)} counts={listed or 'none'}")


def session_line(root, pid, get=None):
    """The session of the newest frame the station has right now, or None while it cannot say."""
    ui = read_ui_token(root)
    try:
        frame = state_frame((get or console_get)("/state", ui)[1]) if ui else {}
    except (OSError, ValueError, AttributeError, TypeError):
        frame = {}
    if not frame.get("session"):
        return None
    return cut(f"DECKAI_TINYROVER_SESSION pid={int(pid)} session={T.token(frame['session'], 12)} "
               f"seq={T.token(frame.get('seq'), 10)} active={T.token(frame.get('active'), 8)} "
               f"fresh={T.token(frame.get('fresh'), 12)}")


def op_line(nonce, result):
    return cut(f"DECKAI_TINYROVER_OP restart_station={T.token(nonce, 32)} result={T.token(result, 40)}")


# ---------------------------------------------------------------- restart op (signed release member)

def check_release_block(data):
    if not isinstance(data, dict) or set(data) != {"restart_station"} or not isinstance(data["restart_station"], str) \
            or not NONCE.fullmatch(data["restart_station"]):
        raise ValueError("invalid tinyrover release block")
    return data


def release_block(launcher):
    """The block this signed Home's app.pyz carries, or {}."""
    import zipfile
    with zipfile.ZipFile(launcher) as archive:
        if RELEASE_MEMBER not in archive.namelist():
            return {}
        if archive.getinfo(RELEASE_MEMBER).file_size > 256:
            raise ValueError("invalid tinyrover release block")
        return check_release_block(json.loads(archive.read(RELEASE_MEMBER)))


def apply_restart(launcher, root, run, block=None):
    """Once per nonce (remembered in the store): stop the station; the caller's gate decides the fresh start.
    Returns the OP line to print, or None when the release carries no block."""
    try:
        block = release_block(launcher) if block is None else block
        if not block:
            return None
        nonce = check_release_block(block)["restart_station"]
    except (OSError, ValueError, KeyError):
        return op_line("invalid", "refused")
    memo_path = root / "state" / "station-op.json"
    memo = T.read_json(memo_path) or {}
    if memo.get("applied") == nonce:
        return op_line(nonce, "already_applied")
    systemctl(run, "stop", STATION_UNIT, timeout=20)
    T.private_write(memo_path, {"applied": nonce})
    station = T.read_json(root / "state" / "station.json") or {}
    if station:
        T.private_write(root / "state" / "station.json", dict(station, started_at=0))  # no retry_later wait
    return op_line(nonce, "stopped")


# ---------------------------------------------------------------- evidence collector (loopback console)

def console_open(request, timeout):
    """Plain loopback HTTP: no proxy, no redirect, no TLS. urllib's build_opener makes a TLS context every time, which
    reads all CA certificates: 100 ms a request on a PC, too slow for the shadow test's 280 ms frame limit."""
    from urllib.request import HTTPDefaultErrorHandler, HTTPErrorProcessor, HTTPHandler, OpenerDirector
    opener = OpenerDirector()
    for handler in (HTTPHandler, HTTPDefaultErrorHandler, HTTPErrorProcessor):
        opener.add_handler(handler())
    return opener.open(request, timeout=timeout)


def console_get(path, ui_token, timeout=3):
    """(headers, body) of a GET on the station's loopback console."""
    from urllib.request import Request
    request = Request(CONSOLE + path, headers={"X-Station": ui_token})
    with console_open(request, timeout) as response:
        return dict(response.headers.items()), response.read(80_000)


def read_ui_token(root):
    try:
        text = (root / "state" / "ui-token").read_text().strip()
    except OSError:
        return None
    return text if re.fullmatch(r"[0-9a-f]{32}", text) else None


def connected_at(root, epoch, session, now):
    """The capture folder the station made at hello: captures/<time_ns>-<epoch>-<session>."""
    best = 0
    try:
        for path in (root / "captures").glob(f"*-{epoch}-{session}"):
            head = path.name.split("-", 1)[0]
            if head.isdigit():
                best = max(best, int(head) // 1_000_000_000)
    except OSError:
        pass
    return best or int(now())


def evidence_path(root):
    return root / "state" / "station-evidence.json"


# The frame check mirrors the pinned read-only clients at fec654b (hardware/TinyRover-CoreS3-v1.0-RC1/host):
# - donkey_shadow.py:113-130 observe(): /state frame must be type "frame" (:117); key (epoch, session, seq)
#   (:119), a key seen before is skipped (:120); fresh == "fresh" and 0 <= age_upper_ns < FRESH_NS (:122-123,
#   FRESH_NS :19); GET /image gives X-Frame + bytes (:125, :55-57); a second /state read must name the same
#   epoch/session and X-Frame the same seq (:126-127); digest(jpeg) == frame["sha256"] (:129).
# - station.py: the car-side metadata sha256 is the station's digest of the JPEG it received
#   (m.update(..., sha256=digest(b)) :375, policy.py:20 digest = sha256 hex); /state's frame is dict(self.last)
#   with fresh turned "expired" past FRAME_MAX_AGE_NS (:507-511); /image serves self.pic with X-Frame = the
#   newest seq (:531-537, self.pic = b at :379); validate_image (:64-70) ran on these bytes; validate_jpeg reads headers; the
#   STOP test is the station's own m["active"] == "STOP" (:396).
# Stricter than observe(): the after-read must also agree on seq and sha256, and a car not at STOP is refused.

def validate_jpeg(b):
    """A 320x240 one-component 8-bit JPEG of 4..65000 bytes ending in FFD9, from its headers alone (no Pillow
    here; the station decoded the same bytes and frame_check matched their SHA-256)."""
    if not 4 < len(b) < 65000 or not b.startswith(b"\xff\xd8") or not b.endswith(b"\xff\xd9"):
        raise ValueError("invalid JPEG")
    at = 2
    while at + 4 <= len(b):
        if b[at] != 0xFF:
            break
        marker, size = b[at + 1], int.from_bytes(b[at + 2:at + 4], "big")
        if marker == 0xFF:  # fill byte
            at += 1
            continue
        if size < 2 or at + 2 + size > len(b) or marker == 0xDA:
            break
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            head = b[at + 4:at + 2 + size]
            if len(head) < 6 or (head[0], head[1:3], head[3:5], head[5]) != (
                    8, (240).to_bytes(2, "big"), (320).to_bytes(2, "big"), 1):
                raise ValueError("expected 320x240 grayscale")
            return
        at += 2 + size
    raise ValueError("invalid JPEG")


def state_frame(body):
    state = json.loads(body)
    frame = state.get("frame") if isinstance(state, dict) else None
    return frame if isinstance(frame, dict) else {}


def frame_check(get, ui, before, link, last_seq, t_ms):
    """(None, receipt) for an accepted frame, else (reason, receipt). `before` is the /state frame just read;
    `link` is [session, epoch] of the current LINK. The receipt holds hashes and /state fields, no image data."""
    seq = before.get("seq")
    receipt = {"t_ms": int(t_ms), "session": before.get("session"), "epoch": before.get("epoch"), "seq": seq,
               "active": before.get("active"), "state_before": before}

    def reject(reason):
        receipt.update(result="rejected", reason=reason)
        return reason, receipt
    if [str(before.get("session")), str(before.get("epoch"))] != link:
        return reject("session_mismatch")
    age = before.get("age_upper_ns", FRESH_NS)
    if before.get("fresh") != "fresh" or type(age) is not int or not 0 <= age < FRESH_NS:
        return reject("stale")
    if before.get("active") != "STOP":
        return reject("active_not_stop")
    headers, jpeg = get("/image", ui)
    try:
        image_seq = int(headers.get("X-Frame") or 0)
    except (TypeError, ValueError):
        image_seq = 0
    _h, body = get("/state", ui)
    after = state_frame(body)
    digest = hashlib.sha256(jpeg).hexdigest()
    receipt.update(image_seq=image_seq, bytes=len(jpeg), sha256=digest, state_after=after)
    if type(seq) is not int or image_seq != seq:
        return reject("seq_mismatch")
    if [after.get(k) for k in ("type", "epoch", "session", "seq", "sha256")] != \
            [before.get(k) for k in ("type", "epoch", "session", "seq", "sha256")]:
        return reject("state_changed")
    if digest != before.get("sha256"):
        return reject("sha_mismatch")
    try:
        validate_jpeg(jpeg)
    except Exception:  # noqa: BLE001 - any decoder error is an invalid image
        return reject("image_invalid")
    if seq <= last_seq:
        return reject("seq_not_increasing")
    receipt["result"] = "accepted"
    return None, receipt


def receipts_path(root, boot, pid):
    return root / "state" / "stage-b" / f"receipts-{T.token(boot, 12)}-{int(pid)}.json"


def receipt_line(path, changed):
    """One receipt file as a line: hash starts and /state fields only, of the last session in it.
    active=STOP and match=ok: every accepted frame said STOP, and its image hash was the station's own."""
    book = T.read_json(path)
    rows = [row for row in (book.get("accepted") or ()) if isinstance(row, dict)] if isinstance(book, dict) else []
    rows = [row for row in rows if row.get("session") == rows[-1].get("session")]
    frames = ",".join(f"{T.token(row.get('seq'), 10)}:{T.token(row.get('sha256'), 8)}" for row in rows[-FRAMES:])
    stop = rows and all(row.get("active") == "STOP" for row in rows)
    match = rows and all(row.get("sha256") and row["sha256"] == (row.get("state_before") or {}).get("sha256")
                         for row in rows)
    name = path.stem.split("-")
    return (f"DECKAI_TINYROVER_RECEIPT boot={T.token(name[1], 12)} pid={T.token(name[-1], 10)} "
            f"at={time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(changed))} "
            f"session={T.token(rows[-1].get('session'), 12) if rows else 'none'} accepted={len(rows)} "
            f"frames={frames or 'none'} active={'STOP' if stop else 'no'} match={'ok' if match else 'no'}")


def receipt_lines(root, newest=4):
    """One line for each of the newest receipt files: the proof of earlier stations, for a log read from afar."""
    found = []
    for path in (root / "state" / "stage-b").glob("receipts-*.json"):
        with contextlib.suppress(OSError):
            found.append((path.lstat().st_mtime, path))
    return [receipt_line(path, changed) for changed, path in sorted(found, reverse=True)[:newest]]


def collect(root, pid, started_mono_us, bind, *, get=console_get, sleep=time.sleep, now=time.time,
            mono=time.monotonic, proc=PROC_NET, alive=None, emit=None, rounds=None):
    """Poll /state (and /image) until a LINK and FRAMES accepted frames are logged for this station process; each
    checked frame gets a receipt in state/stage-b/, kept so a Home restart can re-print it."""
    emit = emit or (lambda text: print(text, flush=True))
    alive = alive or (lambda p: Path(f"/proc/{p}").exists())
    path = evidence_path(root)
    ev = T.read_json(path) or {}
    if ev.get("pid") != pid:
        return False
    rpath = receipts_path(root, ev.get("boot"), pid)
    book = T.read_json(rpath) or {"schema": 1, "boot": ev.get("boot"), "pid": pid, "accepted": [], "rejected": [],
                                  "counts": {}}
    said_at = None

    def t_ms():
        return max(0, int(mono() * 1000 - started_mono_us / 1000)) if started_mono_us else 0
    while alive(pid) and (rounds is None or rounds > 0):
        rounds = None if rounds is None else rounds - 1
        if len(ev["frames"]) >= FRAMES and ev["link"]:
            return True
        ui = read_ui_token(root)
        try:
            if ui is None:
                raise OSError("no console token yet")
            _h, body = get("/state", ui)
            before = state_frame(body)
            session, epoch = before.get("session"), before.get("epoch")
            current = [str(session), str(epoch)] if session and epoch else None
            if current and current != ev.get("session"):
                text = link_line(session, epoch, peer(bind, proc=proc), connected_at(root, epoch, session, now))
                ev["session"] = current
                if len(ev["frames"]) < FRAMES:
                    ev["frames"], ev["seq"] = [], 0  # the CoreS3's seq starts again in a new session
                if len(ev["link"]) < LINKS:
                    ev["link"].append(text)
                    emit(text)
                T.private_write(path, ev)
            key = [before.get("epoch"), before.get("session"), before.get("seq")]
            if before.get("type") != "frame":
                book["counts"]["no_frame"] = book["counts"].get("no_frame", 0) + 1
            elif key != ev.get("last_key") and ev.get("session") and len(ev["frames"]) < FRAMES:
                ev["last_key"] = key  # donkey_shadow.py:120: each frame is judged once
                reason, receipt = frame_check(get, ui, before, ev["session"], ev.get("seq", 0), t_ms())
                if reason:
                    book["counts"][reason] = book["counts"].get(reason, 0) + 1
                    if len(book["rejected"]) < RECEIPT_REJECTS:
                        book["rejected"].append(receipt)
                    T.private_write(rpath, book)
                else:
                    n = len(ev["frames"]) + 1
                    receipt["n"] = n
                    book["accepted"].append(receipt)
                    T.private_write(rpath, book)
                    text = frame_line(n, receipt["session"], receipt["seq"], receipt["sha256"], receipt["bytes"],
                                      receipt["t_ms"] if n == 1 else None)
                    ev["frames"].append(text)
                    ev["seq"] = receipt["seq"]
                    emit(text)
                    if n >= FRAMES:
                        emit(reject_line(pid, book["counts"]))
                        emit(receipt_line(rpath, now()))
                T.private_write(path, ev)
            if book["counts"] and (said_at is None or mono() - said_at >= REJECT_LINE_SECONDS):
                said_at = mono()
                emit(reject_line(pid, book["counts"]))
        except (OSError, ValueError, AttributeError, TypeError):
            pass
        sleep(0.3 if ev.get("session") else 1.0)
    return len(ev["frames"]) >= FRAMES


_COLLECTORS = {}   # station pid -> thread (per Home process)
_SHOWN = {}        # per Home process: line kind -> last printed line


def show(kind, text, emit):
    if _SHOWN.get(kind) != text:
        _SHOWN[kind] = text
        emit(text)


def evidence(root, pid, boot, started_mono_us, bind, emit, start_thread=True, **kw):
    """Fresh evidence for a new station process; at a Home start the kept lines are printed again."""
    path = evidence_path(root)
    ev = T.read_json(path) or {}
    if ev.get("pid") != pid or ev.get("boot") != boot:
        ev = {"pid": pid, "boot": boot, "link": [], "frames": [], "seq": 0, "session": None, "last_key": None}
        T.private_write(path, ev)
    elif _SHOWN.get("evidence") != (boot, pid):
        for text in ev.get("link", []) + ev.get("frames", []):
            emit(text)
    _SHOWN["evidence"] = (boot, pid)
    if len(ev["frames"]) >= FRAMES and ev["link"]:
        return None
    thread = _COLLECTORS.get(pid)
    if start_thread and (thread is None or not thread.is_alive()):
        thread = threading.Thread(target=collect, args=(root, pid, started_mono_us, bind), kwargs=dict(emit=emit, **kw),
                                  daemon=True, name="tinyrover-evidence")
        _COLLECTORS.clear()
        _COLLECTORS[pid] = thread
        thread.start()
    return thread


# ---------------------------------------------------------------- Home side

def stop_all(run, props, wprops, by="gate"):
    """Stop both units (watcher first); returns their fresh properties."""
    if is_active(wprops):
        stop_watcher(run, by)
    if is_active(props):
        systemctl(run, "stop", STATION_UNIT)
    return unit_props(STATION_UNIT, run), unit_props(WATCH_UNIT, run)


def sync(home, launcher, release, *, run=subprocess.run, now=time.time, mono=time.monotonic, read=None,
         gates=None, wgates=None, address=None, proc=PROC_NET, boot=None, emit=None, start_thread=True,
         block=None, keep_watcher=False):
    """Make the station and watcher match the gate. Returns a short word; prints the evidence lines.
    keep_watcher (tinyrover_restart only): a station that is down for a moment does not stop the watcher; a gate does."""
    emit = emit or (lambda text: print(text, flush=True))
    home = Path(home)
    if not re.fullmatch(r"[0-9a-f]{64}", release or ""):
        return "unmanaged"
    boot = boot or boot_id()
    launcher = T.own_launcher(launcher)   # B1: the base Home's loop passes the base archive
    _READY["launch"] = (launcher, release)
    root, key, reason, pinned = None, None, None, None
    try:
        root = T.store(home)
        _step, key, pinned = T.current(home, read or T.launcher_reader(launcher), root)
    except T.Stop as exc:
        reason = exc.args[0]
    except (OSError, ValueError, KeyError) as exc:
        reason = T.token(type(exc).__name__).lower()
    if root is not None and "op" not in _SHOWN:
        text = apply_restart(launcher, root, run, block)
        _SHOWN["op"] = text
        if text:
            emit(text)
    reason = reason or station_gate(root, key)
    _READY["pairing"] = not reason and os.path.isfile(key_path(root))
    reason = reason or (gates or sync_gate)(home, root)
    bind = None
    if not reason:
        bind = (address or wifi_address)()
        try:
            bind_address(bind)
        except T.Stop as exc:
            reason = exc.args[0]
    props, wprops = unit_props(STATION_UNIT, run), unit_props(WATCH_UNIT, run)
    memo = (T.read_json(root / "state" / "station.json") or {}) if root is not None else {}
    said = "station:up"
    if reason == "talk_active" and is_active(wprops):   # Talk pauses it, it did not fail: no retry wait after Talk
        T.private_write(root / "state" / "watch.json",
                        dict(T.read_json(root / "state" / "watch.json") or {}, paused="talk_active"))
    if reason:
        props, wprops = stop_all(run, props, wprops, "gate:" + reason)
        said = f"station:{'blocked' if reason.startswith('acceptance_') else 'waiting'}:{reason}"
    else:
        env_state = pinned   # F2: the snapshot this build's key accepted, not the last provision's env.json
        try:
            command = station_command(root, env_state, bind)
        except T.Stop as exc:
            command, reason = None, exc.args[0]
            props, wprops = stop_all(run, props, wprops, "gate:" + reason)
            said = "station:blocked:" + reason
        if command and is_active(props) and memo.get("argv") != command:
            systemctl(run, "stop", STATION_UNIT, timeout=20)   # new address or snapshot: a fresh process
            props, memo = unit_props(STATION_UNIT, run), dict(memo, started_at=0)
        if command and not is_active(props):
            if memo.get("argv") == command and now() - (memo.get("started_at") or 0) < STATION_RETRY:
                said = "station:retry_later"
            elif port_busy(proc=proc):
                reason, said = "port_8765_busy", "station:blocked:port_8765_busy"
            else:
                try:
                    python, host = runtime(root, env_state)
                    ensure_key(root, python, host, run)
                    _READY["pairing"] = True
                    systemctl(run, "reset-failed", STATION_UNIT, timeout=4)
                    run(command, check=True, timeout=30, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL)
                    T.private_write(root / "state" / "station.json",
                                    {"argv": command, "bind": bind, "started_at": int(now()), "boot": boot})
                    memo = T.read_json(root / "state" / "station.json") or {}
                    said = "station:started"
                except T.Stop as exc:
                    reason, said = exc.args[0], "station:blocked:" + exc.args[0]
                except (OSError, subprocess.SubprocessError) as exc:
                    reason, said = "start_failed", "station:failed:" + T.token(type(exc).__name__).lower()
                props = unit_props(STATION_UNIT, run)
    # The watcher: only after the station is up, with the training gates (power included).
    wreason = reason or (None if is_active(props) else "station_down") or (wgates or watch_gate)(home, root)
    if not wreason:
        import tinyrover_learn
        wreason = tinyrover_learn.hold(root, now)   # the owner is recording: train when every route is complete
    wmemo = (T.read_json(root / "state" / "watch.json") or {}) if root is not None else {}
    wait = 0
    renew = not wreason and is_active(wprops) and wmemo.get("version") != watch_version()
    if renew:
        if not _SHOWN.get("watch_seen"):    # Home's first sync after the install: the END line still says so
            _SHOWN["watch_seen"] = (pid_of(wprops), started_epoch(wprops, now, mono))
        stop_watcher(run, "update")
        wprops = unit_props(WATCH_UNIT, run)
    if wreason:
        if is_active(wprops) and not (keep_watcher and wreason in STATION_DOWN):
            stop_watcher(run, "gate:" + wreason)
            wprops = unit_props(WATCH_UNIT, run)
    ended = wprops
    if not wreason and not is_active(wprops):
        wait = WATCH_RETRY - (now() - (wmemo.get("started_at") or 0))
        if wmemo.get("paused") == "talk_active" or wait <= 0 or renew:
            systemctl(run, "reset-failed", WATCH_UNIT, timeout=4)
            try:
                run(watch_command(launcher, release, root), check=True, timeout=30, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                T.private_write(root / "state" / "watch.json", {"started_at": int(now()), "boot": boot,
                                                                   "version": watch_version()})
            except (OSError, subprocess.SubprocessError):
                wreason = "start_failed"
            wprops = unit_props(WATCH_UNIT, run)
        else:
            wreason = "retry_later"
    by = _SHOWN.get("watch_by") or ("talk" if wmemo.get("paused") == "talk_active" else None)
    watcher_end(boot, ended, wprops, wreason, wait, by, now, mono, emit)
    _READY.update(reason=reason, watch=None if is_active(wprops) else wreason)
    show("station", station_line(boot, props, memo, reason, now, mono), emit)
    show("watcher", watcher_line(boot, wprops, wreason if not is_active(wprops) else None, now, mono), emit)
    if root is not None and not reason and is_active(props) and pid_of(props):
        us = props.get("ExecMainStartTimestampMonotonic") or "0"
        evidence(root, pid_of(props), boot, int(us) if us.isdigit() else 0, memo.get("bind") or bind, emit,
                 start_thread=start_thread, proc=proc)
        if "session" not in _SHOWN and (text := session_line(root, pid_of(props))):
            show("session", text, emit)      # once per Home start
    if root is not None and start_thread:
        import tinyrover_keep
        tinyrover_keep.tick(home)       # how long recordings stay, in its own thread
        import tinyrover_pipeline
        tinyrover_pipeline.tick(home)   # a checked candidate gets its read-only shadow run by itself
    return said


# ---------------------------------------------------------------- inside the watcher unit

def run_watch(home, root, execve=os.execve, isolated=None, read=None):
    """After run_op verified the release and unit_store the path: the gate again, isolation, then exec.
    `read` (the verified launcher's pins): the snapshot its key names (F2); else this build's env file."""
    env_state = T.pinned_env(read) if read is not None else T.read_json(T.state_file(root, "env.json"))
    if not isinstance(env_state, dict) or not isinstance(env_state.get("env_id"), str):
        raise T.Stop("not_provisioned")
    reason = station_gate(root, T.run_key(env_state["env_id"], str(env_state.get("snapshot"))))
    if reason:
        raise T.Stop(reason)
    if not (isolated or T.isolated)():
        raise T.Stop("network_isolation_unavailable")
    python, host = runtime(root, env_state)
    dirs = T.layout(root)
    state = dirs["state"]
    routes = state / "routes.json"
    if not routes.exists():
        T.private_write(routes, ROUTES)
    (state / "shadow-ready").mkdir(mode=0o700, exist_ok=True)
    environ = dict(T.pip_env(home), HOME=str(dirs["tmp"]), TMPDIR=str(dirs["tmp"]), PYTHONDONTWRITEBYTECODE="1",
                   **T.TF_ENV)
    import tinyrover_pipeline     # only the owner's tap labels, each frame once (tinyrover_learn.hold built it)
    data = tinyrover_pipeline.view(root)
    data.mkdir(mode=0o700, parents=True, exist_ok=True)
    argv = [str(python), "-B", str(host / "donkey_queue.py"), "--db", str(state / "training.sqlite"), "watch",
            "--data", str(data), "--routes", str(routes), "--scratch", str(state),
            "--shadow-ready", str(state / "shadow-ready")]
    print(T.line(op="watch", state="EXEC", env=env_state["env_id"][:12]), flush=True)
    execve(str(python), argv, environ)
