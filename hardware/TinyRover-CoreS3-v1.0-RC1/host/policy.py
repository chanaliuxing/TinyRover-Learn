"""A small, inspectable imitation baseline for hardware episodes. No pickle."""

import json, math, os, hashlib, io
from pathlib import Path
import numpy as np
from PIL import Image
from urllib.parse import urlparse
from urllib.request import Request, build_opener, HTTPRedirectHandler

ACTIONS = ["STOP", "F", "B", "L", "R", "FL", "FR", "BL", "BR"]
N = 12 * 8 + 12


def canon(v):
    return json.dumps(
        v, allow_nan=False, separators=(",", ":"), sort_keys=True
    ).encode()


def digest(b):
    return hashlib.sha256(b).hexdigest()


def camera_rotation(device):
    if device.get("camera_mount") == "inverted":
        return 0
    name = device.get("device", "")
    return 180 if isinstance(name, str) and name.startswith("Rover-") else 0


def features(b, meta):
    with Image.open(io.BytesIO(b)) as im:
        if im.format != "JPEG" or im.size != (320, 240):
            raise ValueError("expected QVGA JPEG")
        x = (
            np.asarray(im.convert("L").resize((12, 8)), dtype=float).reshape(-1) / 127.5
            - 1
        )
    extra = []
    for k, age in [("front", 220), ("rear", 220), ("sonar", 350)]:
        mm, at = meta[k]
        ok = mm > 0 and ((meta["ms"] - at) & 0xFFFFFFFF) < age
        extra.extend([min(mm, 2000) / 1000 if ok else 0, float(ok)])
    imu = meta["imu"]
    if not meta["imu_ok"] or not imu:
        raise ValueError("no fresh IMU")
    extra.extend(
        np.clip(np.array(imu[-1][1:]) / [2, 2, 2, 360, 360, 360], -1, 1).tolist()
    )
    vec = np.r_[x, extra]
    if vec.shape != (N,) or not np.isfinite(vec).all():
        raise ValueError("features")
    return vec.round(5).tolist()


def allowed(a, m):
    if a == "STOP":
        return True
    if m["hit"] or m["tilt"] or not m["imu_ok"]:
        return False

    def dist(k, n=220):
        v, t = m[k]
        return v if ((m["ms"] - t) & 0xFFFFFFFF) < n and v > 0 else None

    if a.startswith("F"):
        return (dist("front") or 0) >= 350 and (dist("sonar", 350) or 9999) >= 350
    if a.startswith("B"):
        return (dist("rear") or 0) >= 300
    return True


def fit(rows):
    x = np.asarray([r["x"] for r in rows], float)
    y = np.array([ACTIONS.index(r["y"]) for r in rows])
    if (
        x.shape != (len(y), N)
        or len(y) < 2
        or not np.isfinite(x).all()
        or abs(x).max() > 4
    ):
        raise ValueError("invalid features")
    classes = sorted(set(map(int, y)))
    x = np.c_[x, np.ones(len(x))]
    # Class-balanced regularized multinomial logistic regression.
    y1 = np.eye(len(classes))[[classes.index(int(i)) for i in y]]
    w = np.zeros((N + 1, len(classes)))
    for _ in range(250):
        z = x @ w
        z -= z.max(1, keepdims=True)
        p = np.exp(z)
        p /= p.sum(1, keepdims=True)
        weights = (y1 / y1.sum(0)).sum(1, keepdims=True) / len(classes)
        w -= 0.16 * (x.T @ ((p - y1) * weights) + 0.006 * w)
    return {"schema": 1, "classes": classes, "w": w.round(8).tolist()}


def checked(m):
    c = m["classes"]
    w = np.asarray(m["w"], float)
    if (
        m["schema"] != 1
        or not c
        or c != sorted(set(c))
        or any(type(i) != int or not 0 <= i < 9 for i in c)
        or w.shape != (N + 1, len(c))
        or not np.isfinite(w).all()
        or abs(w).max() > 100
    ):
        raise ValueError("invalid model")
    return m


def infer(m, x):
    if not m:
        return "STOP", 1.0
    z = np.r_[x, 1.0] @ np.asarray(m["w"])
    p = np.exp(z - z.max())
    p /= p.sum()
    k = int(p.argmax())
    return ACTIONS[m["classes"][k]], float(p[k])


def active(root):
    ptr = root / "active.json"
    if not ptr.exists():
        return None, "stop"
    rev = json.loads(ptr.read_text())["current"]
    if rev == "stop":
        return None, rev
    b = (root / (rev + ".json")).read_bytes()
    if digest(b) != rev:
        raise ValueError("revision hash mismatch")
    return checked(json.loads(b)), rev


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def remote(base, op, body, timeout):
    u = urlparse(base)
    if u.scheme != "https" and not (
        u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost")
    ):
        raise ValueError("Use HTTPS or an SSH tunnel")
    token = os.environ["ROVER_CLOUD_TOKEN"]
    req = Request(
        base.rstrip("/") + "/" + op,
        data=canon(body),
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
        },
    )
    with build_opener(NoRedirect).open(req, timeout=timeout) as r:
        return json.loads(r.read(512000))
