"""CoreS3 gesture alignment from deck/deckai-side 4e35060, tinyrover_drive_capture.py.
Only signed, acknowledged holds with a clean end are eligible. Compare on S3 time.
"""

STOP_WINDOW_MS = 1000
STEP_US = 300_000  # = tinyrover_learn.STEP_US: neighbouring frames are near copies
START_SLACK_MS = 50  # the ack's rx time and the gate's start must agree this well
MOVES = ("F", "B", "L", "R", "FL", "FR", "BL", "BR")
# Gate.why is the gate's latest word when a row is SENT: after REL + STOP the next heartbeat already says "ready", so a
# good end cannot be proven from it. A row that names a fault or a lost link still refuses the hold.
S3_END_BAD = (
    "hold_timeout",
    "link_timeout",
    "disconnect",
    "touch_timeout",
    "impact",
    "tilt",
    "imu_stale",
    "front_close",
    "rear_close",
    "front_unknown",
    "rear_unknown",
    "calibration_hold_lost",
    "calibration_range_lost",
    "send_fail",
)
DECK_END_OK = (
    "released",
    "changed",
    "button",
    "cancel",
    "blur",
    "exit",
    "talk",
    "opposite",
)
MASK = 0xFFFFFFFF


def after(a, b):
    """a - b on the CoreS3's wrapping ms clock, as a signed number."""
    return ((a - b + (1 << 31)) & MASK) - (1 << 31)


def capture_ms(frame):
    return (int(frame["capture_us"]) // 1000) & MASK


def holds(events):
    """([confirmed hold], {why: count} of the others). A hold: gesture, arm, action, id, start, end (CoreS3 ms)."""
    sent = {e["serial"]: e for e in events if e.get("type") == "drive_hold"}
    refused = {
        e.get("gesture")
        for e in events
        if e.get("type") == "drive_refused" and e.get("gesture")
    }
    ended = {}
    for e in events:
        if e.get("type") == "drive_end":
            ended.setdefault(e.get("gesture"), e.get("why"))
    found, why = {}, {}
    for i, e in enumerate(events):
        if (
            e.get("type") != "ack"
            or e.get("result") != "accepted"
            or e.get("serial") not in sent
        ):
            continue
        row = sent[e["serial"]]
        gesture = row.get("gesture")
        if gesture in found:
            continue
        if row.get("source") != "human":
            why["not_human"] = why.get("not_human", 0) + 1
            continue
        found[gesture] = (i, row, e)
    out = []
    for gesture, (i, row, ack) in found.items():
        reason = None
        number = ack.get("id")
        rows = [
            e
            for e in events[i + 1 :]
            if e.get("type") in ("frame", "state") and e.get("id") == number
        ]
        moving = next((e for e in rows if e.get("active") == row["action"]), None)
        end = next((e for e in rows if e.get("active") == "STOP"), None)
        if row.get("action") not in MOVES:
            reason = "bad_action"
        elif gesture in refused:
            reason = "refused"
        elif ended.get(gesture) not in DECK_END_OK:
            reason = "deck_end_" + str(ended.get(gesture) or "missing")[:16]
        elif (
            moving is None
            or moving.get("mode") != "WEB_BENCH"
            or moving.get("arm") != row.get("arm")
        ):
            reason = "not_applied"
        elif end is None:
            reason = "no_end"
        elif end.get("why") in S3_END_BAD or not isinstance(end.get("end"), int):
            reason = "s3_end_" + str(end.get("why"))[:16]
        elif (
            abs(after(int(moving["start"]) & MASK, (int(ack["rx_us"]) // 1000) & MASK))
            > START_SLACK_MS
        ):
            reason = "clock_mismatch"
        if reason:
            why[reason] = why.get(reason, 0) + 1
            continue
        out.append(
            {
                "gesture": gesture,
                "arm": row["arm"],
                "action": row["action"],
                "id": number,
                "start": int(moving["start"]) & MASK,
                "end": int(end["end"]) & MASK,
            }
        )
    return out, why


def usable(frame):
    return (
        frame.get("fresh") == "fresh"
        and not frame.get("gap")
        and frame.get("imu_ok")
        and not frame.get("hit")
        and not frame.get("tilt")
        and isinstance(frame.get("sha256"), str)
        and isinstance(frame.get("seq"), int)
        and isinstance(frame.get("capture_us"), int)
    )


def label(events):
    """({seq: action}, {why: count}) for one round: the confirmed holds' pictures and the STOP after each."""
    confirmed, why = holds(events)
    frames = [e for e in events if e.get("type") == "frame"]
    labels = {}

    def drop(reason):
        why[reason] = why.get(reason, 0) + 1

    for hold in confirmed:
        moving, stopped = [], []
        for f in frames:
            if f.get("id") != hold["id"] or not isinstance(f.get("capture_us"), int):
                continue
            t = capture_ms(f)
            if after(t, hold["start"]) <= 0:
                drop(
                    "before_start"
                )  # taken before the press (maybe delivered during the hold)
            elif after(t, hold["end"]) < 0:
                if f.get("mode") != "WEB_BENCH" or f.get("arm") != hold["arm"]:
                    drop("mode_or_arm")
                elif usable(f):
                    moving.append(f)
                else:
                    drop("unusable")
            elif after(t, hold["end"]) == 0:
                drop("at_end")
            elif after(t, hold["end"]) <= STOP_WINDOW_MS:
                if f.get("active") != "STOP" or f.get("mode") not in (
                    "WEB_BENCH",
                    "LOCK",
                ):
                    drop("not_stopped")
                elif usable(f):
                    stopped.append(f)
                else:
                    drop("unusable")
        for group, action in ((moving, hold["action"]), (stopped, "STOP")):
            last = None
            for f in sorted(group, key=lambda f: f["capture_us"]):
                if f["seq"] in labels:
                    if labels[f["seq"]] != action:
                        labels.pop(f["seq"])
                        drop("conflict")
                    continue
                if last is None or f["capture_us"] - last >= STEP_US:
                    labels[f["seq"]] = action
                    last = f["capture_us"]
    return labels, why
