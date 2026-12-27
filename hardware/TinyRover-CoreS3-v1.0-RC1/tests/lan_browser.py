"""Another device in a real browser: password, hold to drive, let go to stop. Loopback only.

The name rover.test is not a secure origin, as the page's real address at home is not either.
BROWSER_PYTHON names a Python with Playwright when this one has none, BROWSER_EXE another Chromium.
"""
import asyncio
import os
import sys

BROWSER = """
import os, sys
from playwright.sync_api import sync_playwright
url, word, shot = sys.argv[1:]
with sync_playwright() as p:
    b = p.chromium.launch(executable_path=os.environ.get('BROWSER_EXE') or None, args=['--host-resolver-rules=MAP rover.test 127.0.0.1'])
    page = b.new_page(viewport=dict(width=390, height=844), has_touch=True, is_mobile=True)
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    page.goto(url)
    page.fill('[name=password]', 'wrong word'); page.click('button')
    page.wait_for_selector('text=密码不对')
    page.fill('[name=password]', word); page.click('button')
    page.wait_for_selector('#pic:visible', timeout=5000)
    assert not page.evaluate('window.isSecureContext')
    page.check('#sight')
    page.wait_for_selector("#pad[data-state=ready]", timeout=5000)
    if shot: page.screenshot(path=shot, full_page=True)
    print('wide', page.evaluate('document.documentElement.scrollWidth'), flush=True)
    key = page.locator("#pad button[data-action=F]"); key.scroll_into_view_if_needed(); box = key.bounding_box()
    page.mouse.move(box['x'] + 20, box['y'] + 20); page.mouse.down()
    page.wait_for_timeout(700)
    print('held', key.get_attribute('class'), flush=True)
    page.mouse.up()
    page.wait_for_timeout(300)
    print('errors', errors, flush=True)
"""


async def main():
    import test_mac_controls as fixture
    import test_web_login as lan
    t = fixture.MacDrive()
    t.dual = True
    await t.asyncSetUp()
    c, _ = await lan.other_device(t)
    t.s.lan_host = f"rover.test:{c.port}"
    await t.s.login.set(lan.WORD)
    ops, jobs = [], []

    async def answer():
        while True:
            cmd = (await t.ws.receive_bytes())[32:].decode().split()
            if cmd[2] == "HB":
                await t.pad_ack(cmd)
            else:
                ops.append((cmd[2], cmd[5]))
                if cmd[2] == "HOLD":
                    await t.emit(type="ack", serial=int(cmd[1]), result="holding", seq=int(cmd[3]), rx_us=1)

    async def pictures():
        while True:
            await t.frame("STOP")
            await asyncio.sleep(.08)

    for job in (answer(), pictures(), t.s.watchdog()):
        jobs.append(asyncio.create_task(job))
    b = await asyncio.create_subprocess_exec(os.environ.get("BROWSER_PYTHON", sys.executable), "-c", BROWSER,
                                             f"http://{t.s.lan_host}/", lan.WORD, os.environ.get("SHOT", ""), stdout=-1)
    out, _ = await asyncio.wait_for(b.communicate(), 40)
    said = dict(x.split(" ", 1) for x in out.decode().strip().splitlines())
    for j in jobs:
        j.cancel()
    await c.close()
    await t.client.close()
    t.doCleanups()
    assert b.returncode == 0 and said["errors"] == "[]" and said["held"] == "held", said
    assert int(said["wide"]) <= 390, said
    names = [x[0] for x in ops]
    assert names.count("HOLD") > 8 and ("HOLD", "F") in ops and names[-1] == "REL", ops[-5:]
    print("lan browser ok,", names.count("HOLD"), "holds then REL")


asyncio.run(main())
