# TinyRover shadow diagnostic: isolated VM acceptance of the deploy procedure

Status: run once, in an isolated test VM, on 2026-12-22, with the TEST signing key only. No real Deck, no real key, no
production signing and no Deck install. This document checks section 7 ("the lead's offline steps") and the
acceptance checklist of section 8 of [tinyrover-deck-deploy.md](tinyrover-deck-deploy.md) against a simulated station
and rover.

Code under test: DeckAI `tinyrover/deck-side` at `c1251637e36905263000419c586d9710bd7d1d59` (the live head, checked
with `git ls-remote` before the run). The VM built the packages from a clean checkout of exactly that commit.

Redaction: no keys or tokens; host paths are written `<vm rig>` (the lead's VM rig folder); nonces are shortened to
their first 8 hex (the same 8 the journal shows); the VM's boot id appears only as its first 4 hex. The VM is not the
Deck, and no Deck boot id appears here.

## 1. Test set-up

| Piece | What was used |
|---|---|
| VM | A copy of the rig's powered-off evidence base (root disk and NVMe "SSD" store), copied read-only into new qcow2 files of its own, with a write overlay on top. It has its own name, MAC, SSH port, seed server port and disk paths. It does not touch the other rig clone, its base or its overlays. 2 vCPU, 3 GiB. |
| Installed release before the test | a stage-b overlay over the pinned Home `bcc95713a01d` (the 435d Home), `managed.json` settled |
| Station | the real pinned station (`fec654b`) from the SSD store, started by Home's own sync, argv with `--no-remote-drive` |
| Rover | the rig's fake CoreS3 (`tools/tinyrover_datachain_vm.py --car`, as `~/tk/car.py` in the VM), HMAC-signed synthetic frames at 10 fps over the station's WebSocket. For the STILL_BAD check, a copy with `rear=[800, ms]` changed to `rear=[-1, ms]`: an invalid range with a fresh device time, so the reading is `no_echo`. No code change in the repository. |
| Signing | `~/vt/t.key` in the VM (the rig's openssl TEST key) and its `~/tk/release.pub`. No production key was read or used. |
| Install path | the managed-release `deploy` op over the VM's own forced command (`ssh_release.py endpoint`, run as `deckai`), as the rig's `dep.py` does it |
| Meta | blocked in `/etc/hosts`, with the rig's `muse_fake.py` token refresh, before any Home start |
| Console capture | `tcpdump -i lo tcp dst port 8787` from before the first install to the end: every request to the station console, from any process |

## 2. Procedure (reproducible)

All commands run on the host; `vm` means ssh into the test VM as `builder`.

1. Copy the disks (read-only from the evidence base) and boot your own VM:

       qemu-img convert -U -c -l snapshot.name=evidbase -O qcow2 -B <builder overlay> -F qcow2 <rig clone root> <own root>
       qemu-img convert -U -c -l snapshot.name=evidbase -O qcow2 <rig clone nvme> <own nvme>
       qemu-img create -f qcow2 -b <own root> -F qcow2 <own root overlay>
       # qemu: own -name, -nic user,mac=<own MAC>,hostfwd=tcp:127.0.0.1:<own ssh port>-:22,
       #       -smbios type=1,serial=ds=nocloud;s=http://10.0.2.2:<own seed port>/  (its own http.server on the seed folder)

   Never use the other clone's ports or disk paths. The rig's helper scripts must stop only their own QEMU, never all
   of them.
2. Block Meta (`<vm rig>/voice-batch/muse-safe.sh`, with the ssh target changed to the own VM).
3. Bring in the commit: `git bundle create u.bundle 435d0b6..<commit>` on the host; in the VM `git fetch` into `~/m`,
   then `git worktree add --detach ~/u <commit>` and check that `git status --porcelain` is empty.
4. Start the fake rover with the rear reading cut (the doc's car.sh copies and runs `/opt/car/car.py`; change both
   names):

       vm 'sed "s/rear=\[800, ms\]/rear=[-1, ms]/" ~/tk/car.py > ~/tk/car-noecho.py
           sed -e "s#~/tk/car.py#~/tk/car-noecho.py#" -e "s#/opt/car/car.py#/opt/car/car-noecho.py#" ~/vt/car.sh > ~/vt/car-noecho.sh
           bash ~/vt/car-noecho.sh 10800'

   To stop it later, use a pattern that cannot match the ssh shell's own command line, for example
   `sudo pkill -f '[c]ar-noecho.py'`. A plain `pkill -f car-noecho.py` inside the same `vm '...'` call also kills that
   call's shell.
5. Wait until Home's sync runs the station and the car is connected (`DECKAI_TINYROVER_FRAME` in the journal). Then
   start the console capture: `sudo tcpdump -i lo -s 0 -U -w /var/tmp/c8787.pcap tcp dst port 8787`.
6. Build a package. BOOT12 is the VM's own boot: `tr -dc 0-9a-f < /proc/sys/kernel/random/boot_id | cut -c1-12` (it
   equals `boot=` of the newest STATION line). NONCE: `py -c "import secrets; print(secrets.token_hex(8))"`.

       vm 'cd ~/u && export PYTHONPATH=$PWD:$PWD/deckai-linux
           openssl dgst -sha256 -sign ~/vt/t.key -out ~/tk/home-435d/manifest.sig ~/tk/home-435d/manifest.json
           ~/packvenv/bin/python deckai-linux/build_tinyrover_overlay.py --home ~/tk/home-435d \
               --home-release $(sha256sum ~/tk/home-435d/manifest.json | cut -c1-64) --public-key ~/tk/release.pub \
               --signing-key ~/vt/t.key --mode stage-b --shadow-diag <NONCE> <BOOT12> --out ~/tk/acc-<name>'

   Check that `tinyrover-shadow-diag.json` holds exactly `{"boot","nonce"}` and that both `shadow-diag/` scripts and
   `tinyrover_shadow_order.py` are members. This run has no `--worker`: Talk keeps its worker, and the rover part is
   the same.
7. Copy `~/tk/acc-<name>/{app.pyz,manifest.json,manifest.sig}` to the host and install with the rig's `dep.py deploy`
   (the managed-release path).
8. Read Home's journal, the same lines the doc's remote reader gets:
   `sudo journalctl -b _UID=1001 -o short-unix --since @<t> | grep -E 'DECKAI_TINYROVER_(STILL|SHADOW|DIAG|OVERLAY|STATION)|TALK_WARM'`.
   Check each line against the regexes of section 8, and check that each is at most 190 characters before
   ` logged=HH:MM:SSZ` (`MAX_LINE`).
9. The sequence of packages, each with a new nonce:

   | Step | Package | Action | Expect |
   |---|---|---|---|
   | a | P1 (boot = VM) | install | STILL, STILL_TOF, SHADOW, SHADOW_ACT once, by itself |
   | b | — | `systemctl --user -M deckai@ restart deckai-app` (VM only), wait 200 s | no STILL/SHADOW/DIAG line |
   | c | P1 again | install the same bundle | nothing re-runs |
   | d | PW (boot = `0123456789ab`) | install | `DIAG nonce=<8> REFUSED:wrong_boot` |
   | e | P1 again | install (a real trial now, because PW is current), wait 200 s | no STILL/SHADOW/DIAG line |
   | f | P2 (boot = VM), car with rear `[-1, ms]` | install | STILL_BAD `rear_bad=no_echo:<count>` and SHADOW `actions_sent=0` |
   | g | PG (boot = VM), car stopped | install, wait 10 min | `DIAG nonce=<8> GAVE_UP:camera_<state> waited=600` |
   | h | — | restart Home, wait 200 s | no STILL/SHADOW/DIAG line |
10. Read the receipts `state/stage-b/shadow-diag-<nonce>.json` and the last row of every `logs/*-diag-<nonce>.jsonl`
    in the SSD store. Count `drive_command_received` in the car's output. List every HTTP request line in the
    capture. Then power the VM off and delete its disks.

## 3. Results

Nonces: P1 `8510adb2`, PW `faec35b2`, P2 `8d26edb4`, PG `eeb74c59`. VM boot `9e23…` for the whole run. Every
install reply came from a fresh, same-boot live check: P1 PASS (21.8 s), PW PASS (18.6 s), P1 again after PW PASS
(19.4 s), P2 PASS (15.0 s), PG PASS (20.6 s). The plain re-install of the current P1 answered UNCHANGED (14.7 s) and
restarted nothing.

| # | Item | Result | Evidence (journal lines with the host name and pid cut; nonces at 8 hex) |
|---|---|---|---|
| 1 | First settled Home start triggers the diagnostic exactly once, by itself: 30 s still read, then 120 s shadow run | **PASS** | P1 installed at t0. `DECKAI_TINYROVER_OVERLAY mode=stage-b base=bcc95713a01d` at t0+17 s. `DECKAI_TINYROVER_STILL run=8510adb2 rows=268 …` at t0+119 s. `DECKAI_TINYROVER_SHADOW run=e30fa037 preds=1155 …` at t0+299 s. One STILL and one SHADOW in the window, with no tap and no other trigger. Receipt `state=PASS`. Units: `deckai-tinyrover-diag.service` ran `tinyrover_still.py --seconds 30`, then `tinyrover_shadow_diag.py --seconds 120`. |
| 2 | STILL, STILL_TOF and STILL_BAD match the regexes; rear `[-1, fresh ms]` gives `rear_bad=no_echo:<count>`; count kept; every line within the cap | **PASS** | P2: `DECKAI_TINYROVER_STILL run=8d26edb4 rows=259 active_all_stop=1 imu_ready=259 tilt=0 crash=0 session=1 seq=62-362` (112 B). `DECKAI_TINYROVER_STILL_TOF run=8d26edb4 front_valid=259/800/800/0 rear_valid=0` (78 B). `DECKAI_TINYROVER_STILL_BAD run=8d26edb4 front_bad=none rear_bad=no_echo:259` (75 B). The count 259 equals rows=259 and the log summary's `rear: rows 259, valid 0, no_echo 259`. All 3 regexes match. P1 (rear valid) gave STILL (114 B) and STILL_TOF `rear_valid=268/800/800/0` (90 B) and, as it should, no STILL_BAD. Largest line in the run: SHADOW, 163 B; the cap is 190. |
| 3 | SHADOW shows `actions_sent=0`; SHADOW_ACT appears | **PASS** | P1: `DECKAI_TINYROVER_SHADOW run=e30fa037 preds=1155 hash_ok=1156 mismatch=0 stale=1 fallbacks=1155 conf=0.1156/0.1156/0.1156 actions_sent=0 model=diag sha=6e976488e1d2`, then `DECKAI_TINYROVER_SHADOW_ACT run=e30fa037 by_action=STOP:1155 raw_top1=F:1155` 12 s later. P2: `… preds=1048 … mismatch=0 … actions_sent=0 …` and `SHADOW_ACT … by_action=STOP:1048 raw_top1=F:1048`. Regexes match; preds > 0, mismatch = 0. |
| 4 | Zero-action evidence: only GET `/`, `/state`, `/image`; the station runs with `--no-remote-drive` | **PASS** | Capture of every request to the console port, whole run, any process: `4 GET /`, `8106 GET /state`, `2242 GET /image`, and no other method or path. The scripts' own counts: still `{GET /: 1, GET /state: 269}`, shadow `{GET /: 1, GET /state: 2490, GET /image: 1161}`, `action_commands_sent=0` in every still and shadow summary. Station argv (`state/station.json` and the unit) contains `--no-remote-drive`. Every STATION line in the windows says `remote_drive=off`. The fake rover logged `drive_command_received` 0 times in both car runs: no MOVE, HOLD or REL reached it, only heartbeats and STOP. |
| 5 | A second trigger does not re-run: Home restart, and the same package installed again | **PASS** | (b) Restart: a new Home start (`DECKAI_TINYROVER_OVERLAY`, new pid), then 210 s with no STILL, SHADOW or DIAG line. (c) Same bundle while current: the deploy answered `UNCHANGED`, with no restart and no line. (e) Same P1 bundle installed again after PW (a real trial and restart, reply PASS): a new Home start, then 200 s with no STILL, SHADOW or DIAG line. The claim file `shadow-diag-8510adb2….json` (0600, `state=PASS`) ended it at `DONE_BEFORE`, silently, as designed. |
| 6a | Wrong BOOT12 gives `REFUSED:wrong_boot` | **PASS** | PW (boot `0123456789ab`): `DECKAI_TINYROVER_DIAG nonce=faec35b2 REFUSED:wrong_boot`, regex matches. No receipt was written for this nonce (refused before the claim, as section 4 says). |
| 6b | A gate failure (camera not live) gives a final GAVE_UP and no re-run | **PASS** | PG with the car stopped: `DECKAI_TINYROVER_DIAG nonce=eeb74c59 GAVE_UP:camera_waiting waited=600`, about 630 s after the install. Receipt `state=GAVE_UP:camera_waiting`. No still or shadow log for this nonce. (h) A Home restart afterwards: 210 s with no line. The claim blocks the re-run. |

Not failures, as section 8 says: `DECKAI_TALK_WARM state=released why=warm-unsupported` at each Home start (the VM's
older worker has no warm session), and the station keeping its pid across every install (the installer does not
restart it).

Seen on the way, also as designed:
- P2 was installed while the car was briefly not running (see section 4). The gate waited, polling every 10 s. When
  the car came back, `camera=live` and the run went on normally. This is the step-4 wait in a case that succeeds.
- One earlier attempt (nonce `2a2ad89d`, see section 4) also ended with receipt `state=PASS`, before its VM was
  stopped from outside.

## 4. Deviations and what they mean

- **First attempt cut short.** The first VM was force-stopped from the host by a blanket QEMU kill in another rig job,
  a few minutes after its P1 install. That job's scripts now stop only their own QEMU. The whole sequence above was
  then run again on a fresh overlay with new nonces. The cut attempt's nonce stays used: it is claimed on the copied
  SSD store.
- **Fake rover start.** The first `car-noecho.sh` still ran `/opt/car/car.py`, because `car.sh` copies to and runs
  from `/opt/car/`. So P1 ran with a valid rear reading, and the no-echo case was run as P2. Step 4 of the procedure
  above has the fixed command.
- **No `--worker` in the packages.** The test is about the rover order, which does not depend on the voice worker.
  Batch 9 will carry its own worker, which adds no rover member (deploy doc section 5).
- **The VM is not the Deck.** It has 2 vCPUs, 3 GiB, a simulated rover and no real Talk session. The order of the
  Talk/station interaction and the timings are VM values.

## 5. Files

Raw evidence, kept on the lead's machine under `<vm rig>/tinyrover-acceptance/` (not redacted: full nonces and the
VM's boot id):
- `ev/`: the journal windows `p1-first`, `restart-again`, `p1-same`, `pw-first`, `p1-back`, `p2-first`, `pg-first`
  and `restart-gate` (`.txt`), the deploy replies `deploy-*.json`, `evidence.txt` (receipts, log summaries, argv, car
  count, console request lines) and `serial.log`;
- `rig/`: the host scripts used.

The VM and its disks were deleted after the run.
