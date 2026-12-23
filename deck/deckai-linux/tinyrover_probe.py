"""Read-only TinyRover capability probe: one DECKAI_TINYROVER_PROBE line at Home start.

Owner request 2026-12-20 (Deck standalone TinyRover loop): before building anything, measure what
this Deck OS actually offers. docs/tinyrover-deck-standalone.md lists which facts come from the
image definition and which only this line can confirm.

Read-only: it reads /proc, /sys, statvfs and file presence, and runs one `nmcli` query with a short
timeout. It writes nothing, starts no unit, opens no socket and prints no path, address, SSID or key.
The line is printable ASCII, key=value pairs, at most MAX_LINE bytes (the Home journal tail limit).
"""
import os
from pathlib import Path
import platform
import re
import subprocess
import sys

PREFIX = "DECKAI_TINYROVER_PROBE"
MAX_LINE = 511
# Presence only (no version calls). Absent names are omitted from has=.
TOOLS = ("docker", "podman", "git", "nmcli", "dnsmasq", "hostapd", "iw", "nft", "iptables", "unshare",
         "bwrap", "systemd-run", "chromium", "firefox", "cage", "weston")
BIN_DIRS = ("usr/bin", "usr/local/bin", "usr/sbin")
SSD_MOUNT = "var/lib/deckai/model-store"
VALUE = re.compile(r"[^A-Za-z0-9._+:/-]")


def clean(value, size=24):
    return VALUE.sub("_", str(value))[:size] or "_"


def read(path, limit=65536):
    try:
        with open(path, "rb") as f:
            return f.read(limit).decode("ascii", "replace")
    except OSError:
        return None


def meminfo(root):
    out = {}
    for line in (read(root / "proc/meminfo") or "").splitlines():
        name, _, rest = line.partition(":")
        parts = rest.split()
        if name in ("MemTotal", "MemAvailable", "SwapTotal") and parts and parts[0].isdigit():
            out[name] = int(parts[0]) // 1024  # MiB
    return out


def cpu(root):
    text = read(root / "proc/cpuinfo", 1 << 20) or ""
    names = [line.split(":", 1)[1].strip() for line in text.splitlines() if line.startswith("model name")]
    flags = next((line.split(":", 1)[1].split() for line in text.splitlines() if line.startswith("flags")), [])
    return len(names) or os.cpu_count() or 0, (names[0] if names else "na"), "avx2" in flags


def free_gib(path, statvfs):
    try:
        disk = statvfs(str(path))
        return f"{disk.f_bavail * disk.f_frsize / (1 << 30):.1f}"
    except (OSError, AttributeError, TypeError):
        return "na"


def listening(root):
    """Local TCP ports in LISTEN state (IPv4 and IPv6), sorted, without addresses."""
    ports = set()
    for name in ("proc/net/tcp", "proc/net/tcp6"):
        for line in (read(root / name, 1 << 20) or "").splitlines()[1:]:
            fields = line.split()
            if len(fields) > 3 and fields[3] == "0A":
                try:
                    ports.add(int(fields[1].rsplit(":", 1)[1], 16))
                except (IndexError, ValueError):
                    pass
    return "+".join(str(p) for p in sorted(ports)[:12]) or "none"


def wifi(root):
    """(interface, kernel driver) of the first wireless interface, or (None, "none")."""
    try:
        for node in sorted((root / "sys/class/net").iterdir()):
            if (node / "wireless").exists() or (node / "phy80211").exists():
                driver = os.path.basename(os.path.realpath(node / "device/driver"))
                return node.name, clean(driver)
    except OSError:
        pass
    return None, "none"


def ap_capable(iface, run):
    """NetworkManager's own AP capability flag for the Wi-Fi device: yes/no/na."""
    if iface is None or not re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", iface):
        return "na"
    try:
        result = run(["nmcli", "-t", "-g", "WIFI-PROPERTIES.AP", "device", "show", iface],
                     capture_output=True, text=True, timeout=3, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return "na"
    value = result.stdout.strip().lower() if result.returncode == 0 else ""
    return value if value in ("yes", "no") else "na"


def systemd_version(root):
    found = sorted((root / "usr/lib/systemd").glob("libsystemd-shared-*.so"))
    match = re.search(r"libsystemd-shared-(\d+)", found[-1].name) if found else None
    return match.group(1) if match else "na"


def freezable(root, uid):
    """The user manager's cgroup v2 freeze file exists and is ours (systemctl --user freeze can work)."""
    path = root / f"sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/cgroup.freeze"
    try:
        return "1" if path.stat().st_uid == uid else "0"
    except OSError:
        return "0"


def module(name):
    import importlib.util
    try:
        return "1" if importlib.util.find_spec(name) is not None else "0"
    except (ImportError, ValueError):
        return "0"


def lan_api_state(home):
    try:
        import lan_api
        return "on" if lan_api.load_state(home)["enabled"] else "off"
    except Exception:  # noqa: BLE001 - the probe never fails Home
        return "na"


def probe_line(home=None, root=Path("/"), run=subprocess.run, statvfs=getattr(os, "statvfs", None),
               uid=None, python=None):
    root = Path(root)
    home = Path.home() if home is None else Path(home)
    uid = (os.getuid() if hasattr(os, "getuid") else 0) if uid is None else uid
    mem = meminfo(root)
    cores, model, avx2 = cpu(root)
    iface, driver = wifi(root)
    ssd = root / SSD_MOUNT
    has = [t for t in TOOLS if any((root / d / t).exists() for d in BIN_DIRS)]
    userns = (read(root / "proc/sys/user/max_user_namespaces") or "na").strip()
    clone = (read(root / "proc/sys/kernel/unprivileged_userns_clone") or "na").strip()
    fields = [
        ("arch", platform.machine()), ("kernel", platform.release()),
        ("py", python or platform.python_version()), ("venv", module("venv")), ("ensurepip", module("ensurepip")),
        ("pip", module("pip")), ("systemd", systemd_version(root)),
        ("cg2", "1" if (root / "sys/fs/cgroup/cgroup.controllers").exists() else "0"),
        ("freeze", freezable(root, uid)), ("userns", userns), ("userns_clone", clone),
        ("cpus", cores), ("avx2", int(avx2)), ("cpu", model),
        ("mem_mib", mem.get("MemTotal", "na")), ("avail_mib", mem.get("MemAvailable", "na")),
        ("swap_mib", mem.get("SwapTotal", "na")),
        ("sd_free_gib", free_gib(home, statvfs)),
        ("ssd_free_gib", free_gib(ssd, statvfs) if os.path.ismount(ssd) else "unmounted"),
        ("wifi", driver), ("ap", ap_capable(iface, run)), ("fb0", "1" if (root / "dev/fb0").exists() else "0"),
        ("listen", listening(root)), ("lan_api", lan_api_state(home)),
        ("has", "+".join(has) or "none"),
    ]
    line = PREFIX + " " + " ".join(f"{k}={clean(v, 72 if k in ('has', 'listen') else 24)}" for k, v in fields)
    return line[:MAX_LINE]


def log_probe(home=None):
    """Print the line once; any failure becomes a short reason, never a traceback."""
    try:
        line = probe_line(home)
    except Exception as exc:  # noqa: BLE001 - Home must keep running
        line = f"{PREFIX} failed={clean(type(exc).__name__, 48)}"
    print(line, flush=True)
    return line


if __name__ == "__main__":
    log_probe()
    sys.exit(0)
