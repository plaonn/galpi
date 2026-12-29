"""The list drawn from memory together with hidden assistants: the two came from separate lines of work.

What is held back from the list after a change, where the keyboard is after a redraw, a press on the line that
opens the hidden ones, and an unchanged answer that the server does not send again.
"""

import unittest
from unittest import mock

import test_instant_route as route
from test_ui import Page, sync_playwright
import web


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class HiddenAndInstant(Page):
    names = {"elm", "lark"}
    engines, open_ctx, HOLD = route.InstantRoute.engines, route.InstantRoute.open_ctx, route.InstantRoute.HOLD
    ELM = 'section.who[aria-label="elm"]:visible'
    HEAD = ".tucked-head:visible"

    def sprout_of_lark(self, up, name):  # Page.below answers as elm
        self.c.say(up, name)
        m = self.c.read(up)["waiting"][-1]["id"]
        self.c.reply("lark", up, [m], "", "noted")
        self.c.start("lark", message=m, title=name)

    def hide(self, page, button):
        page.locator('.who-more[aria-label="elm 더보기"]:visible').click()
        page.locator("#dialog button", has_text=button).click()

    def test_a_list_from_before_the_hiding_is_not_shown_again(self):
        self.c.say("H-1", "안녕")
        lark = next(c["id"] for c in self.c.state()["chats"] if c["who"] == "lark")
        for engine, browser in self.engines():
            with self.subTest(engine=engine):
                self.c.hide("elm", False)
                page, errors = self.open_ctx(browser, 390)
                page.goto(self.url + "#chats")
                page.locator(self.ELM).wait_for()
                page.evaluate(self.HOLD)
                self.hide(page, "숨기기")
                page.wait_for_function("() => window.__held.length > 0")  # accepted; what comes of it is still on the way
                page.evaluate(f"() => {{ location.hash = '#chat/{lark}'; }}")
                page.locator("main", has_text="불러오는 중").wait_for()
                page.evaluate("() => { location.hash = '#chats'; }")
                page.wait_for_timeout(150)
                self.assertEqual(page.locator(f"main {self.ELM}").count(), 0)
                page.evaluate("() => window.__let()")
                page.locator(self.HEAD).wait_for()
                self.assertEqual((page.locator(self.ELM).count(), errors), (0, []))

    def test_the_line_of_the_hidden_ones_keeps_the_keyboard_and_takes_a_press(self):
        self.c.say("H-1", "안녕")
        lark = next(c["id"] for c in self.c.state()["chats"] if c["who"] == "lark")
        for engine, browser in self.engines():
            for width in route.SIZES:
                with self.subTest(engine=engine, width=width):
                    self.c.hide("elm", False)
                    page, errors = self.open_ctx(browser, width)
                    page.goto(self.url + "#chats")
                    page.locator(self.ELM).wait_for()
                    self.hide(page, "숨기기")
                    head, shown = page.locator(self.HEAD), page.locator(self.ELM)
                    head.wait_for()
                    page.wait_for_function("() => !asking")
                    here = lambda: page.evaluate("() => document.activeElement.matches('[data-tucked]') && document.activeElement.checkVisibility()")

                    head.focus()
                    page.keyboard.press("Enter")
                    self.assertEqual((shown.count(), here()), (1, True))
                    name = f"새 갈래 {engine} {width}"
                    self.sprout_of_lark(lark, name)  # something new, so the list is drawn again under the keyboard
                    page.evaluate("refresh()")
                    page.locator(".chat-row:visible strong", has_text=name).wait_for()
                    self.assertEqual((shown.count(), here()), (1, True))

                    if width < 500:  # away and back: from memory, still unfolded, and the keyboard where it was
                        page.evaluate(f"() => {{ location.hash = '#chat/{lark}'; }}")
                        page.locator("main textarea").wait_for()
                        page.evaluate(self.HOLD)
                        page.evaluate("() => { location.hash = '#chats'; }")
                        shown.wait_for()
                        self.assertEqual((head.get_attribute("aria-expanded"), here()), ("true", True))
                        page.wait_for_function("() => window.__held.length > 0")
                        page.evaluate("() => window.__let()")
                        page.wait_for_function("() => !asking")
                    else:
                        page.evaluate(self.HOLD)

                    later = f"누르는 사이 {engine} {width}"
                    self.sprout_of_lark(lark, later)
                    page.evaluate("() => { refresh(); }")
                    page.wait_for_function("() => window.__held.length > 0")
                    at = head.bounding_box()
                    page.mouse.move(at["x"] + 40, at["y"] + at["height"] / 2)
                    page.mouse.down()
                    page.evaluate("() => window.__let()")
                    page.wait_for_timeout(80)
                    self.assertEqual(page.locator(".chat-row:visible strong", has_text=later).count(), 0)  # not under the finger
                    page.mouse.up()
                    shown.wait_for(state="detached")
                    page.locator(".chat-row:visible strong", has_text=later).wait_for()
                    self.assertEqual(head.get_attribute("aria-expanded"), "false")
                    self.assertEqual(errors, [])

    def test_an_unchanged_answer_is_not_sent_again_and_the_list_stands(self):
        self.c.say("H-1", "안녕")
        for engine, browser in self.engines():
            for width in route.SIZES:
                with self.subTest(engine=engine, width=width):
                    page, errors = self.open_ctx(browser, width)
                    page.goto(self.url + "#chats")
                    page.locator(self.ELM).wait_for()
                    page.wait_for_function("() => !asking")
                    page.evaluate("refresh()")
                    page.evaluate("() => { window.__row = document.querySelector('.chat-row'); }")
                    answered, real = [], web.answered
                    def seen(request, value, *more):  # what the server sends: a browser may show a 304 as the 200 it stands for
                        answered.append((request.url.path, real(request, value, *more)))
                        return answered[-1][1]
                    with mock.patch.object(web, "answered", seen):
                        page.evaluate("refresh()")
                        self.until(True, lambda: any(path == "/api/state" for path, _ in answered))
                        page.wait_for_function("() => !asking")
                    self.assertEqual({(a.status_code, len(a.body)) for _, a in answered}, {(304, 0)})
                    self.assertTrue(page.evaluate("() => window.__row.isConnected && !document.body.classList.contains('offline')"))
                    self.assertEqual(errors, [])


if __name__ == "__main__" and sync_playwright:
    unittest.main()
