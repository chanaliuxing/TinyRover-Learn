"""Build one signed TinyRover and Muse overlay release (tinyrover_overlay) for an installed Home, from the clean commit.

    python3 deckai-linux/build_tinyrover_overlay.py --home HOME_BUNDLE --home-release SHA256 --public-key release.pub \
        --signing-key KEY --mode stage-b [--restart-station NONCE --expected-boot BOOT] \
        [--worker WORKER_BUNDLE | --consumer-worker SHA256] --out NEW_DIR

--worker carries the signed voice worker with the Muse router (build_muse_worker.py), at most 8 MiB. A restore
overlay names the pinned Home's own worker, still on the Deck, and Talk goes back to it (--consumer-worker SHA256:
another one). A stage-b overlay without --worker may name a worker too: Talk goes back to it, the rover goes on.
--restart-station needs --expected-boot; without both the package holds no restart order.
Every stage-b package carries tinyrover_shadow_order.py and shadow-diag/{tinyrover_shadow_diag,tinyrover_still}.py:
the Learn page shows the shadow results and runs the check again on a tap. It also carries tinyrover_live.py, once, as a
module: the Learn page's live camera view and its worker. --shadow-diag NONCE BOOT adds the one signed
run after the install (tinyrover-shadow-diag.json); without it nothing runs until the owner taps. No viewer is served.
--reboot-order NONCE BOOT12 reboots the Deck once, on that boot, after the release is kept (power_order; needs power-v1).
--sd-models NONCE delete whisper-tiny whisper-base smolvlm2 cosyvoice3 orders the one-time SD model cleanup, and
NONCE restore SET... copies sets back from the SSD; without it the package leaves the SD models alone.

--mouth-bank carries the 16-picture speaking mouth for a Home that has none (home_mouth16: the bank at the middle head
level, about 300 KB). It needs Pillow and this commit's portrait sources, and refuses a Home whose MID tile this
commit does not reproduce.

--talk-setting tts_threads=3 (repeatable; voice_runtime.TALK_OPTIONS) changes a Talk setting on the Deck without a
new worker. It stays there until another package sets it: a package without the option leaves it alone. A worker
that does not know a setting ignores the whole file, so send one only for a worker of this commit or newer.

--talk-dnd on 21:00 07:00 sets Talk's do-not-disturb window on the Deck (talk_dnd) once, after the package is kept;
the owner's later changes in Settings -> Sound stay.

Members are read with `git show HEAD:...`, so the bytes are the committed ones on any checkout, and the zip has
fixed times: the same commit and Home give the same app.pyz.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import zipfile

from app_release import FILES, check_bundle, hex_id
from battery_worker_cache import WORKER_LIMIT
from muse_vendor import muse_files

# app.pyz bytes besides a carried worker (the worker has its own WORKER_LIMIT). An install still lands on the microSD
# (~/.deckai-managed/cache/versions on the SD-booted home: ssh_release.endpoint_main, app_release.Releases), where a
# carried worker (about 6 MB) dominates each write. 1.5 MiB covers code (about 400 KB), the mouth bank (about 350 KB)
# and the probe's prompts (about 260 KB) with room for UI work; send --consumer-worker when the worker is unchanged.
OVERLAY_LIMIT = 3 << 19
# --talk-probe ... quality carries QUALITY's 37 prompts instead of the ten (about 1.3 MB packed).
QUALITY_PROBE_LIMIT = 3 << 20
PINS = ("tinyrover/lock.json", "tinyrover/source.json", "tinyrover/deck-native.patch")
MODULES = {"stage-b": ("home_theme.py", "models_panel.py", "rover_ble.py", "tinyrover_restart.py", "tinyrover_service.py",
                       "tinyrover_station.py",
                       "muse_ble.py", "muse_link.py", "muse_panel.py", "muse_qr.py", "muse_setup.py", "muse/lock.json"), "restore": ()}
SAME = ("home_recovery.py",)   # must equal the pinned Home's copy, as must PINS
MODULES["stage-b"] += ("tinyrover_ready.py",)
MODULES["stage-b"] += ("tinyrover_learn.py", "tinyrover_keep.py", "learn_panel.py")   # models_panel imports learn_panel
MODULES["stage-b"] += ("sd_model_cleanup.py",)
MODULES["stage-b"] += ("release_prune.py",)
MODULES["stage-b"] += ("tinyrover_shadow_order.py",)   # learn_panel's shadow results and tinyrover_learn.do_diag
MODULES["stage-b"] += ("tinyrover_pipeline.py",)   # tinyrover_learn.hold/ready_job and tinyrover_station: intake, check, shadow
SHADOW_SCRIPTS = ("tinyrover_shadow_diag.py", "tinyrover_still.py")  # = tinyrover_shadow_order.SCRIPTS, under shadow-diag/
# The Learn page's live camera view: tinyrover_live is both its Home half and the worker (Starter copies this module
# out of the package; one copy only, the overlay has little room left).
MODULES["stage-b"] += ("tinyrover_live.py",)
# models_panel's 小车 page (owner requirement 1): Drive / Observe / Learn, and the read-only Observe page.
MODULES["stage-b"] += ("tinyrover_web.py", "tinyrover_web_data.py", "tinyrover_web_ui.py",
                       "tinyrover_menu.py", "tinyrover_observe.py")
# Home's Talk tap recorder (consumer_voice.EarlyMic) on the worker's built-in microphone; the pinned Home has
# only an older consumer_voice and neither of the other two.
HOME_VOICE = ("consumer_voice.py", "jupiter_conversation_audio.py", "battery_voice_guard.py")
MODULES["stage-b"] += HOME_VOICE
# models_panel's per-model SSD / SD card choice; the pinned Home's model_storage has none of it.
MODULES["stage-b"] += ("model_storage.py",)
# This consumer_voice reads live_voice.mouth, which the pinned Home's live_voice has not: Home packs avatar/live_voice.py.
AVATAR = {"stage-b": ("live_voice.py",), "restore": ()}
# The 16-picture mouth (home_mouth16): bank constants and talk.mouth for the renderer methods it puts in.
MODULES["stage-b"] += ("standby_motion.py", "talk_panel.py", "home_mouth16.py")
# The idle screen-off and power button (tinyrover_overlay.screen_loop) and the boot timing and quicker boot1
# (tinyrover_overlay.boot_line, home_mouth16.quick_boot); the pinned Home has neither.
MODULES["stage-b"] += ("home_screen.py", "home_boot.py")
MODULES["stage-b"] += ("power_order.py",)   # tinyrover_overlay.reboot_order: --reboot-order
MODULES["stage-b"] += ("talk_dnd.py",)      # Talk's do-not-disturb window: consumer_voice, home_mouth16, talk_dnd_order
MODULES["stage-b"] += ("talk_lines.py",)    # Talk text in parts the 384-byte logs op reads: talk_probe, --talk-log-replay
# Manual drive (docs/tinyrover-manual-drive.md): the Drive page, the Deck input down/up -> hold/REL bridge and the human
# drive capture (tinyrover_pipeline imports it). In every package; they act only when tinyrover_drive_build says so.
MODULES["stage-b"] += ("tinyrover_drive_build.py", "tinyrover_drive_panel.py", "tinyrover_drive_input.py",
                       "tinyrover_drive_capture.py")
DRIVE_BUILD = "tinyrover_drive_build.py"
MANUAL_PATCH = "tinyrover/manual-drive.patch"   # = tinyrover_service.MANUAL_PATCH_MEMBER


def renderer_methods(source):
    """home_mouth16.METHODS of home_standby.Renderer, as module-level functions (home_mouth16.MEMBER)."""
    import ast
    import textwrap
    from home_mouth16 import METHODS
    tree = ast.parse(source)
    renderer = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Renderer")
    found = {node.name: textwrap.dedent("    " + ast.get_source_segment(source, node))
             for node in renderer.body if isinstance(node, ast.FunctionDef) and node.name in METHODS}
    return "\n\n".join(found[name] for name in METHODS).encode() + b"\n"


def mouth_bank_members(repo, home_archive, read):
    """The bank members of home_mouth16: the 16 lip-colour-locked bank patches at MID as differences to the pinned
    Home's own MID tile, which this commit's builder must reproduce byte for byte (else the patches would not register)."""
    import home_mouth16 as M
    import standby_motion as motion
    from PIL import Image
    import build_home_standby as H
    from portrait_stage import load_matte, registered_cutout
    master = H.read_master(repo)
    matte = load_matte(repo, master)
    portrait = registered_cutout(master, master, matte)
    tile = H.portrait_tile(portrait, motion.MID)
    stored = tile.transpose(Image.Transpose.ROTATE_270).tobytes("raw", "BGRX")
    if stored != home_archive.read(motion.name(motion.MID, True)):
        raise ValueError("this commit does not reproduce the pinned Home's portrait tile")
    members = {M.MEMBER: renderer_methods(read("home_standby.py").decode())}
    for index, frame in enumerate(H.read_mouth_bank(repo), 1):
        patch = H.bank_patch(tile, H.portrait_tile(registered_cutout(master, frame, matte), motion.MID))
        members[M.BANK.format(index=index)] = M.encode(
            patch.transpose(Image.Transpose.ROTATE_270).tobytes("raw", "BGRX"), stored)
    return members


def package(source, home, home_release, public_key, signing_key, mode, nonce, output, worker=None, worker_id=None,
            boot=None, sd_models=None, talk=None, mouth_bank=False, shadow_diag=None, probe=None, reboot=None,
            talk_log_replay=None, dnd=None, manual_drive=False):
    git = lambda *args: subprocess.check_output(["git", "-C", str(source.parent), *args], timeout=30)
    if git("status", "--porcelain", "--untracked-files=no").strip():
        raise ValueError("exact clean committed source required")
    commit = git("rev-parse", "HEAD").decode().strip()
    read = lambda name: git("show", f"HEAD:deckai-linux/{name}")
    base = check_bundle(home, public_key, home_release)
    members = {"__main__.py": read("tinyrover_overlay.py")}
    same = SAME + (PINS if mode == "stage-b" else ())
    with zipfile.ZipFile(home / "app.pyz") as archive:
        for name in same:
            members[name] = read(name)
            if members[name] != archive.read(name):
                raise ValueError(f"{name} differs from the pinned Home's")
        if mode == "restore" and worker_id is None:
            if "consumer-worker" not in archive.namelist():
                raise ValueError("the Home names no voice worker: give --consumer-worker")
            worker_id = archive.read("consumer-worker").decode("ascii").removesuffix("\n")
    members.update({name: read(name) for name in MODULES[mode]})
    members.update({name: git("show", f"HEAD:avatar/{name}") for name in AVATAR[mode]})
    if mode == "stage-b":
        members.update(muse_files(source.parent, git))
        members.update({"shadow-diag/" + name: read(name) for name in SHADOW_SCRIPTS})
    if mouth_bank:
        if mode != "stage-b":
            raise ValueError("only a stage-b overlay carries the mouth bank")
        with zipfile.ZipFile(home / "app.pyz") as archive:
            members.update(mouth_bank_members(source.parent, archive, read))
    if worker is not None:
        if mode != "stage-b":
            raise ValueError("only a stage-b overlay carries a voice worker")
        if (worker / "app.pyz").stat().st_size > WORKER_LIMIT:
            raise ValueError("the voice worker is larger than 8 MiB")
        check_bundle(worker, public_key, hashlib.sha256((worker / "manifest.json").read_bytes()).hexdigest())
        with zipfile.ZipFile(worker / "app.pyz") as archive:
            if archive.read("avatar/muse_route.py") != git("show", "HEAD:avatar/muse_route.py"):
                raise ValueError("the voice worker has another Muse router than this commit")
        members.update({"worker/" + name: (worker / name).read_bytes() for name in FILES})
    if worker_id is not None:
        if worker is not None or not hex_id(worker_id, 64):
            raise ValueError("--consumer-worker is a release ID, for a package that carries no worker")
        members["consumer-worker"] = worker_id.encode() + b"\n"    # Home's own import (consumer_voice) follows it
    if manual_drive:
        # The separate opt-in build: the one place MANUAL_DRIVE becomes True, with the station patch it needs.
        if mode != "stage-b":
            raise ValueError("only a stage-b overlay carries manual drive")
        build = members[DRIVE_BUILD]
        if build.count(b"\nMANUAL_DRIVE = False\n") != 1 or b"\nMODEL_DRIVE = False" not in build:
            raise ValueError("tinyrover_drive_build.py is not the default build")
        members[DRIVE_BUILD] = build.replace(b"\nMANUAL_DRIVE = False\n", b"\nMANUAL_DRIVE = True\n")
        members[MANUAL_PATCH] = read(MANUAL_PATCH)
    members["base-home.json"] = json.dumps({"release": home_release, "sha256": base["sha256"]}, sort_keys=True).encode()
    members["overlay.json"] = json.dumps({"mode": mode}).encode()
    if nonce is not None or boot is not None:
        from tinyrover_restart import MEMBER, check_order
        if mode != "stage-b":
            raise ValueError("only a stage-b overlay restarts the station")
        members[MEMBER] = json.dumps(check_order({"nonce": nonce, "boot": boot}), sort_keys=True).encode()
    if shadow_diag is not None:
        import tinyrover_shadow_order as O
        from tinyrover_restart import check_order
        if mode != "stage-b":
            raise ValueError("only a stage-b overlay carries the shadow diagnostic")
        members[O.MEMBER] = json.dumps(check_order(dict(zip(("nonce", "boot"), shadow_diag))),
                                       sort_keys=True).encode()
    if reboot is not None:
        import power_order as P
        if mode != "stage-b":
            raise ValueError("only a stage-b overlay carries the reboot order")
        members[P.MEMBER] = json.dumps(P.check(dict(zip(("nonce", "boot"), reboot))), sort_keys=True).encode()
    if talk_log_replay is not None:
        from talk_lines import REPLAY_MEMBER, check_replay
        if mode != "stage-b" or check_replay({"last": talk_log_replay}) is None:
            raise ValueError("--talk-log-replay takes 1 to 50 turns, in a stage-b overlay")
        members[REPLAY_MEMBER] = json.dumps({"last": talk_log_replay}).encode()
    if sd_models is not None:
        from sd_model_cleanup import MEMBER as SD_MEMBER, check_order as check_sd_order
        if mode != "stage-b":
            raise ValueError("only a stage-b overlay changes the SD models")
        members[SD_MEMBER] = json.dumps(check_sd_order(sd_models), sort_keys=True).encode()
    if talk is not None:
        from tinyrover_overlay import TALK
        from voice_runtime import valid_talk_options
        if mode != "stage-b" or not talk or not valid_talk_options(talk):
            raise ValueError("Talk settings are voice_runtime.TALK_OPTIONS, in a stage-b overlay")
        members[TALK] = json.dumps(talk, sort_keys=True).encode()
    if dnd is not None:
        from tinyrover_overlay import DND
        import talk_dnd
        if mode != "stage-b":
            raise ValueError("only a stage-b overlay sets do-not-disturb")
        members[DND] = json.dumps(talk_dnd.validate(dnd), sort_keys=True).encode()
    if probe is not None:
        from talk_probe import MEMBER as PROBE_MEMBER, check_order as check_probe, members as probe_members, \
            quality as quality_probe
        if mode != "stage-b":
            raise ValueError("only a stage-b overlay runs the Talk probe")
        members[PROBE_MEMBER] = json.dumps(check_probe(probe), sort_keys=True).encode()
        members["talk_probe.py"] = read("talk_probe.py")
        for name in probe_members(probe):
            members[name] = read(name)
    output.mkdir(mode=0o700)
    app = output / "app.pyz"
    with zipfile.ZipFile(app, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in sorted(members.items()):
            info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.create_system, info.external_attr, info.compress_type = 3, 0o644 << 16, zipfile.ZIP_DEFLATED
            archive.writestr(info, data)
    body = app.read_bytes()
    carried = len(members["worker/app.pyz"]) if "worker/app.pyz" in members else 0
    limit = QUALITY_PROBE_LIMIT if probe is not None and quality_probe(probe) else OVERLAY_LIMIT
    if len(body) - carried > limit:
        raise ValueError(f"the overlay is larger than its limit ({len(body) - carried} bytes)")
    manifest = json.dumps({"schema": 1, "sha256": hashlib.sha256(body).hexdigest(), "size": len(body),
                           "source_commit": commit}, sort_keys=True).encode("ascii")
    (output / "manifest.json").write_bytes(manifest)
    subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(signing_key), "-out", str(output / "manifest.sig"),
                    str(output / "manifest.json")], check=True, timeout=30)
    release = hashlib.sha256(manifest).hexdigest()
    check_bundle(output, public_key, release)
    return {"manifest_sha256": release, "app_sha256": hashlib.sha256(body).hexdigest(), "app_bytes": len(body),
            "mode": mode, "source_commit": commit, "base_home": home_release, "members": sorted(members)}


def probe_order(words):
    """--talk-probe NONCE BOOT [quality] as the order talk_probe.check_order takes."""
    if len(words) not in (2, 3) or words[2:] not in ([], ["quality"]):
        raise ValueError("--talk-probe takes NONCE BOOT [quality]")
    return dict(zip(("nonce", "boot", "mode"), words))


def talk_setting(text):
    """key=value: a JSON value (3, true), or a word ("asr")."""
    key, sign, value = text.partition("=")
    if not sign:
        raise argparse.ArgumentTypeError("expected key=value")
    try:
        return key, json.loads(value)
    except ValueError:
        return key, value


def dnd_order(values):
    state, start, end = values
    if state not in ("on", "off"):
        raise ValueError("--talk-dnd takes on|off START END")
    return {"on": state == "on", "start": start, "end": end}


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--home", type=Path, required=True)
    p.add_argument("--home-release", required=True)
    p.add_argument("--public-key", type=Path, required=True)
    p.add_argument("--signing-key", type=Path, required=True)
    p.add_argument("--mode", choices=sorted(MODULES), required=True)
    p.add_argument("--restart-station", metavar="NONCE")
    p.add_argument("--expected-boot", metavar="BOOT", help="12 hex, as boot= in the Deck's STATION line")
    p.add_argument("--shadow-diag", nargs=2, metavar=("NONCE", "BOOT"),
                   help="8-32 hex nonce and the 12 hex boot: one still read and diagnostic shadow run after the install")
    p.add_argument("--reboot-order", nargs=2, metavar=("NONCE", "BOOT12"),
                   help="8-32 hex nonce and the 12 hex boot: one reboot of the Deck once this release is kept (power-v1)")
    p.add_argument("--worker", type=Path)
    p.add_argument("--consumer-worker", metavar="SHA256")
    p.add_argument("--sd-models", nargs="+", metavar="ORDER",
                   help="NONCE delete|restore SET...: one order for the superseded models on the microSD (sd_model_cleanup)")
    p.add_argument("--talk-setting", type=talk_setting, action="append", metavar="KEY=VALUE")
    p.add_argument("--talk-probe", nargs="+", metavar="NONCE BOOT [quality]",
                   help="one remote ten-turn Talk measurement (talk_probe), on the Deck boot BOOT; with quality, "
                        "the answer-quality run (talk_probe.QUALITY) instead")
    p.add_argument("--mouth-bank", action="store_true",
                   help="carry the 16-picture speaking mouth at MID (home_mouth16; needs Pillow and the repo's portrait sources)")
    p.add_argument("--talk-log-replay", type=int, metavar="N",
                   help="once after Home's start, print the last N turns of the owner's SSD turn log in parts the "
                        "logs op can read (talk_lines.replay_turn_log)")
    p.add_argument("--talk-dnd", nargs=3, metavar=("on|off", "START", "END"),
                   help="Talk's do-not-disturb window (talk_dnd), HH:MM in 30-minute steps; set once on the Deck")
    p.add_argument("--manual-drive", action="store_true",
                   help="the separate manual-drive build: the Drive page may hold the car (station --manual-hold, "
                        "--no-remote-drive kept); never a model. Without it the package refuses every /bench hold")
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    try:
        print(json.dumps(package(Path(__file__).resolve().parent, a.home, a.home_release, a.public_key, a.signing_key,
                                 a.mode, a.restart_station, a.out.absolute(), a.worker, a.consumer_worker,
                                 a.expected_boot,
                                 None if a.sd_models is None else {"nonce": a.sd_models[0], "action": "".join(a.sd_models[1:2]),
                                                                   "sets": a.sd_models[2:]},
                                 None if a.talk_setting is None else dict(a.talk_setting), a.mouth_bank,
                                 a.shadow_diag,
                                 None if a.talk_probe is None else probe_order(a.talk_probe),
                                 a.reboot_order, a.talk_log_replay,
                                 None if a.talk_dnd is None else dnd_order(a.talk_dnd),
                                 a.manual_drive), sort_keys=True))
        return 0
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        p.exit(2, f"TinyRover overlay stopped: {exc}\n")


if __name__ == "__main__":
    sys.exit(main())
