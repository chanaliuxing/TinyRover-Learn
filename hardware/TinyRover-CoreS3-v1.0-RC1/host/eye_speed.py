"""How fast does this computer judge pictures? Made-up pictures, no rover, sends nothing.

    ROVER_EYE_THREADS=2 python eye_speed.py PYTHON MODEL [LEARNED_FOLDER] [SECONDS] [A_SECOND]

One line per picture: seconds since the start, milliseconds from picture to answer. The last line sums up.
The car is only fit to drive by itself when 90 % are answered within 300 ms.
"""
import asyncio
import io
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from roam_eyes import RoamEyes


def pictures():
    dice = np.random.default_rng(1)
    for _ in range(8):
        im = Image.new("RGB", (320, 240), (150, 140, 130))
        draw = ImageDraw.Draw(im)
        draw.rectangle((0, 110, 320, 240), fill=(110, 90, 70))
        for x in dice.integers(0, 300, 3):
            draw.rectangle((x, 60, x + 12, int(dice.integers(130, 200))), fill=(40, 40, 40))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=80)
        yield out.getvalue()


async def main(python, model, folder=None, seconds="60", rate="5"):
    eyes, took, given = RoamEyes(python, model, Path(folder) if folder else None), [], list(pictures())
    await eyes.start()
    if not eyes.ready:
        raise SystemExit("the camera program did not start")
    start = time.monotonic()
    try:
        while (at := time.monotonic()) - start < float(seconds):
            answer = await eyes.ask(given[len(took) % len(given)], 800)
            if answer is None:
                raise SystemExit("no answer")
            took.append((time.monotonic() - at) * 1000)
            print(f"{at - start:.2f} {took[-1]:.0f}", flush=True)
            await asyncio.sleep(max(0, 1 / float(rate) - (time.monotonic() - at)))
    finally:
        eyes.stop()
    p50, p90, most = np.percentile(took, [50, 90, 100])
    print(f"pictures {len(took)} p50 {p50:.0f} p90 {p90:.0f} most {most:.0f} ms, over 300 ms {np.mean(np.array(took) > 300):.0%}")


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:]))
