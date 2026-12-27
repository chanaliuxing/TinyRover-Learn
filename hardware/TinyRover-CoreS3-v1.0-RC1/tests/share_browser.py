"""Set the password in a real browser, also in a page left open across a restart. Loopback only.

BROWSER_PYTHON and BROWSER_EXE as in lan_browser.py.
"""
import asyncio
import os
import sys

BROWSER = """
import os, sys
from playwright.sync_api import sync_playwright
url, bump = sys.argv[1:]
with sync_playwright() as p:
    b = p.chromium.launch(executable_path=os.environ.get('BROWSER_EXE') or None)
    for stale in (0, 1):
        page = b.new_page(viewport=dict(width=1200, height=800))
        page.on('pageerror', lambda e: print('pageerror', e, flush=True))
        page.on('console', lambda m: print('console', m.type, m.text[:200], flush=True))
        page.on('crash', lambda: print('CRASH', flush=True))
        page.on('framenavigated', lambda f: print('navigated', f.url, flush=True))
        page.on('response', lambda r: r.request.method == 'POST' and print('POST', r.url.split('?')[0], r.status, flush=True))
        page.goto(url); page.wait_for_timeout(700)
        if stale:
            page.request.get(url + 'bump'); page.wait_for_timeout(1500)
        print('--- stale', stale, 'open', flush=True)
        page.click('summary:has-text(\"其他设备访问\")'); page.wait_for_timeout(500)
        print('box visible', page.is_visible('#newPassword'), flush=True)
        try:
            page.click('#newPassword', timeout=2000)
            for c in '123456':
                page.keyboard.press(c); page.wait_for_timeout(120)
            print('typed', repr(page.input_value('#newPassword', timeout=1000)), 'visible', page.is_visible('#newPassword'), flush=True)
            page.click('#share button', timeout=2000); page.wait_for_timeout(900)
            print('note', page.inner_text('#shareNote'), flush=True)
        except Exception as e: print('FAILED', str(e)[:300], flush=True)
        page.close()
"""
async def main():
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    import test_mac_controls as fixture, test_web_login as lan
    from pathlib import Path
    t = fixture.MacDrive(); t.dual = True
    await t.asyncSetUp()
    c, _ = await lan.other_device(t)
    app = web.Application()
    async def bump(r): new = 'restarted'; t.s.page = t.s.page.replace(t.s.page_id, new); t.s.page_id = new; return web.Response()
    app.router.add_get('/bump', bump); app.router.add_get('/{path:.*}', t.s.dashboard)
    app.router.add_post('/bench', t.s.dashboard); app.router.add_post('/share', t.s.share)
    here = TestClient(TestServer(app)); await here.start_server(); t.s.preview = here.port
    async def answer():
        while True:
            cmd = (await t.ws.receive_bytes())[32:].decode().split()
            if cmd[2] == 'HB': await t.pad_ack(cmd)
            else: print('car got', cmd[2])
    async def pics():
        while True: await t.frame('STOP'); await asyncio.sleep(.08)
    jobs = [asyncio.create_task(x) for x in (answer(), pics(), t.s.watchdog())]
    b = await asyncio.create_subprocess_exec(os.environ.get('BROWSER_PYTHON', sys.executable), '-c', BROWSER, f'http://127.0.0.1:{here.port}/', '', stdout=-1)
    out, _ = await asyncio.wait_for(b.communicate(), 45); out = out.decode()
    assert b.returncode == 0 and out.count('note 设好了') == 2 and 'FAILED' not in out and 'pageerror' not in out, out
    assert out.count('navigated') == 3, out         # the outdated page reloads once, before anybody types
    assert t.s.login.ready
    print('share browser ok')
    for j in jobs: j.cancel()
    await here.close(); await c.close(); await t.client.close(); t.doCleanups()
asyncio.run(main())
