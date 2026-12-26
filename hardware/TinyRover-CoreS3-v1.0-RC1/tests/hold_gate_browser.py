"""Real page, real host, real Gate clock and a link that loses packets. Loopback only.

  hold_gate_browser.py directions|long|mode|old     (independent, may run in parallel)
"""
import asyncio
import json
import os
import sys
import time

from playwright.async_api import async_playwright
from real_gate import RealRover
from test_mac_controls import MacDrive


def events(t, kind):
    lines = (t.s.run.d / "events.jsonl").read_text().splitlines()
    return [e for e in map(json.loads, lines) if e["type"] == kind]


stalls = []


async def machine_stalls():
    # A stall of this whole process correctly ends a press after 150 ms of
    # pointer silence. Record it, so it is not mistaken for a link failure.
    last = time.monotonic()
    while True:
        await asyncio.sleep(.005)
        now = time.monotonic()
        if now-last > .05:
            stalls.append((last, now))
        last = now


async def press(page, action, seconds):
    await page.wait_for_selector("#pad[data-state=ready]", timeout=3000)
    await page.locator(f"button[data-action={action}]").hover()
    await page.mouse.down()
    await asyncio.sleep(seconds)
    up = time.monotonic()
    await page.mouse.up()
    await asyncio.sleep(.35)
    return action, up


async def main(case):
    t = MacDrive()
    t.dual = True
    await t.asyncSetUp()
    assert t.client.port not in (18788, 8765, 8787)
    rover = RealRover(t, one_way=.022, every=23)
    if case == "old":
        t.s.page = t.s.page.replace("split?25:50", "50")
        t.s.heartbeat_period = lambda: .09

    camera = asyncio.Event()
    camera.set()

    async def stream():
        while True:
            await camera.wait()
            await t.frame("STOP")
            await asyncio.sleep(.08)

    jobs = [rover.receive(), rover.apply(), rover.safety(), t.s.watchdog(), machine_stalls()]
    if case != "long":          # no video at all during the long line-of-sight hold
        jobs.append(stream())
    tasks = [asyncio.create_task(j) for j in jobs]
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True, executable_path=os.environ.get("PLAYWRIGHT_EXECUTABLE_PATH"))
            context = await browser.new_context(viewport=dict(width=1280, height=800))
            page = await context.new_page()
            await page.goto(str(t.client.make_url("/")))
            await page.wait_for_selector("#sightBox:not([hidden])", timeout=3000)
            assert not await page.is_checked("#sight")
            await page.check("#sight")
            await page.wait_for_selector("#policy[data-mode=sight]", timeout=2000)

            if case in ("directions", "old"):
                held = []
                for a in ("F", "B", "L", "R", "FL", "FR", "BL", "BR"):
                    for attempt in range(3):
                        begun = time.monotonic()
                        result = await press(page, a, 2.2)
                        hit = [round((e-b)*1000) for b, e in stalls if e > begun]
                        if case == "old" or not hit or attempt == 2:
                            break
                        print(a, "repeated: this computer stalled for", hit, "ms")
                    held.append(result)
                # A stop before the button is up is a broken hold. After it, either
                # the release arrived or, if that packet was lost, the cutoff did it.
                broken, stops = [], list(rover.stops)
                for a, up in held:
                    mine = [s for s in stops if up-2.3 < s[3] < up+.35]
                    if len(mine) != 1 or mine[0][0] != a or mine[0][3] < up:
                        broken.append((a, [(s[0], s[1], s[2], round((s[3]-up)*1000)) for s in mine]))
                    else:
                        assert mine[0][3]-up < .3, mine
                print(case, "losses", rover.losses, "broken", broken)
                await asyncio.sleep(.5)
                for x in events(t, "hold_trace"):
                    print(x["action"], "sent", x["sent"], "send gap", x["max_send_gap_ms"],
                          "rover gap", x["max_rover_rx_gap_ms"], x["rows"][-1][5])
                for e in events(t, "drive_refused") + events(t, "drive_start_blocked"):
                    print(e["type"], e["why"], e.get("status_silence_ms"), e.get("pointer_silence_ms"))
                print("ends", [e["why"] for e in events(t, "drive_pointer") if e["event"] == "end"])
                if case == "old":
                    assert len(broken) >= 3, "the old spacing should reproduce the failure"
                    return
                assert not broken
                assert rover.losses >= 20
                assert all(e["sight"] for e in events(t, "drive_pointer"))
                traces = events(t, "hold_trace")
                assert len(traces) >= 8 and all(len(x["rows"]) <= 32 for x in traces)
                print("rover rx gap ms", [x["max_rover_rx_gap_ms"] for x in traces])
                assert sorted(x["max_rover_rx_gap_ms"] for x in traces)[len(traces)//2] < 160

            if case == "long":
                await press(page, "B", 30)
                print("30 s B", rover.stops, "losses", rover.losses)
                assert len(rover.stops) == 1 and rover.stops[0][1] == "released"
                # Link dies during a press: the Gate stops alone, late packets never restart it.
                await page.locator("button[data-action=F]").hover()
                await page.mouse.down()
                await asyncio.sleep(.5)
                assert rover.g.active() == b"F"
                rover.dead = True
                await asyncio.sleep(.6)
                assert rover.stops[-1][0] == "F" and rover.g.active() == b"STOP"
                assert rover.stops[-1][1] == "hold_timeout" and rover.stops[-1][2] < 230
                number, rover.dead = rover.g.number(), False
                await asyncio.sleep(1)
                assert rover.g.number() == number and rover.g.active() == b"STOP"
                await page.mouse.up()
                print("dead link", rover.stops[-1], "no restart OK")

            if case == "mode":
                await page.reload()
                await page.wait_for_selector("#policy[data-mode=sight]", timeout=3000)
                assert await page.is_checked("#sight")
                await press(page, "F", .5)
                assert events(t, "drive_pointer")[-1]["sight"] is True
                other = await context.new_page()          # same browser, new tab
                await other.goto(str(t.client.make_url("/")))
                await other.wait_for_selector("#policy[data-mode=video]", timeout=3000)
                assert not await other.is_checked("#sight")
                await other.close()
                await page.bring_to_front()
                # Host without a split session answers 204: nothing drivable, choice kept.
                await page.locator("button[data-action=F]").hover()
                await page.wait_for_selector("#pad[data-state=ready]")
                await page.mouse.down()
                await asyncio.sleep(.3)
                camera.clear()          # a dropped rover also clears its images
                await asyncio.sleep(.1)
                run, t.s.split_video = t.s.split_video, lambda: False
                t.s.frames.clear()
                await page.wait_for_selector("#policy[data-mode=none]", timeout=2000)
                await page.wait_for_function("!document.querySelector('#pad .held')")
                stopped = rover.g.number()
                assert await page.is_checked("#sight")
                t.s.split_video = run
                camera.set()
                await page.wait_for_selector("#policy[data-mode=sight]", timeout=3000)
                await asyncio.sleep(.5)
                assert rover.g.number() == stopped and rover.g.active() == b"STOP"
                await page.mouse.up()
                # A single-channel rover: the page shows the video mode really applied.
                t.s.split_video = lambda: False
                await page.wait_for_selector("#policy[data-mode=video]", timeout=3000)
                assert await page.is_disabled("#sight") and await page.is_checked("#sight")
                t.s.split_video = run
                await page.wait_for_selector("#policy[data-mode=sight]", timeout=3000)
                assert await page.is_enabled("#sight")
                # Unticking is confirmed too, and logged with the tab that did it.
                await page.uncheck("#sight")
                await page.wait_for_selector("#policy[data-mode=video]", timeout=2000)
                modes = events(t, "drive_mode")
                assert [m["why"] for m in modes] == ["load", "change", "restored", "load", "change"], modes
                assert all(m["tab"] for m in modes)
                # The server disagrees with the page: never drivable.
                t.s.page_id = "0" * 12
                await page.wait_for_selector("#pad[data-state=locked]", timeout=2000)
                assert "刷新" in await page.locator("#notice").text_content()
                assert await page.locator("#pad button:not(:disabled):not(#halt)").count() == 0
                print("mode confirmation, refresh, reconnect, expired page OK")
            await browser.close()
    finally:
        for task in tasks:
            task.cancel()
        await t.client.close()
        t.tmp.cleanup()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
