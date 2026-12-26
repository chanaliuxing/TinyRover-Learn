"""Exercise the Mac controls against a local simulated station only."""

import asyncio
import json
import os
from playwright.async_api import async_playwright
from test_mac_controls import MacDrive


async def main():
    t = MacDrive()
    t.dual = os.environ.get("TEST_SPLIT") == "1"
    await t.asyncSetUp()
    assert t.client.port not in (18788, 8765, 8787)

    jitter = False
    late = False
    normal = t.s.timing
    t.s.timing = lambda m, now: (dict(fresh="expired", age_upper_ns=late)
                                 if late else normal(m, now))
    stalls = asyncio.Queue()
    async def stream():
        while True:
            await t.frame("STOP")
            if not stalls.empty():
                delay, event = stalls.get_nowait()
                event.set()
                await asyncio.sleep(delay)
            elif jitter:
                # Reproduce delayed RGB frames and one isolated late arrival.
                f = t.s.frames[-1]
                f["age_upper_ns"] = 210_000_000
                if t.seq % 12 == 0:
                    f.update(fresh="expired", age_upper_ns=310_000_000)
                await asyncio.sleep(0.095)
            else:
                await asyncio.sleep(0.05)

    mute = False
    async def drain():
        while True:
            raw = await t.ws.receive_bytes(timeout=2)
            cmd = raw[32:].decode().split()
            if cmd[2] == "HB" and t.dual and not mute:
                await t.pad_ack(cmd)
            if cmd[2] != "HB":
                seen.append(cmd)
                received.append(asyncio.get_running_loop().time())
                if cmd[2] == "HOLD" and not mute:
                    await t.emit(type="ack", serial=int(cmd[1]), seq=int(cmd[3]),
                                 result="holding", id=3)

    received = []
    seen = []
    tasks = [asyncio.create_task(f()) for f in (stream, drain, t.s.watchdog)]
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True,
                executable_path=os.environ.get("PLAYWRIGHT_EXECUTABLE_PATH"),
            )
            page = await browser.new_page(viewport=dict(width=1280, height=800))
            page.on("pageerror", lambda e: print(str(e)[:100]))
            await page.goto(str(t.client.make_url("/")))
            await page.wait_for_selector(
                "#pad button:not(:disabled):not(#halt)", timeout=3000
            )
            await page.wait_for_function("document.getElementById('front').textContent==='800 mm'",timeout=2000)
            assert await page.locator('#rear').text_content()=='800 mm'
            assert await page.locator('#imu').text_content()=='在线'
            await page.locator("#recbtn").click()
            await page.wait_for_selector("#recbtn.live", timeout=2000)
            await asyncio.sleep(2.0)
            await page.locator("#recbtn").click()
            await page.wait_for_selector("#outcome a", timeout=3000)
            review = await browser.new_page()
            await review.goto(
                str(
                    t.client.make_url(
                        await page.locator("#outcome a").get_attribute("href")
                    )
                )
            )
            await review.wait_for_function(
                "document.querySelector('#im').naturalWidth===320", timeout=3000
            )
            await review.locator("#play").click()
            await review.wait_for_function(
                "Number(document.querySelector('#seek').value)>0", timeout=3000
            )
            await review.close()
            await page.bring_to_front()
            assert seen == []
            if t.dual:
                # Real R/L starts during 346/502 ms gaps in signed feedback.
                for a, before, after, keep in [("R", .182, .164, True),
                                               ("L", .150, .352, True),
                                               ("L", .150, .352, False),
                                               ("R", .182, .650, False)]:
                    await page.locator(f"button[data-action={a}]").hover()
                    prev = t.s.last_rx
                    async with asyncio.timeout(1):
                        while t.s.last_rx == prev:
                            await asyncio.sleep(.001)
                    mute = True
                    await asyncio.sleep(before)
                    await page.mouse.down()
                    if not keep and after < .5:
                        await asyncio.sleep(.08)
                        await page.mouse.up()
                        await asyncio.sleep(after-.08)
                    else:
                        await asyncio.sleep(after)
                    assert not seen, ("premature start", a, [c[2] for c in seen])
                    mute = False
                    await asyncio.sleep(.45)
                    await page.mouse.up()
                    await asyncio.sleep(.1)
                    if keep:
                        assert len(seen)>=4 and seen[-1][2]=="REL"
                        assert all(c[2]=="HOLD" and c[5]==a for c in seen[:-1])
                    else:
                        assert not seen
                    print("control gap", a, before, after, keep, "OK")
                    seen.clear()
                await page.locator("button[data-action=R]").hover()
                await page.mouse.down()
                await asyncio.sleep(.2)
                assert seen and seen[-1][2]=="HOLD"
                mute = True
                await asyncio.sleep(.4)
                assert seen[-1][2]=="REL"
                stopped = len(seen)
                mute = False
                await asyncio.sleep(.35)
                await page.mouse.up()
                await asyncio.sleep(.1)
                assert len(seen)==stopped
                print("control loss stops once, never restarts OK")
                seen.clear()
            # A late frame at pointer-down cannot trigger a queued movement.
            await page.locator("button[data-action=F]").hover()
            if t.dual:
                late = 314_000_000
                await asyncio.sleep(.12)
                await page.locator("button[data-action=BL]").hover()
                await page.mouse.down()
                await asyncio.sleep(.25)
                await page.mouse.up()
                await asyncio.sleep(.08)
                assert len(seen)>=4 and seen[0][5]=="BL" and seen[-1][2]=="REL"
                print("314 ms BL direct hold OK")
                seen.clear()
                late = False
                await page.locator("button[data-action=F]").hover()
            for outcome in ("release", "timeout", "held"):
                late = 600_000_000 if t.dual else 310_000_000
                await page.wait_for_selector("#pad[data-state=waiting]", timeout=2000)
                await page.mouse.down()
                assert await page.locator("#pad button.pending").count() == 1
                if outcome == "release":
                    await page.mouse.up()
                if outcome == "timeout":
                    await asyncio.sleep(0.18)
                late = False
                await asyncio.sleep(0.14)
                if outcome != "release":
                    await page.mouse.up()
                await asyncio.sleep(0.1)
                if outcome == "held":
                    assert seen and seen[0][2] == "HOLD" and seen[-1][2] == "REL"
                else:
                    assert not seen
                print("late frame", outcome, "OK")
                seen.clear()
            limit = 1.0 if t.dual else 0.5
            for delay in ((0.326, 0.63, 1.15) if t.dual else (0.326, 0.63)):
                seen.clear()
                await page.locator("button[data-action=L]").hover()
                await page.mouse.down()
                await asyncio.sleep(0.15)
                started = asyncio.Event()
                await stalls.put((delay, started))
                await asyncio.wait_for(started.wait(), 1)
                await asyncio.sleep(delay + 0.12)
                assert seen and (seen[-1][2] == ("HOLD" if delay < limit else "REL"))
                await page.mouse.up()
                await asyncio.sleep(0.1)
                assert seen[-1][2] == "REL" and sum(c[2]=="REL" for c in seen) == 1
                print("RGB stall", delay, "OK")
            if t.dual:
                seen.clear()
                await page.locator("button[data-action=F]").hover()
                await page.mouse.down()
                await asyncio.sleep(.12)
                started = asyncio.Event()
                await stalls.put((.8, started))
                await asyncio.wait_for(started.wait(),1)
                frozen = t.seq
                await asyncio.sleep(.55)
                assert seen[-1][2] == "HOLD"
                await page.mouse.up()
                await asyncio.sleep(.1)
                assert seen[-1][2] == "REL" and frozen == t.seq
                print("release before next JPEG OK")
                await asyncio.sleep(.3)
                assert not await page.is_checked("#sight")
                await page.check("#sight")
                await page.wait_for_selector("#pad[data-state=ready]")
                await page.locator("button[data-action=B]").hover()
                started = asyncio.Event()
                await stalls.put((1.264, started))
                await asyncio.wait_for(started.wait(), 1)
                t.s.frames[-1]["age_upper_ns"] = 148_000_000
                await asyncio.sleep(.080)
                seen.clear()
                received.clear()
                await page.mouse.down()
                await asyncio.sleep(1.05)
                assert "视频中断" in await page.locator("#record").text_content()
                assert seen and seen[-1][2]=="HOLD"
                await asyncio.sleep(28.95)
                assert all(c[2]=="HOLD" and c[5]=="B" for c in seen)
                up = asyncio.get_running_loop().time()
                await page.mouse.up()
                await asyncio.sleep(.12)
                assert seen[-1][2]=="REL" and received[-1]-up < .12
                gap = max(b-a for a,b in zip(received, received[1:]))
                assert gap < .2 and received[-1]-received[0] > 29.8
                print("sight 30s B, JPEG gap 1264ms, max renewal ms, release ms",
                      round(gap*1000), round((received[-1]-up)*1000))
                seen.clear()
                await page.mouse.down()
                await asyncio.sleep(.25)
                assert seen and seen[-1][2]=="HOLD"
                mute = True
                await asyncio.sleep(.42)
                assert seen[-1][2]=="REL"
                stopped = len(seen)
                mute = False
                await asyncio.sleep(.35)
                await page.mouse.up()
                assert stopped == len(seen)
                print("sight control loss and no restart OK")
            for a in ["F", "B", "L", "R", "FL", "FR", "BL", "BR"]:
                seen.clear()
                target = page.locator(f"button[data-action={a}]")
                await target.hover()
                await page.mouse.down()
                jitter = True
                await asyncio.sleep(5.0 if a == "L" else 2.0)
                jitter = False
                if a == "R":
                    await page.mouse.move(1, 1)
                await page.mouse.up()
                await asyncio.sleep(0.09)
                print(a, len(seen), [c[2] for c in seen][-2:])
                assert (
                    len(seen) >= (75 if a == "L" else 30)
                    and all(c[2] == "HOLD" and c[5] == a for c in seen[:-1])
                    and seen[-1][2] == "REL"
                )
            await page.keyboard.press("Space")
            await asyncio.sleep(0.06)
            assert seen[-1][2] == "STOP"
            await page.set_viewport_size(dict(width=390, height=844))
            assert await page.evaluate(
                "document.documentElement.scrollWidth<=innerWidth"
            )
            events = [json.loads(line) for line in (t.s.run.d / "events.jsonl").read_text().splitlines()]
            reasons = {e["why"] for e in events if e["type"]=="drive_pointer"}
            assert {"pointerdown", "pointerup", "outside", "space", "start_timeout"} <= reasons, reasons
            assert any(e["type"]=="drive_feedback" for e in events)
            print("pointer evidence OK")
            await browser.close()
    finally:
        for task in tasks:
            task.cancel()
        await t.client.close()
        t.tmp.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
