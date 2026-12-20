"""Synthetic fixtures kept out of the actual data and revision folders."""

import sys, tempfile, io, json, os, subprocess, secrets, time
from pathlib import Path
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
from train import cycle, change, examples, active, digest, save, canon, remote
from station import sign, unpack
from unittest import TestCase


def session(path, group, k, split):
    path.mkdir()
    save(
        path / "run.json", dict(device=dict(device="fixture"), group=group, split=split)
    )
    with (path / "events.jsonl").open("wb") as o:
        for i in range(1, 31):
            y = "F" if i % 2 == 0 else "STOP"
            im = Image.new("L", (320, 240), i + k if y == "F" else 245 - i - k)
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=100)
            b = buf.getvalue()
            (path / f"{i}.jpg").write_bytes(b)
            m = dict(
                type="frame",
                seq=i,
                capture_us=i * 100000,
                ms=i * 100,
                imu_ok=1,
                imu=[[i * 100, 0, 0, 1, 0, 0, 0]],
                front=[800, i * 100],
                rear=[650, i * 100],
                sonar=[700, i * 100],
                hit=0,
                tilt=0,
                why="complete",
                action_seq=i - 1,
                id=i - 1,
                fresh="fresh",
                sha256=digest(b),
            )
            o.write(canon(m) + b"\n")
            if i > 16:
                continue
            if y == "F":
                o.write(
                    canon(dict(type="cmd", source="human", serial=i, seq=i, action=y))
                    + b"\n"
                )
                o.write(
                    canon(dict(type="ack", serial=i, seq=i, id=i, result="accepted"))
                    + b"\n"
                )
            else:
                o.write(canon(dict(type="label", seq=i, action=y)) + b"\n")
    (path / "DONE").touch()


def test():
    key = secrets.token_bytes(32)
    pkt = sign(key, b"{}\nabc")
    assert unpack(key, pkt) == ({}, b"abc")
    with TestCase().assertRaises(ValueError):
        unpack(key, pkt[:-1] + b"1")
    with tempfile.TemporaryDirectory() as td:
        temp = Path(td)
        data = temp / "captures"
        models = temp / "models"
        data.mkdir()
        assert cycle(data, models)["decision"] == "need_labels"
        session(data / "one", "hall", 0, "train")
        session(data / "two", "desk", 20, "train")
        assert cycle(data, models)["decision"] == "shadow_only"
        session(data / "three", "garage", 49, "eval")
        report = cycle(data, models)
        print("Synthetic evaluation", report, flush=True)
        assert (
            report["decision"] == "review"
            and report["candidate"]["correct"] == 16
            and report["train"] == 32
        )
        assert report == cycle(data, models)
        rev = report["revision"]
        assert active(models)[1] == "stop"
        change(models, rev)
        assert active(models)[1] == rev
        assert cycle(data, models)["decision"] == "shadow_only"
        token = secrets.token_hex(24)
        os.environ["ROVER_CLOUD_TOKEN"] = token
        server = subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).resolve().parents[1] / "host" / "worker.py"),
            ],
            cwd=td,
        )
        try:
            url = "http://127.0.0.1:9088"
            time.sleep(1)
            assert server.poll() is None
            row = next(examples(data / "one"))
            assert (
                remote(url, "predict", dict(seq=2, x=row["x"]), 2)["action"] == "STOP"
            )
            assert cycle(data, temp / "cloud", url)["revision"] == rev
        finally:
            server.terminate()
            server.wait()
        change(models, "rollback")
        assert active(models)[1] == "stop"
        path = data / "one" / "events.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        for r in rows:
            if r["seq"] == 4 and r["type"] == "frame":
                r["hit"] = 1
            if r["seq"] == 12 and r["type"] == "cmd":
                r["source"] = "model"
        path.write_bytes(b"".join(canon(x) + b"\n" for x in rows))
        assert not ({2, 4, 12} & {x["seq"] for x in examples(data / "one")})
        session(data / "bad", "hall", 72, "eval")
        with TestCase().assertRaises(ValueError):
            cycle(data, models)
    print("Loopback cloud, quality gates, hazard rejection and rollback passed.")


if __name__ == "__main__":
    test()
