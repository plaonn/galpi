"""The screen is as high as the page and never scrolls as a whole, also where the browser says dvh is taller than what it shows.
Chromium only: the difference is made with its own emulation, which is not a real device. All names are made up."""

import unittest

from test_ui import Page

WIDTHS = ((360, 800), (707, 800), (760, 800), (761, 800), (841, 673), (884, 800), (1280, 800))
# How high the page and the window are, how far the page itself can be scrolled, and where each part that is shown ends.
BOXES = """() => { const page = document.documentElement; scrollTo(0, 9999); const moved = scrollY; scrollTo(0, 0);
  const ends = [...document.querySelectorAll("#sidebar, main, #panel, main .foot")].filter((e) => e.checkVisibility()).map((e) => Math.round(e.getBoundingClientRect().bottom));
  return { page: page.clientHeight, window: innerHeight, over: page.scrollHeight - page.clientHeight, moved, ends: [...new Set(ends)] }; }"""


class ScreenHeight(Page):
    def setUp(self):
        super().setUp()
        for i in range(25):
            self.c.say("H-1", f"말 {i} " * 8, cards=[])

    def open(self, width, height, to, difference=0, **more):
        context = self.browser.new_context(viewport={"width": width, "height": height}, has_touch=True, **more)
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(8000)
        page.goto(self.url + to)
        page.locator("main .head:visible, .chat-row:visible").first.wait_for()
        cdp = context.new_cdp_session(page)
        if difference:  # it takes hold at the next change of size
            cdp.send("Emulation.setSmallViewportHeightDifferenceOverride", {"difference": difference})
            self.resize(page, width, height)
        return page, cdp

    def resize(self, page, width, height):
        page.set_viewport_size({"width": width, "height": height + 1})
        page.set_viewport_size({"width": width, "height": height})
        page.wait_for_timeout(150)

    def fits(self, page, height):
        self.assertEqual(page.evaluate(BOXES), {"page": height, "window": height, "over": 0, "moved": 0, "ends": [height]})

    def test_a_taller_dvh_does_not_make_the_page_taller(self):
        for width, height in WIDTHS:
            for to in ("#chats", "#chat/H-1"):
                with self.subTest(width=width, to=to):
                    page, _ = self.open(width, height, to, difference=48)
                    self.assertEqual(page.evaluate("() => { const d = document.body.appendChild(document.createElement('div')); d.style.cssText = 'position:fixed;height:100dvh';"
                                                   " const h = d.offsetHeight; d.remove(); return h; }"), height + 48)  # the case is really there
                    self.fits(page, height)
                    if to != "#chats":  # what is long scrolls inside, as before
                        self.assertGreater(page.locator("main .scroll").evaluate("(e) => e.scrollHeight - e.clientHeight"), 0)

    def test_it_follows_the_window_through_folding_turning_and_a_keyboard(self):
        page, cdp = self.open(360, 780, "#chat/H-1", difference=48)
        page.locator(".composer textarea").focus()
        for width, height in ((884, 800), (800, 884), (841, 400), (360, 420), (360, 780), (1280, 800)):
            with self.subTest(width=width, height=height):
                self.resize(page, width, height)
                self.fits(page, height)
        cdp.send("Emulation.setPageScaleFactor", {"pageScaleFactor": 2})  # zoomed in by the fingers: less is seen, the screen is not made anew
        page.wait_for_timeout(150)
        self.assertEqual((page.evaluate("Math.round(visualViewport.height)"), page.evaluate("Math.round(document.body.getBoundingClientRect().height)")), (400, 800))


if __name__ == "__main__":
    unittest.main()
