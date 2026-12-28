"""Opening or closing a fold in a conversation is not undone by the screen being drawn again. All that is written here is made up."""

import unittest

from test_ui import Page

SIZES = {"pc": ({"width": 1440, "height": 850}, {}), "phone": ({"width": 390, "height": 844}, {"has_touch": True, "is_mobile": True})}
# Where the reader is: how far from the bottom, where the fold's title stands, whether it is open and has the keyboard.
PLACE = """() => { const s = document.querySelector("#main .scroll"), d = s.querySelector(".decide details"), t = d.querySelector("summary");
  return { open: d.open, gap: Math.round(s.scrollHeight - s.clientHeight - s.scrollTop), title: Math.round(t.getBoundingClientRect().top), focused: document.activeElement === t }; }"""


class FoldPin(Page):
    def setUp(self):
        super().setUp()
        for i in range(20):
            self.c.say("H-1", f"앞선 말 {i} " * 6, cards=[])
        self.work = self.take("진행 중인 일")
        self.result("검수할 결과", "결과 본문 " * 60, judged=True)

    def open(self, size):
        viewport, more = SIZES[size]
        context = self.browser.new_context(viewport=viewport, **more)
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(8000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, []))
        page.goto(self.url + "#chat/H-1")
        page.locator("#main .decide summary").wait_for()
        # read a little upwards and come back to the very bottom: the screen now holds on to it
        page.evaluate("() => { document.querySelector('#main .scroll').scrollTop -= 200; }")
        page.wait_for_timeout(100)
        page.evaluate("() => { const s = document.querySelector('#main .scroll'); s.scrollTop = s.scrollHeight; }")
        page.wait_for_function("() => document.querySelector('#main .scroll')._pinned")
        return page

    def title(self, page):
        return page.locator("#main .decide summary").first

    def drawn_again(self, page):
        """A real write, so that the app itself draws the conversation anew; the clock's minute need not change."""
        page.evaluate("() => { document.querySelector('#main .decide').dataset.old = '1'; }")
        self.s.note("elm", self.work, "지어낸 진행 기록")
        page.wait_for_function("() => !document.querySelector('#main .decide[data-old]')")

    def press(self, page, size):
        title = self.title(page)
        title.tap() if size == "phone" else title.click()
        page.wait_for_timeout(150)
        return page.evaluate(PLACE)

    def test_an_open_fold_stays_where_it_is_and_closing_it_holds_the_bottom_again(self):
        for size in SIZES:
            with self.subTest(size=size):
                page = self.open(size)
                opened = self.press(page, size)  # a finger on the phone
                self.assertTrue(opened["open"])
                self.assertGreater(opened["gap"], 4)
                self.drawn_again(page)
                after = page.evaluate(PLACE)
                self.assertEqual((after["open"], after["gap"], after["title"]), (True, opened["gap"], opened["title"]))
                closed = self.press(page, size)
                self.assertEqual((closed["open"], closed["gap"]), (False, 0))
                self.drawn_again(page)
                self.assertEqual(page.evaluate(PLACE)["gap"], 0)
                self.c.say("H-1", f"닫은 뒤에 온 말 {size}", cards=[])
                page.locator("#main .bubble", has_text=f"닫은 뒤에 온 말 {size}").wait_for()
                self.assertEqual(page.evaluate(PLACE)["gap"], 0)

    def test_a_new_message_does_not_pull_away_from_an_open_fold(self):
        for size in SIZES:
            with self.subTest(size=size):
                page = self.open(size)
                opened = self.press(page, size)
                self.c.say("H-1", f"펴 둔 사이에 온 말 {size}", cards=[])
                page.locator("#main .bubble", has_text=f"펴 둔 사이에 온 말 {size}").wait_for()
                self.assertGreaterEqual(page.evaluate(PLACE)["gap"], opened["gap"])

    def test_the_keyboard_stays_on_the_title_through_a_redraw(self):
        for size in SIZES:
            with self.subTest(size=size):
                page = self.open(size)
                self.title(page).focus()
                page.keyboard.press("Enter")
                page.wait_for_timeout(150)
                opened = page.evaluate(PLACE)
                self.assertEqual((opened["open"], opened["focused"]), (True, True))
                self.drawn_again(page)
                after = page.evaluate(PLACE)
                self.assertEqual((after["focused"], after["title"]), (True, opened["title"]))
                page.keyboard.press("Enter")
                page.wait_for_timeout(150)
                self.assertEqual(page.evaluate(PLACE)["open"], False)

    def test_read_in_the_middle_it_stays_in_the_middle(self):
        for size in SIZES:
            with self.subTest(size=size):
                page = self.open(size)
                self.press(page, size)
                page.evaluate("() => { document.querySelector('#main .scroll').scrollTop -= 150; }")
                page.wait_for_timeout(100)
                before = page.evaluate(PLACE)
                self.drawn_again(page)
                after = page.evaluate(PLACE)
                self.assertEqual((after["open"], after["title"]), (True, before["title"]))


if __name__ == "__main__":
    unittest.main()
