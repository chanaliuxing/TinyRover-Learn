"""Playwright child process for test_teaching. Temporary loopback station only."""
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright
import sys
import os

url = urlparse(sys.argv[1])
assert url.hostname == '127.0.0.1' and url.port not in (18788, 8787, 8765)
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True, executable_path=os.getenv('PLAYWRIGHT_EXECUTABLE_PATH'))
    page = browser.new_page(viewport=dict(width=1250, height=1150))
    page.set_default_timeout(5000)
    page.goto(url.geturl())
    page.locator('#scene').select_option('mat')
    page.locator('#place').select_option('B')
    page.locator('#floorCheck').check()
    # Floor confirmation alone enables the button. Wait for the actual
    # control channel to be ready before the only request to start teaching.
    page.locator('#pad[data-state="ready"]').wait_for()
    with page.expect_response(lambda r: '/bench?' in r.url and 'op=demo' in r.url) as demo:
        page.locator('#teachStart').click()
    response = demo.value
    assert response.status == 202, (response.status, response.headers.get('x-refused'))
    page.get_by_text('正在记录示范').wait_for()
    page.wait_for_timeout(150)
    page.locator('button[data-action=F]:enabled').hover()
    page.mouse.down()
    page.wait_for_timeout(350)
    page.mouse.up()
    page.wait_for_timeout(200)
    page.locator('#teachEnd').click()
    page.get_by_text('未确认场地').wait_for()
    browser.close()
