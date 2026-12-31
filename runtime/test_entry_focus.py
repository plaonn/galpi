"""The writing box of a branch the user goes into: taken where a key press writes, never where it raises a keyboard.
Synthetic data only, through real clicks, taps and keys in Chromium and WebKit.
Run: python -m unittest test_entry_focus
"""

import unittest

import test_mobile_nav
import test_ui
from test_ui import sync_playwright

# A touch screen beside a mouse: emulation has one or the other, so only this one answer is given by hand.
HYBRID = """(() => { const real = window.matchMedia.bind(window);
  window.matchMedia = (q) => q !== '(any-pointer: coarse)' ? real(q)
    : { matches: true, media: q, addEventListener() {}, removeEventListener() {} }; })()"""
WRITING = """() => { const a = document.activeElement;
  return a?.matches('#main form.composer textarea') ? a.getAttribute('data-key') : null; }"""


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class EntryFocus(test_ui.Page):
    names = {"elm"}
    engine = "chromium"
    open_page = test_mobile_nav.MobileNav.open_page
    live_chat = test_mobile_nav.MobileNav.live_chat
    seed_messages = test_mobile_nav.MobileNav.seed_messages

    def setUp(self):
        super().setUp()
        if self.engine == "webkit":
            self.browser = self.play.webkit.launch()
            self.addCleanup(self.browser.close)
        self.c.state()
        self.ids = self.grow("알파", "베타")
        self.a, self.b = self.ids["알파"], self.ids["베타"]
        self.words = self.seed_messages(self.a, "알파")

    def device(self, width, kind="pc", url=None):
        touch = kind == "touch"
        ctx = self.browser.new_context(viewport={"width": width, "height": 720}, has_touch=touch or kind == "hybrid",
                                       is_mobile=touch)
        if kind == "hybrid":
            # A context with a touch screen reports a finger; the mouse stays the main pointer only without one.
            ctx.close()
            ctx = self.browser.new_context(viewport={"width": width, "height": 720})
            ctx.add_init_script(HYBRID)
        page = self.open_page(width=width, height=720, url=self.url + (url or f"#chat/{self.ids[None]}"), context=ctx)
        self.live_chat(page)
        return page

    def row(self, page, chat):
        """The row of a branch in the list, opened first where the window is narrow."""
        if page.viewport_size["width"] <= 760:
            page.locator(".head .list-toggle").click()
        return page.locator(f'#sidebar .chat-row[href="#chat/{chat}"]')

    def arrived(self, page, chat):
        page.wait_for_function("(c) => location.hash === '#chat/' + c && drawnChatId === c", arg=chat)
        page.wait_for_timeout(150)
        return page.evaluate(WRITING)

    def test_a_mouse_or_a_key_takes_the_box_at_any_width(self):
        for width in (320, 390, 760, 900, 1280):
            for how in ("click", "enter"):
                with self.subTest(engine=self.engine, width=width, how=how):
                    page = self.device(width)
                    row = self.row(page, self.a)
                    if how == "click":
                        row.click()
                    else:
                        row.focus()
                        page.keyboard.press("Enter")
                    self.assertEqual(self.arrived(page, self.a), f"say/{self.a}")
                    page.context.close()

    def test_a_touch_screen_never_takes_the_box_folded_or_unfolded(self):
        for width in (320, 390, 760, 761, 900, 1280):
            with self.subTest(engine=self.engine, width=width):
                page = self.device(width, "touch")
                self.assertTrue(page.evaluate("matchMedia('(pointer: coarse)').matches"))
                if width <= 760:
                    page.locator(".head .list-toggle").tap()
                page.locator(f'#sidebar .chat-row[href="#chat/{self.a}"]').tap()
                self.assertIsNone(self.arrived(page, self.a))
                # a keyboard joined to a touch-first device changes nothing
                page.evaluate("(c) => { location.hash = 'chat/' + c }", self.ids[None])
                self.arrived(page, self.ids[None])
                if width <= 760:
                    page.locator(".head .list-toggle").tap()
                page.locator(f'#sidebar .chat-row[href="#chat/{self.a}"]').focus()
                page.keyboard.press("Enter")
                self.assertIsNone(self.arrived(page, self.a))
                page.context.close()

    def test_a_mouse_beside_a_touch_screen_takes_the_box_only_by_keyboard(self):
        for width in (390, 1280):
            with self.subTest(engine=self.engine, width=width):
                page = self.device(width, "hybrid")
                self.row(page, self.a).click()
                self.assertIsNone(self.arrived(page, self.a))
                self.row(page, self.b).focus()
                page.keyboard.press("Enter")
                self.assertEqual(self.arrived(page, self.b), f"say/{self.b}")
                page.context.close()

    def test_the_draft_the_place_in_the_talk_and_sending_stay(self):
        page = self.device(1280, url=f"#chat/{self.a}")
        box = page.locator("#main form.composer textarea")
        box.fill("쓰던 초안")
        page.locator("#main .scroll").evaluate("e => { e.scrollTop = 120; e.dispatchEvent(new Event('scroll')); }")
        page.wait_for_timeout(100)
        self.row(page, self.b).click()
        self.arrived(page, self.b)
        self.row(page, self.a).click()
        self.assertEqual(self.arrived(page, self.a), f"say/{self.a}")
        self.assertAlmostEqual(page.locator("#main .scroll").evaluate("e => e.scrollTop"), 120, delta=2)
        self.assertEqual(box.input_value(), "쓰던 초안")
        page.keyboard.type(" 이어서")
        self.assertEqual(box.input_value(), "쓰던 초안 이어서", "the caret is after what was written")
        # a syllable still being put together is not sent by its Enter
        box.evaluate("e => e.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', isComposing: true, bubbles: true}))")
        self.assertEqual(box.input_value(), "쓰던 초안 이어서")
        page.keyboard.press("Enter")
        page.wait_for_function("() => document.querySelector('#main form.composer textarea').value === ''")
        self.assertEqual(self.c.read(self.a)["waiting"][-1]["text"], "쓰던 초안 이어서")

    def test_reading_returning_and_refreshing_do_not_take_the_box(self):
        message = self.words[2]
        page = self.device(1280, url=f"#chat/{self.a}")
        self.assertIsNone(page.evaluate(WRITING), "an address opened directly")
        page.reload()
        self.live_chat(page)
        self.assertIsNone(page.evaluate(WRITING), "a reload")
        self.row(page, self.b).click()
        self.arrived(page, self.b)
        page.go_back()
        self.assertIsNone(self.arrived(page, self.a), "back")
        page.go_forward()
        self.assertIsNone(self.arrived(page, self.b), "forward")
        self.row(page, self.a).click()
        self.arrived(page, self.a)
        page.evaluate("document.activeElement.blur()")
        self.c.say(self.a, "뒤에서 온 말", cards=[])
        page.evaluate("refresh(true)")
        page.get_by_text("뒤에서 온 말").wait_for()
        self.assertIsNone(page.evaluate(WRITING), "a later redraw")
        self.row(page, self.a).click()
        self.assertIsNone(page.evaluate(WRITING), "the row of the branch already shown is no way in")
        page.evaluate("(h) => { const a = document.createElement('a'); a.href = h; a.id = 'to-word'; a.textContent = '그 말';"
                      " document.querySelector('#sidebar .brand-bar').append(a); }", f"#chat/{self.b}/{message}")
        page.locator("#to-word").click()
        page.wait_for_timeout(600)
        self.assertIsNone(page.evaluate(WRITING), "a link to one message is for reading it")

    def test_what_the_user_turns_to_before_the_box_arrives_keeps_the_keys(self):
        for what in ("pointer", "key", "dialog", "nothing"):
            with self.subTest(engine=self.engine, what=what):
                page = self.device(1280)
                held = []
                page.route(f"**/api/chats/{self.b}*", lambda route: held.append(route))
                self.row(page, self.b).click()
                for _ in range(100):
                    if held:
                        break
                    page.wait_for_timeout(50)
                self.assertTrue(held, "the conversation was asked for")
                if what == "pointer":
                    page.mouse.click(700, 10)
                elif what == "key":
                    page.keyboard.press("Tab")
                elif what == "dialog":
                    page.evaluate("dialog.showModal()")
                for route in held:
                    route.continue_()
                page.unroute(f"**/api/chats/{self.b}*")
                got = self.arrived(page, self.b)
                self.assertEqual(got, f"say/{self.b}" if what == "nothing" else None)
                page.context.close()

    def test_a_branch_made_by_hand_takes_the_box_on_a_pc(self):
        page = self.device(1280, url=f"#chat/{self.a}")
        page.locator(".message").last.hover()
        page.locator(".message").last.get_by_role("button", name="갈래로 이어가기").click()
        page.locator("dialog[open] [type=submit]").click()
        page.wait_for_function("(a) => location.hash.startsWith('#chat/') && location.hash !== '#chat/' + a", arg=self.a)
        chat = page.evaluate("location.hash.slice(6)")
        self.assertEqual(self.arrived(page, chat), f"say/{chat}")

    def test_a_new_draft_is_written_at_once_and_only_returning_to_it_waits_on_touch(self):
        for kind in ("pc", "touch"):
            for width in (390, 1280):
                with self.subTest(engine=self.engine, kind=kind, width=width):
                    page = self.device(width, kind, url=f"#chat/{self.a}")
                    press = (lambda s: page.locator(s).tap()) if kind == "touch" else (lambda s: page.locator(s).click())
                    if width <= 760:
                        press(".head .list-toggle")
                    page.locator(f'#sidebar [data-sprout="{self.a}"]').first.dispatch_event("click")
                    page.wait_for_function("location.hash.startsWith('#new/')")
                    self.assertEqual(page.evaluate(WRITING), f"new/{self.a}", "asked for by hand: written at once")
                    page.keyboard.type("첫 글")
                    page.go_back()
                    self.arrived(page, self.a)
                    page.go_forward()
                    page.wait_for_function("location.hash.startsWith('#new/')")
                    page.wait_for_timeout(200)
                    self.assertEqual(page.evaluate(WRITING), f"new/{self.a}" if kind == "pc" else None)
                    self.assertEqual(page.locator("#main form.composer textarea").input_value(), "첫 글")
                    page.context.close()


class EntryFocusWebKit(EntryFocus):
    engine = "webkit"


if __name__ == "__main__":
    unittest.main()
