"""Chromium against authenticated host + real Gate, isolated test ports only."""
import asyncio
import os
import unittest
from playwright.async_api import async_playwright
import test_roam_console as console


class Web(console.RoamConsole):
    async def test_operator(self):
        t = self
        t.looks = False
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(executable_path=os.getenv("PLAYWRIGHT_EXECUTABLE_PATH"))
            page = await browser.new_page(viewport=dict(width=1250, height=1050))
            page.set_default_timeout(4000)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            await page.goto(str(t.client.make_url("/")))
            await page.wait_for_selector("#roamBox:not([hidden])")
            assert await page.locator("#route option").count() == 9
            await page.select_option("#route", "FL")
            assert await page.is_disabled("#fieldRun")
            await page.check("#areaClear")
            await page.click("#roam")
            await page.wait_for_selector('#roam[data-on="1"]')
            await page.keyboard.press("Space")
            await asyncio.sleep(.35)
            self.assertEqual(t.rover.g.roam_why(), b"stop")
            self.assertTrue(await asyncio.to_thread(t.s.capture.wait, 4))
            await page.locator("#runReport").filter(has_text="已保存").wait_for()
            self.assertIn("已收到停车回执", await page.locator("#runReport").inner_text())
            # STOP changes arm. The fixture's only earlier picture is no
            # longer eligible, even though the first recording has closed.
            self.assertNotEqual(t.s.frames[-1]["arm"], t.rover.g.arm())
            self.assertEqual(t.s.roam_refused(console.fixture.station.clock()), "no_picture")
            t.seq += 1
            now = t.rover.ms()
            await t.emit(t.jpeg, type="frame", seq=t.seq, arm=t.rover.g.arm(),
                         capture_us=now*1000, ms=now, mode="WEB_BENCH", active="STOP",
                         imu_ok=1, hit=0, tilt=0, vbus=0, **t.ranges)
            await page.wait_for_selector("#route:enabled")
            await page.select_option("#route", "10")
            await page.check("#areaClear")
            await page.wait_for_selector("#roam:enabled")
            # Hide immediately after the click, before /pad has observed the run.
            await page.evaluate("""() => {
              document.getElementById('roam').click();
              Object.defineProperty(document, 'hidden', {value:true,configurable:true});
              document.dispatchEvent(new Event('visibilitychange'));
            }""")
            await asyncio.sleep(1.2)
            self.assertGreaterEqual(t.rover.ops["STOP"], 2)
            self.assertNotEqual(t.mode(), "ROAM")
            self.assertEqual(t.rover.g.active(), b"STOP")
            self.assertEqual(errors, [])
            await browser.close()


if __name__ == "__main__":
    unittest.main(defaultTest="Web.test_operator")
