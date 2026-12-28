"""Says where the console stood still. Diagnosis only: it changes nothing and never stops the car.

On 2026-12-27 the console wrote nothing for up to 2 s during drives, and runs ended for want of pictures.
A thread looks every .1 s whether the event loop still turns. After .4 s without a turn it notes the line the
loop is stuck in; once it turns again one line goes to the log. `watcher late` near the length of the stall
means that the whole program got no time from the Mac, so the noted line is then not to blame.
"""
import asyncio
import sys
import threading
import time
import traceback

LIMIT, EVERY = .4, .1


def where(ident):
    frame = sys._current_frames().get(ident)
    rows = traceback.extract_stack(frame)[-5:] if frame else []
    return " < ".join(f"{r.filename.rsplit('/', 1)[-1]}:{r.lineno} {r.name}" for r in reversed(rows))


async def watch(tell=lambda line: print(line, flush=True)):
    beat, stop, main = [time.monotonic()], threading.Event(), threading.get_ident()

    def look():
        place, since, late, last = None, 0, 0, time.monotonic()
        while not stop.is_set():
            time.sleep(EVERY)
            now = time.monotonic()
            late, last = max(late, now - last - EVERY), now
            if now - beat[0] >= LIMIT:
                if place is None:
                    place, since = where(main), beat[0]
            else:
                if place is not None:
                    tell(f"stall: {time.strftime('%H:%M:%S')} {beat[0] - since:.1f} s, watcher late {late:.1f} s, at {place}")
                place, late = None, 0

    threading.Thread(target=look, name="stalls", daemon=True).start()
    try:
        while True:
            beat[0] = time.monotonic()
            await asyncio.sleep(EVERY / 2)
    finally:
        stop.set()
