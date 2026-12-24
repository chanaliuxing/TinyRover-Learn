# TinyRover on the Deck: standalone closed loop. Runtime environment and interface spec

Status (2026-12-20, v3): **Stage A is built** (section 16): the native environment with its lock and
gates, the R1 bind, the TinyRover patch series, the acceptance with its result line, and the
synthetic body-record consumer (section 17). The probe line (`deckai-linux/tinyrover_probe.py`) prints
at Home start and once more 60 s later. The Home TinyRover page and the capture/labeling UI come later.
Nothing is deployed.

Authoritative input: the owner's v2 handoff, "TinyRover Deck 单机闭环交付"
(`<local path, not mirrored>`; v1, Mac as the host, is superseded).
TinyRover source: `chanaliuxing/TinyRover-Learn`, LearnKit commit
`fec654b0c8af0b92571cde7b51ec735e078a774a` (owner repin 2026-12-21; was a0cf130, before that e257b67), package
`hardware/TinyRover-CoreS3-v1.0-RC1` (below: `pkg/`). TinyRover files and lines named below were read
at a0cf130 unless stated. `pkg/host/` is byte-identical between e257b67 and a0cf130; a0cf130 adds the CoreS3
body model (`pkg/firmware/cores3/TinyRover/BodyModel.h`, `pkg/docs/Body-Model.md`). fec654b adds LearnKit
capture provenance (`pkg/host/capture_context.py`; changes to `donkey_queue.py`, `donkey_replay.py`,
`station.py`, `train.py` and their tests) and changes no requirements, Dockerfile or Python deps, so
`lock.json` is unchanged.

## Owner decisions (confirmed 2026-12-20)

These were proposed as defaults in v2 and are now confirmed by the owner:

1. **Ports.** The DeckAI LAN API moves to **8766** (`lan_api.py:48`, `LAN_API.md`). 8765 belongs to the
   TinyRover rover link (compiled into the CoreS3, `Link.h:242`). The two can run together.
2. **Deck address.** A **DHCP reservation** on the owner's router. The Deck changes nothing.
3. **Colour.** **Synthetic only** until the owner gives the colour-capture commit. compare-paired runs
   on synthetic pairs only (section 5).
4. **Delivery retrieval.** One **read-only op on the existing signed release endpoint** that streams
   only the delivery tarball (section 13; not built in Stage A).
5. **CoreS3 setup.** The CoreS3's existing **phone SETUP page** (SoftAP): SSID, password, Deck IPv4,
   key. The Deck stores no Wi-Fi password and has no BLE provisioning path.
6. **Recordings and retention (2026-12-21).** Hand-pushed clips are formal data (sections 5, 19); how long each
   kind of recording stays is in section 20.
7. **WebSocket drop during capture.** The episode ends as **disconnected** and is **excluded from
   formal data**. The station already writes no `DONE` for it (`Run.close(False)`); patch P1 adds a
   `DISCONNECTED` marker so the Home review list can show it. Training skips it (no `DONE`).

```
PRAGMATIC GATE
- Business need: the owner wants the Deck to be TinyRover's only host (capture, labeling, training,
  evaluation, shadow), with the Mac unplugged.
- Evidence: B. The owner's v2 handoff, and the pinned commit's host code assumes a Mac/Linux
  desktop with Docker and a browser. The Deck OS has neither (section 1).
- Ladder rung: 4 (new feature). Reuse TinyRover's own station/queue/replay/shadow code unchanged
  where possible (rung 2), and reuse DeckAI's existing mechanisms: the SSD bind, the transient user
  units, the power/thermal/Talk gates, Home pages and log lines.
- Mature code touched: model_storage.py (root SSD bind). Fix risk is medium: it is root code on the
  owner's SteamOS disk. Problem risk: without an exec-allowed folder, TF cannot load. Section 10 R1
  keeps the models bind path unchanged.
- In scope now (Stage A): native env + lock + gates, R1, patch series P1/P2/native backend,
  acceptance + result line, synthetic body records + export (sections 16-17).
- Backlog: Home TinyRover page, capture/labeling UI, station/watcher units, delivery op. Stage D
  (real driving) is spec only.
- New complexity: tinyrover_service.py (one entry point), tinyrover_body.py (read-only records).
- Stop rule: original problem solved + core works + no major regression + no new money risk → freeze.
```

## 0. Stages (from the v2 handoff, section 5)

| Stage | What runs on the Deck | Gate to the next stage |
|---|---|---|
| A. Software acceptance | provision → acceptance (the six TinyRover test scripts), synthetic only, network-isolated | acceptance PASS, recorded in `acceptance.json` |
| B. CoreS3 direct link, static bench | station + Home TinyRover page; capture one bench round, restart, stall recovery. Motor output physically isolated. | owner confirms on the Deck |
| C. Real routes, closed loop | Deck-side labeling and sealing → watcher trains → gray vs color on independent routes → export → read-only shadow | candidate passes the promotion gates, plus shadow evidence |
| D. Real driving | **not built now.** Only after a human approves a candidate on the Deck (section 9) | separate on-car acceptance |

## 1. Capability facts

Sources:
- **derived (image)**: the DeckAI image definition. `deckai-linux/packages.txt` says "Minimal x86_64
  Arch userspace; kernel supplied separately by Valve". Also `deckai-linux/build-image.sh`,
  `stage_dev_sd.py`, the `systemd/` units, and the resolved package lock of the last archived build,
  `<local path, not mirrored>` (283 packages).
  The live SD may have been built later. Package versions are confirmed by `py` and `systemd` in the probe line.
- **derived (code)**: DeckAI source at 509a37f.
- **measure**: only the Deck can say. The probe line field is named in the last column.

The brief said the OS is "Debian-based". The image definition says otherwise: it is an Arch
userspace built with pacstrap, from a pinned closure that includes Valve's packages. Python is the
Arch package `python 3.13.5-1`, which matches the builder VM's 3.13.5. Arch, unlike Debian, does not
split out venv/ensurepip. The probe confirms this (`venv=`, `ensurepip=`).

| Fact | Value | Source | Probe field |
|---|---|---|---|
| CPU arch / ABI | x86_64, glibc 2.41, gcc-libs 15.1 | derived (image) | `arch` |
| Kernel | Valve's neptune kernel, version not pinned here | measure | `kernel` |
| CPU | Steam Deck LCD APU: 4 Zen 2 cores / 8 threads with AVX2 (TF wheels need AVX) | derived (hardware: `lcd256`, RTL8822CE) | `cpus`, `cpu`, `avx2` |
| RAM | 16 GB LPDDR5, part reserved as VRAM; exact MemTotal unknown | measure | `mem_mib`, `avail_mib`, `swap_mib` |
| Python | `/usr/bin/python3` 3.13.5. No system pip (no `python-pip` in the lock) | derived (image) | `py`, `pip` |
| venv / ensurepip | expected yes (Arch `python` ships both) | measure | `venv`, `ensurepip` |
| Pillow for Home | `python-pillow`, required by build-image.sh when `DECKAI_HOME_PROFILE=1` | derived (image) | n/a |
| aiohttp, numpy, TF | not in the image | derived (image) | n/a |
| Docker / Podman | absent: not in packages.txt or the lock | derived (image) | `has` |
| git | absent | derived (image) | `has` |
| systemd | 257.7 (`systemd 257.7-2.51`). Home is the user unit `deckai-app.service`, with linger for `deckai` (`stage_dev_sd.py:149-165`) | derived (image + code) | `systemd` |
| Transient user units | used today: `systemd-run --user` for model fetch (`model_fetch.py:126-135`) and the LAN API (`lan_api.py:157-163`) | derived (code) | `has` (systemd-run) |
| cgroup v2 + freeze of user units | systemd 257 on the unified hierarchy supports `systemctl --user freeze`; the user manager's `cgroup.freeze` must be writable by `deckai` | measure | `cg2`, `freeze` |
| `PrivateNetwork=` in user units / `unshare -rn` | both need unprivileged user namespaces | measure | `userns`, `userns_clone`, `has` (unshare) |
| Browser / webview | **none**: no chromium, firefox, webkit2gtk, qtwebengine, cage or weston in the lock | derived (image) | `has` |
| Display stack | no compositor and no X/Wayland. Home draws its own RGBA frames into `/dev/fb0` (`startup_page.py:77-102`), with touch and gamepad from evdev (`talk_keyboard.py`) | derived (code) | `fb0` |
| Gamepad tokens Home reads today | A, B, L1, R1, VIEW, MENU, D-pad (`talk_keyboard.py:23-26`). X/Y (BTN_WEST/NORTH 307/308) not mapped yet | derived (code) | n/a |
| Wi-Fi chip | RTL8822CE (LCD Deck), kernel driver rtw88 | derived (repo docs) | `wifi` |
| Wi-Fi mode | NetworkManager 1.52.1 + wpa_supplicant 2.11, station mode. **No dnsmasq or hostapd** in the image, so NM's hotspot (`ipv4.method shared`, which runs dnsmasq) cannot work without an image change. The AP capability flag needs measuring | derived (image) | `ap`, `has` |
| Firewall | `iptables 1.8.11` binary present. No nft, and no rule-loading unit in the image definition. Inbound filtering is assumed to be none | derived (image) / measure | `has`, `listen` |
| Listening ports | 2222/tcp (`deckai-wifi-maintenance.service`, sshd with a forced-command release endpoint). **8766/tcp when the LAN API is on** (`lan_api.py:48`; moved from 8765, owner decision 1). Others unknown | derived (code) / measure | `listen`, `lan_api` |
| Free disk, SD home | unknown | measure | `sd_free_gib` |
| Free disk, SSD | the btrfs SteamOS home, reached through the models bind at `/var/lib/deckai/model-store` | measure | `ssd_free_gib` |
| Persistent writable dirs | `/home/deckai` (SD, ext4) and the SSD folder `@home/deck/DeckAI/*` through root binds (`model_storage.py`) | derived (code) | n/a |
| Network into the Deck | only the signed release channel, plus 20-line journal tails of `DECKAI_*` lines under 512 bytes | derived (code) | n/a |

The probe runs once at every Home start, in a daemon thread
(`home_standby.py`, right after `log_ssd_diagnostic`). Example with **illustrative values, not
measured**:

```
DECKAI_TINYROVER_PROBE arch=x86_64 kernel=6.11.11-valve24-2-neptun py=3.13.5 venv=1 ensurepip=1 pip=0
systemd=257 cg2=1 freeze=1 userns=63320 userns_clone=na cpus=8 avx2=1 cpu=AMD_Custom_APU_0405
mem_mib=14824 avail_mib=11900 swap_mib=0 sd_free_gib=40.1 ssd_free_gib=212.4 wifi=rtw88_8822ce ap=yes
fb0=1 listen=2222 lan_api=off has=nmcli+iptables+unshare+systemd-run
```

(One line on the Deck; wrapped here.) It reads /proc, /sys, statvfs and file presence, and runs
`nmcli -t -g WIFI-PROPERTIES.AP device show <wifi>` with a 3 s timeout. It reports no IP address,
interface name, SSID, path or key. It is capped at 511 bytes
(`deckai-linux/test_tinyrover_probe.py`).

## 2. Architecture on the Deck

```
CoreS3 ──ws://<Deck Wi-Fi IPv4>:8765/rover (HMAC-SHA256 per message)──▶ station.py (user unit)
                                                                          │ writes captures/<episode>/
          Home (deckai-app, /dev/fb0) ◀──GET /state, /image (loopback 8787, X-Station)──┤
          TinyRover page: preview, FINISH/route, review + labels ──POST review labels──▶┘
watcher (donkey_queue.py watch, user unit, no network, freezable) ◀── reads sealed captures (read-only)
          └─▶ state/training.sqlite, candidates, shadow-ready/
shadow (donkey_shadow.py, user unit) ──GET loopback 8787──▶ shadow.jsonl  (no drive path)
```

All TinyRover processes run as `deckai`, from the venv on the SSD folder (section 10). They are
started by one DeckAI entry point, `tinyrover_service.py` (section 11), as transient `systemd-run
--user` units, the same mechanism as model fetch and the LAN API.

## 3. CoreS3 → Deck link

What the pinned code does (`pkg/docs/Protocol.md`; `pkg/host/station.py`;
`pkg/firmware/cores3/TinyRover/Link.h:242`; `Setup.h`):
- The CoreS3 is a WebSocket **client** to `ws://<host IPv4>:8765/rover`. The host IPv4 is a literal
  stored in the CoreS3's NVS. The port and path are compiled in (`Link.h:242`), so the Deck **must**
  listen on 8765.
- Every message starts with a 32-byte HMAC-SHA256 under the 32-hex pairing key. CoreS3 → host: one
  UTF-8 JSON line + LF (+ a grayscale JPEG for `frame`), at most 74,000 bytes. Host → CoreS3: 8 ASCII
  fields, `session serial HB|MOVE|STOP seq arm action pulse_ms ttl_ms`. The station accepts one car,
  rejects browsers (`Origin` header), needs a `hello` within 4 s, then sends HB about every 90 ms.
  Frames start only after a valid HB.
- Frames are 320×240 grayscale JPEGs (`station.py:63-70`, `validate_image` requires mode `L`). The
  firmware checks frame age independently at 280 ms; the host filters at 260 ms
  (`FRAME_MAX_AGE_NS = 280_000_000`).
- Telemetry per frame: `capture_us/send_us/ms`, `front/rear/sonar`, `imu`, `hit/tilt`,
  `light/env/battery`, `ack`, `arm/active/last/...` (Protocol.md, message table).
- Disconnects: `CORES3-WEBSOCKET-2026-12-20.md` (repo root) shows the CoreS3 sending FIN then RST
  about 10 s after accept, and reconnecting by itself after about 15 s with the same boot epoch. The
  station logs `disconnected` / `connected` / `preview_resumed`. The trigger (a possible 120 ms
  `esp_websocket_client_send_bin` timeout) is unconfirmed. Sessions in that log lasted 10 s and 155 s before the drop, each followed by a gap of about 15 s.
  **The Deck must expect repeated reconnects and recover without intervention.** The station already does.

Deck design:
- **Transport: the same 2.4 GHz-reachable LAN as the Deck** (recommended). The CoreS3 SETUP page
  accepts only 2.4 GHz networks. The Deck can be on the router's 5 GHz band if it is the same L2
  subnet without client isolation. That needs no root change.
- **Deck hotspot: not recommended now.** It needs dnsmasq (absent; an image change) and an
  AP-capable rtw88 mode (probe `ap=`). A single-radio AP would also drop the Deck's home Wi-Fi,
  which is the only release and diagnostics channel. Not planned (owner decision 2).
- **Stable address** (owner decision 2). The CoreS3 stores a literal IPv4; the Deck gets it from a
  DHCP reservation on the owner's router, with no Deck change. When the address changes anyway, the Home TinyRover page shows the current Deck IPv4, and the owner re-runs the
  CoreS3 SETUP. The station binds the Wi-Fi IPv4 found at unit start (`--rover-bind <addr>`). The
  service restarts the station when NM reports a new address. Never `0.0.0.0`: that would also
  listen on USB gadget links.
- **Port 8765** (owner decision 1): the LAN API now listens on 8766, so the station and the LAN API
  can run together. The station unit (later) refuses to start if 8765 is taken (status reason
  `port_8765_busy`).
- **Pairing / credentials.**
  - The Deck generates the pairing key once with the station's own `pair()` (`station.py:38-48`,
    32 lowercase hex), at `<store>/state/keys/rover-key` in the SSD TinyRover store. The directory is
    0700, the file 0600. (Owner 2026-12-21: the station, the watcher and all their state and keys stay
    in the store; nothing new is written under the SD home. This replaces the earlier SD location.)
  - The key is passed to the station with `--pair-key`. It is never printed: the station's own
    "首次配网密钥" print happens only when `--pair-key` is absent, and we always pass it.
  - It is never in a log line, the delivery tarball or `acceptance.json`.
  - Provisioning the CoreS3 (owner decision 5): the owner uses the CoreS3's existing SoftAP SETUP
    page from a phone (SSID, password, host IPv4, key). The Home TinyRover page shows the Deck IPv4
    and, after two taps from the built-in controller or touch, the key, for 60 s. The Deck stores no
    Wi-Fi password; there is no BLE path and no `wifi.json`.
- **Confirming the Deck is the car's host:** the station's `hello` gives `epoch` and `session`. The
  Home page shows "connected: device <name>, session <n>, reset reason <r>", from `/state`.

## 4. Console on the Deck's own screen

Fact: there is no browser, webview or compositor (section 1), so `dashboard.html` cannot be shown
as-is. Two options:

1. **Native Home page "TinyRover"** (recommended; no image change). Home already renders pages,
   touch, gamepad focus and the on-screen keyboard. The page is a loopback HTTP client of the
   station, using the same calls the dashboard and `donkey_shadow.py` use:
   - `GET /state`: `camera live|stalled|waiting`, `frame` (seq, session, fresh, age), `capture`
     (split, group), `completed_capture`, `finishing`, `msg`, `reset_reason`.
   - `GET /image` + `X-Frame`: shown scaled (320×240 → 640×480), at most 10 fps, only while the page
     is on screen.
   - `POST /input?a=FINISH&next_split=..&next_group=..`: end the round and lock. The station sends
     STOP, waits the last second, then writes `DONE`. `POST /input?a=STOP`.
   - `GET /reviews`, `/review/<episode>/...` and `POST /review/<episode>/labels` (`review.py:176-208`)
     for labeling (section 6).
   - The `X-Station` token: patch P1 (section 12) makes the station write it to `state/ui-token`
     (0600), so Home does not scrape the HTML.
2. **Add a browser to the image** (cage + a WebKit or Chromium kiosk). That is a large image change
   and a second UI stack beside Home. Not recommended; listed in section 13.

## 5. Capture on the Deck

The station already writes the v2 handoff's episode format (`station.py:72-104`):
`captures/<time_ns>-<epoch>-<session>/run.json` holds `{schema, device: hello, split, group,
created}`, alongside `events.jsonl` and `<seq>.jpg`. `DONE` is written only after a normal FINISH or
lock, once the locked state is observed. Episodes without `DONE` are kept for review and skipped
by training. Low space (< 256 MiB) disconnects the car.

- `--data <root>/captures --models <root>/models --pair-key ~/.config/deckai/tinyrover/rover-key
  --rover-bind <wifi ipv4> --split bench --group bench`. The default is bench. The split and group
  for the next round come from the Home page's FINISH (`next_split`, `next_group`, names
  `[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}`).
- **Formal demonstrations are hand-pushed clips (owner decision, 2026-12-21; replaces "driven on the
  CoreS3's own screen").** The car's motor power stays disconnected. The owner taps a direction on the Deck and
  pushes the car that way; the tapped direction is the label, on evaluation routes too. Limit: this proves the
  pipeline and gives a first camera model. It does not show driving ability, and an evaluation label is given
  while pushing, not by a separate review. The web hold or bench mode is still not a demonstration. Section 19.
- **Color.** **a0cf130 does not add RGB capture.** The camera runs `PIXFORMAT_RGB565` (`Camera.h`), but
  the firmware converts every frame to grayscale before sending: `Link.h:83-118` builds a gray buffer
  and encodes it with `fmt2jpg(..., PIXFORMAT_GRAYSCALE, ...)`. `pkg/host/` is unchanged from e257b67
  (`validate_image` accepts mode `L` only), and `donkey_replay` has no colour path. Neither side writes
  `color-samples.jsonl` or `color-<seq>.jpg`. The colour-capture commit stays open (question 1);
  until then the Deck is synthetic-only for colour (owner decision 3). The format the Deck will accept,
  per v2 section 3:
  - `color-samples.jsonl`: one JSON object per line, `{seq, capture_us, sha256, preview_sha256}`.
    `sha256` is the hash of `color-<seq>.jpg`, `preview_sha256` the hash of the gray `<seq>.jpg` of
    the same capture.
- Disk: about 10–15 KB per gray frame at about 10 fps, so roughly 0.5 GB per hour; color adds more
  (unmeasured). Captures go on the SSD folder. The SteamOS 10 GiB reserve from
  `model_storage.reserve("ssd")` is kept: the station is stopped below it.

## 6. Labeling on the Deck

**Superseded by section 19:** the label is given with the clip, so there is no review screen. The endpoint and its
rules below are what section 19 uses.

How it works today: `review.py` serves `/reviews` (the list of episodes) and `/review/<episode>`
(frames, the executed action, prediction, teacher and label events). Eval rounds hide
executed/predicted/teacher actions (`review.py:76-104`), so the human labels blind.
`POST .../labels` with `{revision, labels}` writes `labels.json`:
`{"<seq>": "STOP|F|B|L|R|FL|FR|BL|BR|SKIP"}`. Each seq must exist, and SIM or bench rounds are not
editable (`review.py:182-207`). The queue reads only `labels.json` for eval.

Deck UI (Home page, sub-view "Review"):
- **List:** sealed episodes with split, group, frame count and label coverage. Eval episodes are marked "blind".
- **Frame view:** the frame, its seq, and for train only the recorded action.
  - Navigation: L1/R1 or a touch swipe for previous/next frame; hold to scrub.
  - The 3×3 action pad on screen (touch), laid out as on the CoreS3:
    `FL F FR / L STOP R / BL B BR`.
  - Gamepad: the D-pad sets the direction (up=F, down=B, left=L, right=R; two directions pressed
    together give a diagonal). A = apply to the current frame, B = STOP, Y = SKIP, X = repeat the
    last label for the next frame. X and Y must be added to `talk_keyboard.PAD` (codes 307 and 308).
  - Only the built-in controller labels, the same rule as Home's microphone.
- **Save:** Home POSTs through the station's own endpoint, so one writer validates. It shows the
  returned revision.
- **Route assignment:** the split and group are chosen before the round (FINISH's `next_*`).
  - Correcting an episode's split or group later is not supported at a0cf130. `run.json` is the
    sealed truth. Open question 4.
  - Routes for evaluation: `state/routes.json`, `{"old":["heldout-old-a"],"new":["heldout-new-b"]}`.
    Edited on the Home page from the set of eval groups seen. Both lists must be non-empty and
    disjoint (validated by `donkey_replay.validate_routes`).

## 7. Training, evaluation, compare-paired, export

The contracts are unchanged from the v2 handoff, sections 3 and 4, using the repo's own code:
- **Watcher:** `donkey_queue.py --db <root>/state/training.sqlite watch --data <root>/captures --routes
  <root>/state/routes.json --scratch <root>/state --shadow-ready <root>/state/shadow-ready`. This is
  the exact command `vision_service.py start` runs inside Docker, here as the user unit
  `deckai-tinyrover-watch.service`.
  - It freezes inputs, reuses a job for the same manifest, and does the first generation from scratch,
    later ones with LoRA.
  - It reports `need_demonstrations`, `need_holdout_routes` and `route_plan_mismatch`.
  - It keeps the previous passing candidate on a tie or a failure, and resumes after interruption.
  - All of this is existing behaviour, not reimplemented.
- **Promotion gates** are the repo's, unchanged:
  - The 0.80 confidence fallback.
  - `improved` only if the new route is strictly better than the strongest baseline (rule, softmax and
    the previous candidate), with no class regressing, no missed stop, and no old-route scene regressing.
  - `tie_only` keeps the previous candidate.
  - The `donkey_replay.verdict` logic is reused. We never fork it.
- **compare-paired** (new, patch P2):
  - Command: `donkey_replay.py compare-paired --data CAPTURES --routes ROUTES --out OUT`.
  - Pairing: by `episode + seq + capture_us`, and both file hashes (`color-samples.jsonl`
    `sha256`/`preview_sha256` against `events.jsonl`).
  - The gray input is **derived from the same RGB source** (ITU-R 601 luma, copied to 3 channels, the
    same 160×120 resize as `preprocess`; `preprocess` does no rotation).
  - Both modes share the same labels, split, architecture, seed and recipe.
  - A sample missing in either mode is excluded from both, and counted.
  - Output: `comparison.json` (per mode × route × action: samples and correct; missed stops,
    fallbacks, sensor vetoes, latency p50/p95, `source: synthetic|real`, and exclusions) and
    `predictions.jsonl` (`episode, seq, mode, label, p[9], raw_action, final_action`).
  - Accuracy is filled only where independent human eval labels exist.
- **Export:** `donkey_queue.py export JOB --out DIR` gives `donkey.keras`, `manifest.json`,
  `report.json` and `receipt.json` (`published=false`).
- **Network isolation:** watcher, compare-paired and acceptance units get `-p PrivateNetwork=yes`
  (only `lo`; the acceptance's loopback camera still works).
  - If the probe shows `userns=0` (user units cannot get a network namespace), the fallback is
    `unshare -rn` (also needs userns).
  - Otherwise isolation needs a root-side template unit (section 10, R3). The run reports
    `isolation=none` honestly and does not pretend otherwise.
- **Gates before any training CPU** (reused, never relaxed):
  - External power (`model_fetch.external_power`).
  - Talk idle (`lan_api.talk_active`, the same unit prefixes).
  - The real-temperature hard limit of 95 °C with an 85 °C resume and the shared hold file
    (`lan_api.Thermal`, the same as `physical_voice.hot_state`). No predictive refusal.
  - Valve's `jupiter-fan-control` keeps the fan (owner ruling 2026-12-19). Nothing changes fan control.
- **Pausable training** (v2 section 1):
  - The watcher unit runs `Nice=19`, `IOSchedulingClass=idle`, `CPUQuota=200%` and `MemoryMax=3G`,
    with `TF_NUM_INTRAOP_THREADS=2 TF_NUM_INTEROP_THREADS=2 OMP_NUM_THREADS=2`, as in the Dockerfile.
  - **Short pauses = cgroup freeze** (`systemctl --user freeze deckai-tinyrover-watch.service`, then
    `thaw`). The service does this when Talk starts, the 95 °C hold is set, external power is lost,
    or the owner taps Pause. It thaws when all of these clear.
  - Caveat: `trainer_lifecycle.run_trainer` measures its per-attempt deadline with `time.monotonic`,
    which keeps running while frozen. A long freeze can end the attempt with `TrainerDeadline`. The
    job then stays pending and reruns: existing, documented queue behaviour, and no data is lost.
  - **Long pauses (> 10 min frozen) = graceful stop** (SIGTERM, the queue's `StopRequested` path),
    restarted when the gates clear.
  - Capture (station) and shadow are never frozen. The probe's `freeze=` confirms the cgroup file.

## 8. Shadow (read-only)

- `donkey_shadow.py <candidate> --seconds N --console http://127.0.0.1:8787 > <root>/logs/shadow-<job>-<n>.jsonl`.
  It reads the Deck's own station over loopback (GET `/`, `/state`, `/image`), with no proxy.
  - It drops stale, corrupt or session-mismatched frames, using the station's `fresh` flag and the
    280 ms age bound.
  - It logs the candidate version, seq, action, confidence and inference latency, plus
    `stream_stalled`/recovery and a `summary`: p95 inference, p95 frame age, stalls and recoveries,
    and whether it ended stalled.
- **Shadow never drives:**
  - It has no POST code (existing).
  - The station runs with P1's `--no-remote-drive`: `/input` accepts only STOP, FINISH, LABEL and
    KEEP, and refuses MOVE, AUTO and bench HOLD. Without P1, any local process holding the
    `X-Station` token could send MOVE.
  - No relays, no firmware flashing from the Deck.
- Not network-isolated: it needs host loopback. Isolation would give it its own `lo`, and it would
  not reach the station.
- Acceptance check (v2 section 4): run shadow while the watcher is frozen and while it trains. Report
  both p95 values and whether the 280 ms gate still holds.
- Review: `donkey_queue.py approve-shadow <bundle> --log <shadow.jsonl>`, `shadow-review-status`,
  `rollback-shadow` (existing). These are software reviews only; they do not authorize driving.

## 9. Approval, rollback, and the Stage D gate (spec only)

- **Candidate view:** the Home page lists `shadow-ready/<job>` with `report.json`: per route and
  action, missed stops, decision and latency.
- **Approve for driving:**
  - Two taps from the built-in controller or touch, on the Deck itself (never remote).
  - Allowed only when the job's verdict is `improved`, a shadow review exists for the same model
    sha256, and its last shadow summary did not end stalled.
  - It writes `~/.config/deckai/tinyrover/drive-approval.json` (0600, SD):
    `{schema, job, model_sha256, approved_at, by:"deck-local"}`.
- **Rollback:** two taps remove or replace the approval with the previous one. The queue's
  `rollback-shadow` is called too.
- **Gate:**
  - The station gets `--allow-drive --models <dir with the approved model>` only if a valid approval
    matches the model file's sha256 at unit start. Otherwise it gets `--no-remote-drive`.
  - Eval rounds never run with `--allow-drive` (the station already enforces this).
  - The firmware keeps its own ARM, 280 ms frame age, heartbeat and range checks.
- **First drive-path test:** with motor output physically isolated (owner).
- Stage D is **not implemented** in this phase.

## 10. Environment

**Data root.** SSD folder `@home/deck/DeckAI/tinyrover` (beside `models`), bound at
`/var/lib/deckai/tinyrover`:

```
/var/lib/deckai/tinyrover/
  captures/   state/{routes.json,training.sqlite,shadow-ready/,ui-token}   models/   logs/
  env/<env-id>/      (venv)        wheels/      (verified wheel cache, deletable)
  src/<commit>-<patchset>/         (read-only snapshot)         tmp/         (TMPDIR for all units)
  outbox/tinyrover-deck-delivery.tar.gz (+ .sha256)
```

The pairing key is `state/keys/rover-key` in the store (dir 0700, file 0600; section 18). `drive-approval.json`
(Stage D, not built) is still to be placed. No Wi-Fi password is stored (owner decision 5).

**Python: system `/usr/bin/python3` 3.13.5** (choice and justification).
- All six pins have cp313 manylinux x86_64 wheels on PyPI (checked 2026-12-20):
  - tensorflow-2.20.0-cp313 manylinux2014: 620,815,537 B
  - numpy-2.2.6-cp313: 16,526,072 B
  - pillow-11.3.0-cp313 manylinux2014: 7,639,094 B
  - aiohttp-3.14.5-cp313: 1,911,038 B
  - opencv-python-headless-4.12.0.88 cp37-abi3: 54,023,419 B
  - keras-3.16.0 py3-none-any: 1,730,660 B
- glibc 2.41 satisfies manylinux2014.
- No second interpreter to download, verify and patch.
- Divergence from the Docker run (`python:3.12-slim`): same library versions, a different CPython
  minor and ABI build of TF. The tests' assertions are behavioural, not bit-exact. The x86-64 vs ARM64
  cross-check in `Donkey-Replay.md` already shows max |Δp| = 7.45e-9 between builds.
- Fallback if acceptance differs only on 3.13: a pinned python-build-standalone 3.12 (sha256 in the lock).

**Lock and install.**
- `deckai-linux/tinyrover/lock.json` (built, shipped in Home): **47 wheels**, the six pins plus the
  resolved closure of TF 2.20.0 (absl-py, astunparse, flatbuffers, gast, google_pasta, libclang,
  opt_einsum, packaging, protobuf 7.37.1, requests + deps, setuptools, six, termcolor,
  typing_extensions, wrapt, grpcio 1.86.1, tensorboard 2.20.0 + deps, h5py 3.16.0, ml_dtypes 0.7.0,
  and aiohttp's deps). For each: URL on `files.pythonhosted.org`, size (PyPI JSON), sha256.
- Generated off-Deck by `deckai-linux/tinyrover_pin_tool.py lock` from a resolve-only `pip install
  --dry-run --report` for cp313 manylinux x86_64 (no wheel downloaded).
- The Deck downloads with model_fetch's guards: external power, idle, space plus the reserve,
  HTTPS host allowlist, size cap while streaming, and sha256 before use.
- Install: `python3 -m venv env/<id>`, then `env/<id>/bin/pip install --no-index --find-links
  wheels/ --require-hashes --no-deps --only-binary=:all: -r <generated requirements with
  hashes>`. pip comes from the venv's bundled ensurepip and never uses the network.
- **Measured from the lock:** download **752,427,066 B** (0.75 GB); installed **2,200,345,651 B**
  (2.2 GB, the sum of the wheels' uncompressed members, read from each wheel's zip directory on PyPI;
  tensorflow alone 1.82 GB). The venv is built `--no-compile`, so no `.pyc` is added. Provisioning
  budgets 3 GiB for the venv plus the missing wheels plus 16 MiB for the source, above the 10 GiB
  SteamOS reserve.
- **Env ID** = sha256 over the canonical lock JSON + the interpreter version + the sha256 of the
  resolved interpreter binary (`tinyrover_service.env_id`).

**TinyRover source.**
- Fetched as `https://codeload.github.com/chanaliuxing/TinyRover-Learn/tar.gz/<commit>` (public).
  The tarball bytes are not guaranteed stable, so the pin is a committed **per-file manifest**
  (`deckai-linux/tinyrover/source.json`: path, size, sha256 of every file `git archive` gives for
  fec654b: **143 files, 9,200,084 B**), plus the pax `comment` header = the commit id.
- The snapshot is extracted only from manifest-matching members. The patch series
  (`deckai-linux/tinyrover/deck-native.patch`) is applied by a strict applier (exact context, no
  fuzz), and the result is made read-only. Checked end to end against the real codeload tarball of
  a0cf130 (5,385,488 B): every patched file equals the fork branch byte for byte. At fec654b the strict
  applier's output on the `git archive` files equals `git apply --3way` of the same patch byte for byte.
- The snapshot ID records `commit + sha256(patch series)`.

**Root changes** (each to be reviewed by the lead; R1 is built, R2/R3 are not):

| # | Change | Why | Bundle |
|---|---|---|---|
| R1 | `model_storage.py`: also bind `X/deck/DeckAI/tinyrover` → `/var/lib/deckai/tinyrover` with `nodev,nosuid,exec` (an explicit `exec`, since util-linux 2.41 bind remounts may otherwise inherit `noexec` from the staging mount). | TF/NumPy `.so` files need exec. Models stay `noexec`. | `model-ssd.json`, a new version, same files |
| R1 detail | Reuses discover, the superblock checks, `btrfs_deck_prefix` and O_NOFOLLOW `open_folder` (generalised to a folder name). Creates only the missing leaf, owned by `deck`. Creates the root-owned 0755 mount point if missing. A tinyrover failure never blocks the models bind (separate try, its own status field). When models are already bound, a re-run stages again only if the existing rows on that device are DeckAI's own binds. | | |
| R1 unprivileged side | `ssd_store`'s mountinfo check is parameterised by mount point and required options (`nodev,nosuid`, not `noexec`, for tinyrover). | Home must refuse an unsafe bind. | Home |
| R2 | None for networking with the same-LAN design. **Optional, not built:** an iptables rule allowing tcp/8765 only from the CoreS3's address. | Defence in depth; HMAC already authenticates. | owner decision |
| R3 | Only if the probe shows no user namespaces: a root template unit `deckai-tinyrover-isolated@.service` (`User=deckai`, `PrivateNetwork=yes`) for the watcher and acceptance. | Network isolation without userns | conditional |
| — | No sshd or SFTP change (the Mac path is dropped). No firewall daemon, partition, fsck or format. No SteamOS file outside `deck/DeckAI/tinyrover`. | | |

## 11. Interfaces

One DeckAI entry point, `tinyrover_service.py` (Home-shipped, signed). It runs as `app.pyz
--tinyrover <op> [args]` in a transient user unit, the same pattern as `--model-fetch` and `--lan-api`.
Verbs mirror `vision_service.py`'s CLI shape. We use a thin DeckAI wrapper, not a modified
`vision_service.py`, because unit management, signing and gates live on the DeckAI side.

| Op | Input | Output / effect | Unit, isolation |
|---|---|---|---|
| `provision` | lock, manifest | wheels, venv, source snapshot. `state/env.json` `{env_id, python, commit, patchset}` | `deckai-tinyrover-task-<nonce>`, network (downloads), gates: power + idle + space |
| `acceptance` | snapshot, env | runs `tests/{test_capture,bench,test_donkey_replay,test_donkey_shadow,donkey_queue,donkey_software_loop}.py` in order, as `python "$tests/$test"` (no `-I`: the scripts import their siblings). `$HOME/tinyrover-deck-evidence/acceptance.log`, `acceptance.json` | task unit, PrivateNetwork, gates: power, Talk-idle, thermal |
| `start` | key, data root | station + watcher | station: network, never frozen. Watcher: PrivateNetwork, freezable |
| `status` | — | `state/service.json` + one `DECKAI_TINYROVER` line | inline |
| `logs` | unit | last 60 journal lines, to the Home page only | inline |
| `stop` / `restart` | unit | `systemctl --user stop|restart` | inline |
| `pause` / `resume` | — | freeze or thaw the watcher (section 7) | inline |
| `export` | JOB, out | `donkey_queue.py export` into `outbox/candidate/<job>/` | task, PrivateNetwork |
| `label` | episode, `{seq: action}` | POST through the station's review endpoint, which writes `labels.json` | Home → loopback |
| `compare-paired` | captures, routes | `outbox/compare/<id>/{comparison.json,predictions.jsonl}` | task, PrivateNetwork, gates |
| `shadow` | JOB, seconds | `logs/shadow-<job>-<n>.jsonl` | task, loopback (not isolated), not frozen |
| `approve` / `rollback` | JOB | section 9 (Stage D gate, later) | Home only |
| `delivery` | — | `outbox/tinyrover-deck-delivery.tar.gz` + `.sha256` | task, PrivateNetwork |

**Trigger** (built). Home's start runs `home_standby.tinyrover_loop` in a daemon thread: the probe
line, the probe line again after 60 s, then `tinyrover_service.sync()` every 5 minutes until it
returns `done`. Once per (env ID, commit + patch sha256), `sync` starts `provision`, then
`acceptance`, each only when its gates pass; the same step is not restarted within 30 min. The
done-marker is `state/acceptance-<key>.json` (key = sha256 of env ID and snapshot ID, 24 hex). A
gate-aborted acceptance writes no marker and is retried. `delivery` is not built yet. The station and watcher (Stage B, section 18) start from Home's sync once the acceptance gate holds, with no tap; the earlier plan had them start only after the owner
enables TinyRover on the Home page (default off; with LAN API off).

**Log lines** (each < 512 bytes, no path, IP, SSID or key):
- `DECKAI_TINYROVER_PROBE ...` (now; section 1).
- `DECKAI_TINYROVER op=acceptance commit=fec654b0c8af env=<12 hex> py=3.13.5 elapsed_s=<n>
  result=PASS|FAIL|ABORTED infer9=PASS two_rounds=PASS restart_reuse=PASS stall_recovery=PASS
  isolation=netns reason=none first_error="<exception line of the first failing script, paths reduced
  to their last part>"` (`tinyrover_service.result_line`, cut to 511 bytes).
- `DECKAI_TINYROVER op=provision state=RUNNING|OK|BLOCKED|FAILED reason=<category> env=<12 hex>
  download_bytes=<n> downloaded_now=<n> installed_bytes=<n>`.
- `DECKAI_TINYROVER_SYNC done|running|retry_later|started:<op>|waiting:<gate>|blocked:<reason>`
  (Home, printed when it changes).
- `DECKAI_TINYROVER op=status station=up|down car=connected|waiting|stalled watcher=running|frozen|stopped
  jobs=<pending>/<finished> last=<decision> reason=<category>`.
- The pre-run environment line: `DECKAI_TINYROVER op=env arch= py= docker=0 podman=0 sd_free_gib=
  tr_free_gib=`.

**Mapping the four acceptance checks** to the scripts:
- nine-action inference: `test_donkey_replay.py` + `test_donkey_shadow.py`.
- two training rounds from synthetic recordings: `donkey_software_loop.py` (first + LoRA second
  generation) + `donkey_queue.py`.
- the candidate reused after restart: `donkey_software_loop.py`, `watcher_restart_reused_candidate`.
- recovery after a camera stall: `donkey_software_loop.py` `shadow_recoveries`, and `test_donkey_shadow.py`.

A check is PASS only if its scripts exit 0; `restart_reuse`, `stall_recovery` and `two_rounds` also
need the software loop's JSON summary (`watcher_restart_reused_candidate: true`, `shadow_recoveries`
> 0, an `incremental_result`). The acceptance unit refuses to run without network isolation
(`socket.if_nameindex()` must be only `lo`): reason `network_isolation_unavailable`, no fake PASS.

## 12. TinyRover patch series (fork; never pushed upstream)

Kept in this repo as one `git diff --full-index` file (the a0cf130 series rebased onto fec654b with
`git apply --3way`, then `git diff --cached --binary --full-index`),
`deckai-linux/tinyrover/deck-native.patch` (33,946 B, sha256 `7da315fe…3182a1`), shipped in Home and
applied to the fec654b snapshot. The snapshot ID is `<commit 12>-<patch sha256 12>`. The fork branch
`deck-native` lives only in the local checkout; nothing is pushed to the TinyRover repo.
- **P1 station:**
  - `--no-remote-drive` (refuse MOVE/AUTO/HOLD/REL).
  - Write the `X-Station` token to `--ui-token-file` (0600).
  - No default `.rover-key` creation in the CWD when `--pair-key` is given (already true).
- **P2 donkey_replay:** `compare-paired` (section 7). It reuses `dataset`, `preprocess`, `build_model`,
  `verdict` and `CONFIDENCE`.
- **P3 vision_service `--backend native`:** `acceptance` runs the six scripts with the venv Python,
  each in a fresh temporary cwd, printing `TINYROVER_TEST name= rc= elapsed_s=` after each; `start`
  runs the watcher as an isolated low-priority user unit; `pause`/`resume` freeze and thaw it.
  The queue and watcher code are unchanged.
- **Tests** in the patch: `tests/deck_host.py`, `tests/compare_paired.py`, `tests/vision_native.py`.
- **Color capture host side:** depends on open question 1 (an upstream commit may already have it).

## 13. Delivery tarball

`outbox/tinyrover-deck-delivery.tar.gz` + `.sha256`, built automatically after acceptance. It contains:
- `README.md`: the real Deck commands (section 11 ops and Home taps), directories, and how to roll back.
- `data-contract.md`: sections 5–8 as implemented.
- `acceptance.json`: arch, kernel, Python, env ID, commit + patchset, elapsed time, the per-check
  table, isolation, the rejection paths exercised, and the first error.
- The raw logs.
- `comparison.json` / `predictions.jsonl` from synthetic pairs, with `source: "synthetic"` at the top
  of each file.
- No key, no Wi-Fi data, no captures.

Getting it off the Deck (owner decision 4): one read-only op on the existing signed release endpoint
that streams only this file, capped at 64 MiB. Not built in Stage A.

## 14. Tests, and what a real end-to-end check needs

Targeted tests:
- R1 bind (model_storage test style, fake mountinfo and run).
- Lock hash enforcement and the gates.
- The once-only trigger.
- Log line format and size.
- compare-paired pairing and exclusion counts.
- `--no-remote-drive` refusing MOVE.

Real end-to-end (TF installed, six scripts) disk needs:
- About 0.8 GB of wheels + about 2.5 GB venv + under 0.5 GB of scratch, so **6 GB free** with margin.
- The builder VM has about 1.6 GB free, so it cannot hold it. The E2E runs on the Deck's SSD folder,
  or on a VM with at least 6 GB free.
- RAM: TF training of the 160×120 CNN fits in the 3 GiB `MemoryMax` (to measure).

## 15. Open questions (owner or hardware only)

Resolved by the owner decisions (top of this document): the link (DHCP reservation), port 8765 (the
LAN API moved to 8766), delivery retrieval, CoreS3 provisioning, and WebSocket drops (disconnected
episodes are excluded). The body-model commit is no longer open: a0cf130 has `BodyModel.h`.

1. **Colour capture:** which commit has the RGB pairing (`color-samples.jsonl`, `color-<seq>.jpg`)?
   a0cf130 sends grayscale only (section 5). Until then: synthetic only.
2. **Relabeling routes:** may an episode's split or group be corrected after sealing? Today `run.json`
   is final.
3. **Measurements only the Deck gives:** the probe line (venv/ensurepip, userns/PrivateNetwork,
   freeze, AP capability, free space, RAM). Then Stage A timing, and shadow p95 latency on real frames.
4. **Body-model signs:** which sign the CoreS3 reports for back (mm) and for L/R yaw (deg). The Deck
   uses back = -200 mm, L = +45°, R = -45° (section 17) until a bench run confirms them.
5. **Candidate models:** the queue keeps every candidate in its database and re-stages every `improved` one. Is a small
   queue change wanted to hold the owner's 1 GB, or is the use shown on the page enough (about 7 MB a job)?

## 16. Stage A as built

| Piece | Where |
|---|---|
| Pins | `deckai-linux/tinyrover/{lock.json,source.json,deck-native.patch}`, regenerated by `deckai-linux/tinyrover_pin_tool.py` (developer tool, not shipped) |
| Entry point | `deckai-linux/tinyrover_service.py`: `sync` (Home side), `run_op` for `app.pyz --tinyrover provision|acceptance <release> <store>` (verified with `app_release.verified_launcher`; `<store>` is the folder Home validated, re-checked in the unit by `unit_store`) |
| Gates | `gate_reason`: not safe mode, external power, Talk idle, `lan_api.Thermal` (95 °C / 85 °C hold), space above `model_storage.reserve("ssd")`. Rechecked between download chunks and every 2 s during acceptance; a failing gate stops the process group |
| provision unit | `deckai-tinyrover-provision-<nonce>`: Nice 10, idle IO, CPUQuota 200%, MemoryMax 2G, 2 h. Wheels: host allowlist, no redirects, exact size cap, sha256. venv: `python3 -I -m venv`, pip `--no-index --find-links --require-hashes --no-deps --only-binary=:all: --no-compile`, versions and imports checked. Source: codeload tarball, pax comment, manifest, strict patch, read-only |
| acceptance unit | `deckai-tinyrover-acceptance-<nonce>`: `PrivateNetwork=yes`, CPUQuota 300%, MemoryMax 4G. Clean environment (HOME, PATH, LANG, TF thread variables, TMPDIR in the data root). Full log `$HOME/tinyrover-deck-evidence/acceptance.log`, `acceptance.json` beside it |
| R1 | `model_storage.py`: `tinyrover_store`, `tinyrover_step`, `staged`, `check_mount_points`; status field `tinyrover`; `DECKAI_MODEL_SSD_MOUNT tinyrover=<reason>` on refusal. Ships as the next `model-ssd` system bundle version (same definition, new `model_storage.py` bytes) |
| Home | `home_standby.tinyrover_loop`, `--tinyrover` dispatch, members in `MODEL_FETCH_MEMBERS` |
| Body records | `deckai-linux/tinyrover_body.py` (section 17) |

## 17. Body model (身体模型附加任务)

Field contract: `pkg/docs/Body-Model.md` at a0cf130 (the record table), with `BodyModel.h`'s
`Sample { Rejected, NoStart, Moved }` and pulse buckets 50/75/100/125/150/180 ms. The CoreS3 does not
publish these events yet and has no remote calibration command, so Stage A is a **synthetic,
read-only consumer**: `deckai-linux/tinyrover_body.py`.

- **Records** (JSONL, one object per line, every one with `source: synthetic|real`):
  - `body_trial`: `calibration_id, session, trial, action, unit (mm|deg), pulse_ms, settle_ms,
    measured (signed; null unless moved), result moved|no_start|rejected, reject_reason`.
  - `body_model`: `calibration_id, vehicle_id, mount_id, rows[{action, bucket_ms, attempts, successes,
    estimate, stddev}]`. A bucket is trusted with ≥ 5 attempts and ≥ 80 % starts (Body-Model.md).
  - `body_validation`: `calibration_id` (the calibration version), `session, trial, action, unit,
    target, measured` (independent tape or angle mark), `error = measured − target`, `pass`,
    `measured_by tape|angle_mark|synthetic`.
- **Joins** by `(source, calibration_id)` and `(session, trial)`. Reported problems: a validation
  that reuses a calibration trial (acceptance must use other trials), duplicate trials, several
  models, and model counts that differ from the trials (rejected trials are not attempts).
- **Acceptance** (owner's initial targets): F +300 ± 40 mm, B −200 ± 40 mm, and when steerable
  L +45 ± 8°, R −45 ± 8°. Each passes with ≥ 8 of its last 10 validations within tolerance; fewer
  than 10 is `pending`; a wrong direction never passes. Not steerable: L/R are `not_steerable`.
  **Synthetic and real are reported separately** and never mixed.
- **Owner measurements:** `record_measurement(...)` appends one real `body_validation` (0600).
- **Export:** `export(records, out)` writes `body_trial.csv`, `body_model.csv`,
  `body_validation.csv`, `body_records.jsonl` and `acceptance.json`. `display(records)` gives the
  read-only rows for a later Home page.
- **No control interface:** the module has no network, subprocess, drive or calibration command
  (checked by `test_tinyrover_body.py`). The relays stay under the CoreS3's own `Gate`.

## 18. Stage B as built (static bench)

Owner setup: the car's motor power and remote output are physically disconnected; the CoreS3 stays powered.
Module: `deckai-linux/tinyrover_station.py` (Home member), driven by `home_standby.tinyrover_loop`, which now
runs `tinyrover_station.sync` every round (every 30 s once Stage A is done) and no longer exits at `done`.

| Piece | Behaviour |
|---|---|
| Hard gate | `station_gate`: `state/acceptance-<key>.json` for the current key with `result=PASS`, matching `key`, and all four checks PASS. Anything else (missing, FAIL/ABORTED, partial, other key) stops both units and starts nothing (`gate=acceptance_*`) |
| Runtime gates | station: safe mode, Talk idle, thermal hard limit, space reserve (`gate_reason(power=False)`: capture is not training). Watcher: the same plus external power. `yield_to_talk` stops both (they match `deckai-tinyrover-*`); nothing is frozen |
| Station unit | `deckai-tinyrover-station.service`: `env/<env>/bin/python -B -s -E src/<snapshot>/.../host/station.py --data captures --models models --pair-key state/keys/rover-key --rover-bind <Wi-Fi IPv4> --no-remote-drive --ui-token-file state/ui-token --split bench --group bench`, plus `--capture-context state/capture-context.json` only when that file already exists (never created by DeckAI; only the path is in argv, so its content is loaded at next station start); cwd `state/`, `HOME`/`TMPDIR` = `tmp/` (keras writes nothing to the SD home). The bind is a literal unicast IPv4 from `lan_api.wifi_address`, never 0.0.0.0. The full command is kept in `state/station.json`; a different command (new address, new snapshot) restarts the unit. A listener already on 8765 (`/proc/net/tcp{,6}`) refuses the start: `port_8765_busy`. An ended station is restarted after 60 s |
| Pairing key | made once by `station.pair()` run from the snapshot with the venv Python (stdout/stderr discarded), checked as a 0600 regular 32-hex file; only its path appears in argv |
| Watcher unit | `deckai-tinyrover-watch.service`: `app.pyz --tinyrover watch <release> <store>`, `PrivateNetwork=yes`, `Nice=19`, `IOSchedulingClass=idle`, `CPUQuota=200%`, `MemoryMax=3G`; started only while the station is up. In the unit: `unit_store` (path, owner, mode), the release signature, the gate again (key from `env.json`), isolation (`lo` only), then `execve` of `donkey_queue.py --db state/training.sqlite watch ...` with the TF thread variables; `routes.json` is seeded as `vision_service` does |
| Pairing screen | Settings -> Models, in the LAN API strip: a "Rover pairing" button only while Stage A is a full PASS and the key file exists (`tinyrover_station.pairing_ready`, set by the sync). Two local taps (screen or built-in controller; remote input never acts) re-check the gate (`reveal`) and show the Deck's Wi-Fi IPv4 and the key for 60 s, held in memory only; one tap or leaving the screen hides it. The journal gets only `DECKAI_TINYROVER_PAIR_UI shown seconds=60` or `refused reason=<gate>`, never the key |
| Reboot | transient units vanish; Home's first sync after boot starts the station, then the watcher, with no tap |
| Restart op | optional signed-Home member `tinyrover.json` `{"restart_station": "<8-32 hex>"}` (`build_home_standby.py --tinyrover-restart-station <nonce>`). Applied once per nonce (remembered in `state/station-op.json`): stops only the station; the same sync starts a fresh one through the gate. Line `DECKAI_TINYROVER_OP restart_station=<nonce> result=stopped|already_applied|refused` |

Evidence lines in Home's journal (each <= 200 chars, printed when they change and again at every Home start):

```
DECKAI_TINYROVER_STATION boot=<12> unit=<ActiveState> pid=<n> started=<epoch> bind=<ip|none>:8765 remote_drive=off [gate=<reason>]
DECKAI_TINYROVER_WATCHER boot=<12> unit=<ActiveState> pid=<n> started=<epoch> net=private [gate=<reason>]
DECKAI_TINYROVER_LINK session=<n> epoch=<16 hex> peer=<CoreS3 IPv4> connected=<epoch>
DECKAI_TINYROVER_FRAME n=<1..3> seq=<X-Frame> sha256=<16 hex> bytes=<n> active=STOP match=ok [first_frame_ms=<ms since ExecMainStart>, n=1]
DECKAI_TINYROVER_REJECT pid=<n> counts=<reason>:<n>,...   (at most once a minute, and after the third frame)
```

A frame counts only when `frame_check` holds every binding; it mirrors the pinned read-only clients at fec654b
(`host/donkey_shadow.py:113-130` `observe`: type `frame`, key (epoch, session, seq), skip a seen key, `fresh ==
"fresh"` and `0 <= age_upper_ns < FRESH_NS` (:19), GET /image, a second /state read naming the same frame,
`digest(jpeg) == frame["sha256"]`; `host/station.py:375` the station's own sha256 of the received JPEG,
`:507-511` /state's frame with `fresh` expiry, `:531-537` /image and X-Frame, `:64-70` `validate_image`,
`:396` `active == "STOP"`). Stricter than `observe`: the after-read must agree on seq and sha256 too, and the car
must be at STOP. Reasons: `session_mismatch`, `stale`, `active_not_stop`, `seq_mismatch`, `state_changed`,
`sha_mismatch`, `image_invalid`, `seq_not_increasing` (and `no_frame` for a /state without a frame, counted, no
receipt). Every accepted frame and the first 50 rejections get a full receipt (full sha256, seq, session, epoch,
active, bytes, t_ms, image seq, both raw /state frames; no image data, no key or token) in
`<store>/state/stage-b/receipts-<boot>-<pid>.json`.

LINK and FRAME come from a Home thread polling `GET /state` and `GET /image` on 127.0.0.1:8787 with the
`X-Station` token from `state/ui-token`; the peer is the established connection on `<bind>:8765` in
`/proc/net/tcp`, `connected` the time in the capture folder name the station made at hello. Up to three
LINK lines (the CoreS3 reconnects by itself) and three strictly increasing frames per station process; a new
CoreS3 session before the third frame starts the frame count again. Only hash prefixes are logged. They are
kept in `state/station-evidence.json` (per boot and PID) for the re-print. No line carries the key or Wi-Fi data.

Not built: preview and review screens, export, any drive path. Recording, training status and approval: section 19.

## 19. Teach the rover: record, train, result (as built)

One page: Settings -> Models -> "Teach rover" (shown once pairing is possible). `learn_panel.py` draws and takes
taps, `tinyrover_learn.py` does the work in one thread. No TinyRover source change.

**Taps.** Four places, each 1 tap to start and 9 directions = 40; then "Try it" 1 and "Approve" 2: **43**. Opening
the page: Settings, About, Models, Teach rover. Rolling back is 2 taps, another pass (two new training places) 21.

| View | What the owner sees |
|---|---|
| Record | what to do at this place, "Start this place"; then nine large buttons, the countdown (2 s ready, 3 s push), "saved" or "repeat: reason", Undo |
| Train | one line: can still be undone, plug in power, waiting for the talk to end, training, or not accepted |
| Result | better / as good / not better, right answers on the old and new place against the best before, missed stops; Try it, Approve, Roll back, Record 2 more places |

**A clip** is one sealed round. The thread stops a running watcher, asks `FINISH` into the route, waits until 2 s
after the tap, notes the seq, waits 3 s, asks `FINISH` back to bench. FINISH itself records 1.1 s more, which gives
the last label its 800 ms. `/state.capture`, epoch and session are checked before the push and every 0.1 s in it. The
round must then have DONE, `capture_end`, the asked split and group, the same epoch and session in every frame, and the
expected `context.json`. Only then is it judged from `events.jsonl` with `tinyrover_ready.judge` (never from /state,
which lets a frame age), one label at most every 0.3 s, at least 3, and posted to the station's own
`/review/<round>/labels`. A direction that the distance blocks is refused before the push, with what to do;
`silent` (sensor) and `no_echo` (nothing there) read differently.

**Routes** are fixed: `train-a`, `train-b`, `heldout-old`, `heldout-new` (the seeded plan), later passes
`train-<n>a/b`. The station still starts as bench/bench, so a reconnect always falls back to untrained data.

**State** `state/record.json`: `pass`, `open` route, `clips` [{episode, pass, slot, action, n, sha, state
saving|saved|undoing|undone}], `extra` (rounds of failed clips, and shadow rounds with their job), `trying`, `device`,
`finished`, `jobs_before`. It is written before and after each label change; after a stop in between, the labels on disk
decide. An unreadable file stops recording and training instead of starting over.

**Watcher.** `tinyrover_station.sync` asks `tinyrover_learn.hold`: it waits while a pass is incomplete and for 30 s after
its last clip (time to undo). Without a record nothing changes.

**Capture context.** The first Start writes `state/capture-context.json` once
(`{"profile":"rover01_mount01","task":"indoor_short_step","purpose":"demo"}`); an existing file is used as it is. The
next sync sees a new command line and restarts the station, which reads the file at that start. **So the first "Start this place" tap restarts the station
once. That is normal:** the page shows "Getting ready, about 1 minute, only this once" in its ordinary colour, not as
an error, and records nothing until the car is back. Every clip checks that its round carries exactly this context.

**Shadow** = `app.pyz --tinyrover shadow <release> <store>`, unit `deckai-tinyrover-shadow.service`:
`PrivateNetwork=yes`, `CPUQuota=200%`, `MemoryMax=3G`, `RuntimeMaxSec=300`. The pinned `donkey_shadow.py` needs a
loopback console, which such a unit does not have. So the unit forwards its own 127.0.0.1 to
`state/shadow.sock`, where Home answers GET `/`, `/state` and `/image` only, with a token that opens nothing. The test's
round is bench/`shadow`. Approve and roll back run the pinned `approve-shadow` and `rollback-shadow`; approving needs a clean
run of the same job. **Neither enables driving:** the station keeps `--no-remote-drive`, no file it drives from is
written, and it cannot load a Donkey model.

**Never from remote input:** recording, undo, test, approve and roll back act only on the Deck's screen or built-in
controller.

Log: `DECKAI_TINYROVER_LEARN op=<name> action=<a> ok=<0|1> said=<word>`.

## 20. How long recordings stay (owner policy, 2026-12-21; `tinyrover_keep.py`)

| Class | Told by | Stays | Cap |
|---|---|---|---|
| idle | its run.json: bench/bench | newest | 500 MB (trimmed to 400 MB when over) |
| repeat, undone | run.json train/eval route **and** `record.json` | 7 days | 500 MB |
| shadow test | its run.json: bench/`shadow` | 30 days; the newest test's and approved versions' stay | 1 GB |
| accepted, evaluation too | `record.json` | for ever, unless the owner deletes a place | page warns at 4 GB, refuses clips at 5 GB |
| models | queue database, `state/shadow-ready`, `models/` | measured only, see below | 1 GB |

**Never deleted:** anything unknown, unreadable, foreign or with labels; a folder whose name does not fit its run.json's
epoch, session and creation time; accepted clips; rounds in any job manifest; the round the station has open (its own
file descriptors say so, not a clock). An unreadable index or database, a failed store check, or a training job stops
all deletion. Ages count only after the wall clock has run evenly with the monotonic one for an hour.

**A delete** is one rename to `captures/.trash/` (outside `*/DONE`, so neither station nor watcher sees it), then the
files, `run.json` last. A crash leaves a part-empty folder that the next pass checks again and finishes. Directory
descriptors, no links, at most 20,000 files and 300 new rounds a pass, every 10 minutes (1 minute while work is left).
A pass that deletes stops an idle watcher first and `hold` keeps it stopped; the sync starts it again.

**The open idle round.** The station would write one bench round for as long as the car is connected. `rotate` seals it
every 10 minutes with the same FINISH: never while a page command runs (one lock), during a shadow test, before Stage B
has its three frames, or while the car is not at STOP. **It makes the station send one STOP and no other command** (`rotate_sends_one_stop` in the loop
tool counts what the car receives); the connection, the seq numbers and pairing go on. A route round that a Home restart left open is sealed at the next tick.

**Models are measured, not deleted (owner's lead, 2026-12-21).** Every staged candidate is `improved`, and the queue
writes each missing one again at its start (`donkey_queue.py:329-333`); the other copies are inside the training
database. Both are on the never-delete list. The page warns at 800 MB. Each job adds about 7 MB. Holding the 1 GB cap
needs a change in the queue: open question 5.

**The owner's own choice.** "Recordings" on the page lists the recorded places by date, with size and "used by the
current model" (the approved job's manifest, else the newest that passed). Two local taps delete one training place. The
clips are marked `discard` in `record.json` and the next pass removes them, also after a restart; until then the watcher
waits. Refused: evaluation places (there is only one set), a place of the pass being recorded, while a job waits or
trains, and when fewer than two training places would stay, because the queue could then never train again. The
watcher may train once more on what is left; the page then shows that result.

Line per pass: `DECKAI_TINYROVER_KEEP pass=ok|skipped:<why> bench=<n>/<MB>MB repeat= shadow= accepted= unknown= models=
deleted=<class>:<n> stuck=<n> left=<n>`; the page reads `state/keep.json`.

## 21. VM plan for sections 19, 20 and 22

Fixtures: the signed overlay on the installed-Home VM, the prepared environment, the fake CoreS3 of
`tools/tinyrover_record_loop.py` (hand-push style: WEB_BENCH, STOP output, front/rear readings) as the network peer.

1. `python3 -m unittest test_tinyrover_keep test_tinyrover_learn test_learn_panel test_tinyrover_overlay` on Linux: the real
   descriptor folders, links, and the overlay's op list.
2. `<venv>/bin/python tools/tinyrover_record_loop.py --work NEW --source <snapshot>`: all steps `ok=1`, `result=PASS`. The
   real queue lock and Unix socket. Covers context, blocked rear, link drop, stop in a push, undo, held watcher, agreement
   with `train.examples()`, two generations, shadow, approve, roll back, rotation, the caps and deleting a place.
3. In the installed Home, by touch: open the page, record one place, leave and come back, **reboot in the middle of a push
   and between places**, start Talk during a push. Expect the progress to be kept, the watcher `gate=recording`, and no
   labels on the interrupted rounds. After the reboot in a push: the page opens at the same place with the same
   directions done, the cut round is listed as `repeat` in `record.json`, and the same direction can be recorded again. The page must fit in all four languages, light and dark.
4. First Start: exactly one station restart; `run.json` of later rounds has the context; three new FRAME lines come.
5. Units: shadow in `systemd-run --user` with `PrivateNetwork=yes`: only `lo`, the socket works across the user
   namespace, 280 ms holds, it ends by itself, Talk stops it, no file with the console token is readable from its log.
6. A tie (feed the same place twice) keeps the old version and shows no Approve. Approve and roll back; then check that
   `station.json` still has `--no-remote-drive` and `models/` is unchanged.
7. Remote input (keyboard, another gamepad, the LAN API) on every button: nothing starts.
8. Deletion: 3 GB of old bench rounds, some unsealed; caps are met after the bounded passes, the open round stays.
   `kill -9` Home during a delete, and a reboot; the next pass finishes. A repeat 8 days old with the clock set
   forward and back. A link in place of a round, of `.trash` and of a picture. A full SSD folder. A damaged and a missing
   `record.json`. Hash all accepted clips before and after each case. Delete a place on the page and `kill -9` Home at once:
   exactly its clips go after the restart. Try an evaluation place, by touch and by gamepad: there is no button.
   For the `kill -9` cases: SHA-256 of every file of every accepted clip before the kill, after it and after the next
   pass; the three lists are equal, and a kill at the first, a middle and the last file of a round is covered.
9. Rotation for an hour while connected. The fake car counts what it receives: **exactly one STOP for each sealed idle
   round and no other command but HB**, so six in the hour, and the seq numbers and the session go on. Beside it: FRAME evidence, pairing by Bluetooth and one clip at the moment of a rotation.
10. Watcher and deletion together: 20 passes with the watcher running and one with a job training (`skipped:training`);
    the watcher must never end with an error.
11. **SD models (section 22)**, with files of the pinned sizes on two real disks: a package with the order deletes the four
    sets after the installer has kept it, prints five paced lines, and Talk answers with the ZipVoice voice before and
    after. A second start, a reboot and a rolled-back trial delete nothing. SSD unmounted; one byte of an SSD copy changed;
    a link in place of an SD file; Talk started during the hash; power off between two sets, then a new order. Talk or a
    download running from the start: it waits and does not spend the order. A new install begun between two files: stops. Restore one
    set and all four. The Models page with and without the SSD: no Download button for a set that is gone from the card.

12. **Upgrade from batch 1**, before all others on the installed Home: install batch 1 (d405dc3), pair, connect Muse, talk
    once; then install this package without `--restart-station`. The same pairing key, Muse link, voice worker and settings;
    STATION, WATCHER, LINK, FRAME, SESSION and MATCH lines and the talk notes as before; no `DECKAI_ROVER_RESTART` line and
    no station restart ordered (the installer's own Home restart aside). Then the same with a trial that fails its live
    check: batch 1 is back, no SD model and no recording is gone. Then back to batch 1 on purpose: its rover and Talk work
    with the new files in the store.

## 22. Superseded models on the microSD (owner, 2026-12-22; `sd_model_cleanup.py`)

Four sets that Talk does not use leave the card for good: `whisper-tiny`, `whisper-base`, `smolvlm2` (two files) and
`cosyvoice3`, 1,400,378,858 bytes in all. The signed voice profile of the live Home (435d0b6) names Qwen3 0.6B, SenseVoice,
Kokoro and ZipVoice only; the module reads the profile in use again and refuses if that ever changes. **The SD copies of
Talk's own models stay**: without the ZipVoice folder Talk falls back to Kokoro without a word.

`build_tinyrover_overlay.py --sd-models NONCE delete whisper-tiny whisper-base smolvlm2 cosyvoice3` packs the order
`sd-models.json`; a build without the option packs none. It runs at most once: the nonce is claimed on disk
(`~/.deckai-managed/sd-models-<nonce>.json`) before the first set, and a refusal, crash or power cut spends it too. It
waits up to half an hour until the installer has kept this Home, Talk is idle, no download runs and the store locks are
free; if it only stayed busy, nothing has started and the order is not spent (`result=not_started:<why>`, tried again at
the next Home start). Then, with both store locks held, Talk idle and no download running: the
SSD copies of a set are read from the disk and compared with their SHA-256, the SD files must be this user's plain files
with one link, the pinned size and another device, this Home must still be the kept one, and only then they go, each
followed by an fsync. The first doubt ends
the whole order. Folders are never removed.

`--sd-models NONCE restore SET...` copies sets back: hash checked while copying, 64 MiB kept free, renamed into place, an
existing file never replaced.

Lines, 12 s apart: `DECKAI_SD_MODELS set=<name> result=deleted|restored|already|refused:<why> bytes= free_before= free_after=`,
then `order=<8 hex> action= result=done|refused:<why> sets=<done>/<asked>`. Later starts print `result=already_claimed was=`.

The Models page shows these sets from the SSD as before. When the SSD is not in use it says "not installed, SSD not in use"
and offers no download, so they cannot come back to the card. Home's automatic fetch only copies from the card to the SSD.

## 23. The training pipeline on its own (task ②, 2026-12-24; `tinyrover_pipeline.py`)

Owner request (relayed by Codex 2026-12-24): the Deck finds new human-labelled data, trains old and new data mixed,
compares the candidate independently, runs it as a shadow, and a person approves or rolls back. Never an automatic
model replacement, no self-labelling, deduplicated data, resume after an interruption.

| Stage | Who does it | What is new |
|---|---|---|
| 1. Find new labelled data | `tinyrover_learn.hold` (asked by every station sync) → `tinyrover_pipeline.intake` | the watcher reads `state/intake/data`, not `captures/` |
| 2. Train old + new mixed | the pinned `donkey_queue.py watch` (unchanged): one job per data fingerprint, first from scratch, later LoRA on the previous passing candidate | nothing |
| 3a. New data against old routes | the queue's report: `by_route.old` per scene, `by_route.new` | read again by the Deck (below) |
| 3b. Candidate against the rules and the old model | the queue's `verdict` **and** `tinyrover_pipeline.verdict`, separate code | Try it / Approve need both |
| 4. Shadow | `tinyrover_pipeline.tick` (from the station sync) asks the Learner for its read-only shadow run | by itself; was a tap |
| 5. Approve / roll back | two local taps on the page (`do_approve`, `do_rollback`), the queue's `approve-shadow` / `rollback-shadow` | nothing |

**Intake rules.** A `train`/`eval` round enters the view only when `state/record.json` has it as a `saved` clip and its
`labels.json` is exactly that tap (same digest, count, every label the tapped direction), on that clip's route, from the
recorded car, with every labelled frame and picture present. Refusals in `state/intake/summary.json`:
`unlabelled` (no labels at all), `not_human` (labels.json, a station LABEL event or a human `cmd` that no tap gave: a
model or any other writer), `labels_changed`, `route_mismatch`, `other_car`, `frame_missing`, `unreadable`, `duplicate`.
The view's copy has the tap's labels only and no `label`/`cmd`/`ack` rows, so the pinned `train.examples()` cannot pick
up any other label. Bench and shadow rounds are never training data.

**Deduplication.** By the frame's JPEG sha256, across every round: evaluation rounds first, then training, each oldest
first. A training copy of an exam frame is dropped (the exam stays and the queue's holdout-overlap refusal cannot block
training); a copied round counts once (`duplicate`); the same picture twice in one round counts once.

**Resume.** Each round is built in `data/.build-<round>` (pictures hard-linked, so no extra space; copied when a link
fails), its `DONE` last, then renamed in; leftovers are removed and rebuilt at the next call. An unchanged round is not
rebuilt (its `.intake` marker names the labels and the source files' size and time). The queue resumes its own job after
a kill; the shadow and approve commands are repeated by the person or the next tick.

**The Deck's own check** (`verdict(root, job)`), on the finished job's report and manifest from the queue database:
the report's hash matches the receipt and the job; the baselines are exactly `apriltag_rule`, `softmax`, plus
`prior_donkey` when the job has a previous candidate; on the new routes the candidate has more right answers than each
baseline, no direction fewer than any, no missed stop; on every old route it is never below any baseline; no missed stop
overall; every manifest record `(episode, seq, label, sha256)` is a tap label in the current view. Line:
`DECKAI_TINYROVER_VERDICT job=<12> deck=pass|fail:<why>`.

**Automatic shadow.** Every 60 s: not while `hold` says wait or a page command runs; only for the newest job that the
queue staged and the Deck's check passed, and only when it has no shadow run yet; at most one attempt per job every
10 minutes (car not linked, Talk, gates: the Learner refuses as for a tap). It calls only the Learner's `shadow`. Line:
`DECKAI_TINYROVER_PIPELINE shadow=auto job=<12>`.

**Never automatic.** Nothing in this module approves, rolls back, writes `models/` or a drive approval, or changes the
station's `--no-remote-drive`. An approved candidate stays approved while a newer one waits for the person.

**Training CPU** is gated as before: `tinyrover_station.watch_gate` = external power, Talk idle (or parked), the
real-temperature hard limit with its resume, space reserve; the watcher unit runs `Nice=19`, `IOSchedulingClass=idle`,
`CPUQuota=200%`, `MemoryMax=3G`, and every sync stops it when a gate closes.

Tests: `deckai-linux/test_tinyrover_pipeline.py`; two real training rounds, kills at every stage and the worse
candidate: `tools/tinyrover_pipeline_vm.py`, receipt in [tinyrover-pipeline-receipt.md](tinyrover-pipeline-receipt.md).
`tools/tinyrover_datachain_vm.py` posts labels without a record, so its training steps now see an empty view: it is
superseded for training by `tinyrover_record_loop.py` and `tinyrover_pipeline_vm.py`.
