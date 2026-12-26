"""Offline RGB acceptance via the real recorder, automatic queue and shadow worker.
Supply a NEW isolated folder. No network connection, rover keys or motor commands.
"""

import asyncio
import json
from pathlib import Path
import sys
import tempfile
import time

from donkey_software_loop import make_route
from donkey_shadow import verify_bundle
from mac_learning import Learning, read
from policy import ACTIONS, digest
from station import Run, clock


async def record(lab, name, role, count):
    with tempfile.TemporaryDirectory() as tmp:
        data = Path(tmp)
        make_route(data, name, "train" if role == "train" else "eval", count, rgb=True)
        hello = dict(device="TEST-FIXTURE", epoch="0123456789ABCDEF", session=9)
        source = Run(data, hello, "bench", "fixture")
        lab.start(source, role, name)
        seq = 0

        def picture(action, take, number, ms, begin):
            nonlocal seq
            seq += 1
            src = data / f"{name}-{action}-{take}" / "1.jpg"
            rgb = src.read_bytes()
            (source.d / f"{seq}.jpg").write_bytes(rgb)
            f = dict(
                type="frame",
                seq=seq,
                epoch=hello["epoch"],
                session=9,
                id=number,
                mode="WEB_BENCH",
                arm=7,
                active=action,
                start=begin,
                end=ms - 10,
                why="released" if action == "STOP" else "hold",
                jpeg_mode="RGB",
                front=[800, ms],
                rear=[800, ms],
                sonar=[-1, 0],
                ms=ms,
                imu_ok=1,
                hit=0,
                tilt=0,
                imu=[[ms, 0, 0, 1, 0, 0, 0]],
                capture_us=ms * 1000,
                fresh="fresh",
                sha256=digest(rgb),
                ingress_ns=clock(),
                age_upper_ns=1000000,
            )
            lab.ingest(source, f, rgb)

        ms = 0
        for take in range(count):
            for i, action in enumerate(ACTIONS[1:], 1):
                number = take * 8 + i
                ms += 250
                lab.ingest(
                    source,
                    dict(
                        type="drive_hold",
                        gesture=number,
                        serial=number,
                        arm=7,
                        source="human",
                        action=action,
                    ),
                    None,
                )
                lab.ingest(
                    source,
                    dict(
                        type="ack",
                        result="accepted",
                        serial=number,
                        id=number,
                        seq=number,
                        rx_us=ms * 1000,
                    ),
                    None,
                )
                picture(action, take, number, ms + 40, ms)
                lab.ingest(
                    source, dict(type="drive_end", gesture=number, why="released"), None
                )
                lab.ingest(
                    source,
                    dict(
                        type="state",
                        active="STOP",
                        id=number,
                        why="released",
                        end=ms + 80,
                    ),
                    None,
                )
            picture("STOP", take, number, ms + 130, ms)
        for n in range(1, 11):
            picture("STOP", 0, 0, ms + 130 + n * 100, 0)
        await lab.stop()
        assert lab.completed["labels"] == 9 * count, lab.completed
        source.close(False)


async def wait_for(check, seconds=180):
    async with asyncio.timeout(seconds):
        while not check():
            await asyncio.sleep(0.2)


async def demo(root):
    root.mkdir(parents=True, exist_ok=False)
    lab = Learning(root, sys.executable)
    monitor = asyncio.create_task(lab.monitor())
    await wait_for(lambda: lab.status()["training"].get("status") == "need_routes")
    for args in [
        ("train1", "train", 12),
        ("train2", "train", 12),
        ("old3", "old", 3),
        ("new4", "new", 3),
    ]:
        await record(lab, *args)

    def finished(n):
        t = lab.status()["training"]
        assert t.get("status") != "error", t
        return t.get("generation") == n and t.get("status") == "finished"

    await wait_for(lambda: finished(1))
    first = lab.status()["training"]
    print(
        "first",
        first["decision"],
        first["scores"],
        first["train"],
        first["eval"],
        flush=True,
    )
    bundle = root / "ready" / first["job"]
    assert verify_bundle(bundle)["job"] == first["job"]
    lab.dirty.set()
    await asyncio.sleep(0.1)
    await wait_for(lambda: not lab.dirty.is_set() and finished(1))
    await record(lab, "train5", "train", 4)
    await wait_for(lambda: finished(2))
    second = lab.status()["training"]
    assert second["job"] != first["job"]
    print("next", second["decision"], second["scores"], flush=True)
    assert (
        read(root / "candidate.json", {})["job"]
        == (second if second["decision"] == "improved" else first)["job"]
    )
    monitor.cancel()
    shadow = asyncio.create_task(lab.shadow())
    await wait_for(lambda: lab.model == "online")
    frame, image = lab.latest
    for seq in range(20):
        lab.ingest(None, dict(frame, seq=seq, ingress_ns=clock()), image)
        await asyncio.sleep(0.08)
        if lab.prediction:
            break
    assert lab.prediction
    print("shadow", lab.prediction["action"], lab.prediction["seq"], flush=True)
    shadow.cancel()
    await asyncio.gather(shadow, monitor, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(demo(Path(sys.argv[1])))
