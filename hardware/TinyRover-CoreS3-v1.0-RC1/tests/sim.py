"""A motor-free simulated CoreS3. No real car may be connected during demo."""

import sys, asyncio, io, time, math, json, argparse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
from station import sign, pair, unpack
from aiohttp import ClientSession
from PIL import Image, ImageDraw
import hmac, secrets


async def run(seconds=30):
    key = pair(Path(".rover-key"))
    session = secrets.randbits(32)
    epoch = secrets.token_hex(8)
    floor = time.monotonic_ns() // 1000 - 3000000

    def t():
        return time.monotonic_ns() // 1000 - floor

    async with ClientSession() as client:
        async with client.ws_connect("http://127.0.0.1:8765/rover") as ws:

            async def send(typ, img=b"", **fields):
                body = (
                    json.dumps(dict(type=typ, session=session, **fields)).encode()
                    + b"\n"
                    + img
                )
                await ws.send_bytes(sign(key, body))

            await send("hello", v=1, epoch=epoch, camera=1, device="SIM")
            last = "STOP"
            aid = 0
            seq = 0
            start = 0
            action_seq = 0
            mode = "REMOTE"
            arm = 1

            async def receive():
                nonlocal aid, last, start, action_seq, mode, arm
                async for m in ws:
                    raw = m.data
                    assert hmac.compare_digest(raw, sign(key, raw[32:]))
                    tag, r, op, f, k, a, ms, ttl = raw[32:].decode().split()
                    assert int(tag) == session
                    result = "hb"
                    if op == "MOVE":
                        assert mode == "REMOTE" and int(k) == arm and 0 < int(f) <= seq
                        result = "accepted"
                        aid += 1
                        last = a
                        start = t() // 1000
                        action_seq = int(f)
                    if op == "STOP":
                        mode = "LOCK"
                        result = "stop"
                        arm += 1
                    await send(
                        "ack",
                        serial=int(r),
                        seq=int(f),
                        id=aid,
                        rx_us=t(),
                        result=result,
                    )

            listen = asyncio.create_task(receive())
            for i in range(int(seconds * 10)):
                await asyncio.sleep(0.1)
                if listen.done():
                    await listen
                    break
                seq += 1
                b = io.BytesIO()
                im = Image.new("L", (320, 240), 40)
                d = ImageDraw.Draw(im)
                d.polygon([(140, 90), (170, 90), (320, 240), (0, 240)], 90)
                x = int(140 + 85 * math.sin(i / 20))
                d.rectangle((x, 90, x + 36, 140), fill=200)
                d.text((14, 12), "SIMULATION  /  NO MOTORS   %05d" % seq, fill=240)
                im.save(b, "JPEG")
                now = t()
                at = now // 1000
                active = at - start < 120
                await send(
                    "frame",
                    b.getvalue(),
                    seq=seq,
                    epoch=epoch,
                    capture_us=now - 23000,
                    send_us=now,
                    ms=at,
                    front=[1050, at],
                    sonar=[1052, at],
                    rear=[665, at],
                    light=[58, 42, 16, at],
                    env=[2150, 4550, at],
                    imu=[[at, 0, 0, 1, 0, 0, 0]],
                    imu_ok=1,
                    hit=0,
                    tilt=0,
                    battery=[81, 3900],
                    rssi=-45,
                    arm=arm,
                    mode=mode,
                    id=aid,
                    active=last if active else "STOP",
                    last=last,
                    why="pulse" if active else "complete",
                    start=start,
                    end=start + 120,
                    action_seq=action_seq,
                    imu_drop=0,
                )
            listen.cancel()


if __name__ == "__main__":
    asyncio.run(run(float(sys.argv[1]) if len(sys.argv) > 1 else 30))
