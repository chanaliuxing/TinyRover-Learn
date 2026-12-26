"""Optional provenance metadata for a single RC1 capture episode."""

import json


PURPOSES = frozenset(("demo", "correction", "shadow", "calibration"))
TEXT_FIELDS = frozenset(("profile", "task", "firmware", "vehicle", "mount", "floor", "light"))
FLAG_FIELDS = frozenset(("level_surface", "fixed_boards"))


def capture_scope(row):
    context = row["capture_context"] or {}
    return row["capture_device"], context.get("profile"), context.get("task")


def validate_capture_scope(rows):
    if len({capture_scope(row) for row in rows}) > 1:
        raise ValueError("mixed capture device, profile or task")
    # Kept out of capture_scope: its digest names existing candidate lineages.
    if len({tuple(row["camera"]) for row in rows if "camera" in row}) > 1:
        raise ValueError("mixed camera orientation or color mode")


def read_capture_context(path):
    context = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(context, dict):
        raise ValueError("capture context must be a JSON object")
    extra = set(context) - (TEXT_FIELDS | FLAG_FIELDS | {"purpose", "car_battery_mv", "yaw_sign"})
    if extra:
        raise ValueError("unexpected capture context fields")
    purpose = context.get("purpose")
    if not isinstance(purpose, str) or purpose not in PURPOSES:
        raise ValueError("invalid capture purpose")
    for name in (set(context) & TEXT_FIELDS) | {"profile", "task"}:
        value = context.get(name)
        if not isinstance(value, str) or not value or value != value.strip():
            raise ValueError(f"capture {name} must be nonempty text")
    for name in set(context) & FLAG_FIELDS:
        if type(context[name]) is not bool:
            raise ValueError(f"capture {name} must be a boolean")
    battery = context.get("car_battery_mv")
    if battery is not None and (type(battery) is not int or battery <= 0):
        raise ValueError("car_battery_mv must be positive millivolts or null")
    yaw = context.get("yaw_sign")
    if yaw is not None and (type(yaw) is not int or yaw not in (-1, 1)):
        raise ValueError("yaw_sign must be -1, 1 or null")
    return context
