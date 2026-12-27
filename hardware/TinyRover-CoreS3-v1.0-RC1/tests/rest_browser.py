"""In a real browser: a page left alone shows that the rover rests, and one click or key wakes it. Loopback only.

BROWSER_PYTHON names a Python with Playwright when this one has none, BROWSER_EXE another Chromium.
"""
import asyncio
import os
import sys

BROWSER = """
import os, sys
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    page = p.chromium.launch(executable_path=os.environ.get('BROWSER_EXE') or None).new_page()
    page.goto(sys.argv[1])
    for act in (lambda: page.click('#wake'), lambda: page.keyboard.press('a'), lambda: page.mouse.click(5, 5)):
        page.wait_for_selector('#pic:visible', timeout=5000)
        page.wait_for_selector('#wake', state='hidden', timeout=5000)
        print('awake', flush=True); sys.stdin.readline()
        page.wait_for_selector("#wake:visible:has-text('点这里叫醒')", timeout=5000)
        print('rests', flush=True); sys.stdin.readline()
        act()
        print('acted', flush=True)
    page.wait_for_selector('#pic:visible', timeout=5000)
    print('end', flush=True)
"""


async def main():
    import test_mac_controls as fixture
    from mac_preview import REST_NS
    t = fixture.MacDrive()
    t.dual = True
    await t.asyncSetUp()
    assert t.client.port not in (18788, 8765, 8787)
    rover = dict(rest=0, asked=0)

    async def answer():
        while True:
            cmd = (await t.ws.receive_bytes())[32:].decode().split()
            if cmd[2] == "HB":
                rover["asked"] = int(cmd[4]) & 0xffff
                rover["rest"] = int(rover["asked"] == 65535)
                await t.pad_ack(cmd, rest=rover["rest"], locked=rover["rest"])

    async def pictures():
        while True:
            if not rover["rest"]:
                await t.frame("STOP")
            await asyncio.sleep(.08)

    jobs = [asyncio.create_task(j) for j in (answer(), pictures())]
    b = await asyncio.create_subprocess_exec(os.environ.get("BROWSER_PYTHON", sys.executable), "-c", BROWSER,
                                             str(t.client.make_url("/")), stdin=-1, stdout=-1)

    async def says(word):
        got = (await asyncio.wait_for(b.stdout.readline(), 15)).decode().strip()
        assert got == word, (got, word)

    for _ in range(3):
        await says("awake")
        t.s.used_at = fixture.station.clock() - REST_NS
        b.stdin.write(b"\n")
        await says("rests")
        await asyncio.sleep(1.5)
        assert rover["asked"] == 65535, rover           # looking alone does not wake it
        b.stdin.write(b"\n")
        await says("acted")
        for _ in range(100):
            if rover["asked"] != 65535:
                break
            await asyncio.sleep(.01)
        else:
            raise AssertionError("still resting a second later")
    await says("end")
    for j in jobs:
        j.cancel()
    await t.client.close()
    t.doCleanups()
    print("rest browser ok")


asyncio.run(main())
