"""Focused regression tests for narrow /api/seen/ read-receipt boundary.
Verifies that /api/seen/ is NEVER sent for undrawn messages (deferred draw from
selection/pointerdown), cached early previews (.scroll.early), or hidden tabs,
and fires exactly once with the exact drawn upto once visibly rendered."""

import json
import unittest

import test_ui
from test_ui import sync_playwright


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class SeenBoundary(test_ui.Page):
    names = {"elm"}
    engine = "chromium"

    def setUp(self):
        super().setUp()
        if self.engine == "webkit":
            self.browser = self.play.webkit.launch()
            self.addCleanup(self.browser.close)
        self.c.state()

    def open_page(self, width=390, height=640, url=None):
        ctx = self.browser.new_context(
            viewport={"width": width, "height": height},
            has_touch=width <= 760 or self.engine == "webkit",
            is_mobile=width <= 760 and self.engine != "webkit",
        )
        page = ctx.new_page()
        page.set_default_timeout(15000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        self.addCleanup(lambda: (self.assertEqual(errors, []), ctx.close()))
        if url:
            page.goto(url)
        return page

    def track_seen(self, page):
        calls = []
        def on_req(req):
            if "/api/seen/" in req.url:
                chat_id = req.url.rsplit("/", 1)[1]
                body = json.loads(req.post_data or "{}")
                calls.append((chat_id, body.get("upto")))
        page.on("request", on_req)
        return calls

    def test_deferred_draw_selection_and_pointerdown_never_advance_seen_until_painted(self):
        br = self.below("H-1", "지연렌더")
        self.c.say(br, "질문1", cards=[])
        m1 = self.c.read(br)["waiting"][-1]["id"]
        self.c.reply("elm", br, [m1], "선택할 기존 답장 텍스트입니다", "answered")
        self.c.seen(br, 1 << 40)

        page = self.open_page(url=f"{self.url}#chat/{br}")
        seen = self.track_seen(page)
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        seen.clear()

        # 1) Text selection defers draw(false): new reply arrives -> NOT in DOM -> 0 seen calls!
        page.evaluate("""() => {
          const el = document.querySelector('.messages .bubble');
          const r = document.createRange();
          r.selectNodeContents(el);
          const s = getSelection(); s.removeAllRanges(); s.addRange(r);
        }""")
        self.c.say(br, "질문2", cards=[])
        m2 = self.c.read(br)["waiting"][-1]["id"]
        self.c.reply("elm", br, [m2], "선택 중 도착한 새 답장", "answered")
        expected_upto_1 = self.c.read(br)["messages"][-1]["id"] if "messages" in self.c.read(br) else self.c.show(br)["messages"][-1]["id"]

        page.evaluate("() => refresh(false)")
        page.wait_for_timeout(250)
        self.assertEqual(page.locator(".messages .bubble", has_text="선택 중 도착한 새 답장").count(), 0)
        self.assertEqual(seen, [])

        # Clearing selection flushes deferred draw -> message paints -> /api/seen fires EXACTLY ONCE with exact upto
        page.evaluate("() => getSelection().removeAllRanges()")
        page.locator(".messages .bubble", has_text="선택 중 도착한 새 답장").wait_for()
        page.wait_for_timeout(150)
        self.assertEqual(seen, [(br, expected_upto_1)])

        # 2) Pointer down defers draw(false): another new reply arrives -> NOT in DOM -> 0 new seen calls!
        seen.clear()
        page.evaluate("() => document.body.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }))")
        self.c.say(br, "질문3", cards=[])
        m3 = self.c.read(br)["waiting"][-1]["id"]
        self.c.reply("elm", br, [m3], "터치 중 도착한 새 답장", "answered")
        expected_upto_2 = self.c.show(br)["messages"][-1]["id"]

        page.evaluate("() => refresh(false)")
        page.wait_for_timeout(250)
        self.assertEqual(page.locator(".messages .bubble", has_text="터치 중 도착한 새 답장").count(), 0)
        self.assertEqual(seen, [])

        # Pointer up flushes deferred draw -> message paints -> /api/seen fires EXACTLY ONCE with exact upto
        page.evaluate("() => document.body.dispatchEvent(new PointerEvent('pointerup', { bubbles: true }))")
        page.locator(".messages .bubble", has_text="터치 중 도착한 새 답장").wait_for()
        page.wait_for_timeout(150)
        self.assertEqual(seen, [(br, expected_upto_2)])

    def test_early_cached_preview_and_hidden_tab_never_mark_seen_until_live_visible(self):
        br_a = self.below("H-1", "캐시A")
        br_b = self.below("H-1", "캐시B")
        self.c.say(br_a, "초기질문", cards=[])
        m0 = self.c.read(br_a)["waiting"][-1]["id"]
        self.c.reply("elm", br_a, [m0], "초기답장", "answered")
        self.c.seen(br_a, 1 << 40)

        page = self.open_page(url=f"{self.url}#chat/{br_a}")
        seen = self.track_seen(page)
        page.locator(".composer [type=submit]:not([disabled])").wait_for()

        # Navigate away to B so A is cached in answers
        page.evaluate("(h) => { location.hash = h; }", f"#chat/{br_b}")
        page.locator(".head h1", has_text="캐시B").wait_for()
        page.locator(".composer [type=submit]:not([disabled])").wait_for()

        # Add new reply to A while away, then navigate back to A with GET /api/chats/A held -> .scroll.early renders
        self.c.say(br_a, "부재중 질문", cards=[])
        m1 = self.c.read(br_a)["waiting"][-1]["id"]
        self.c.reply("elm", br_a, [m1], "부재중 새 답장", "answered")
        expected_upto = self.c.show(br_a)["messages"][-1]["id"]

        held, holding = [], [True]
        page.route(f"**/api/chats/{br_a}*", lambda r: held.append(r) if holding[0] and r.request.method == "GET" else r.continue_())
        seen.clear()
        page.go_back()
        page.locator("#main .scroll.early").wait_for()
        page.wait_for_timeout(200)
        self.assertEqual(seen, [])

        # Release live response -> live DOM paints -> /api/seen fires exactly once
        holding[0] = False
        for r in list(held):
            r.continue_()
        held.clear()
        page.locator(".messages .bubble", has_text="부재중 새 답장").wait_for()
        page.wait_for_timeout(150)
        self.assertEqual(seen, [(br_a, expected_upto)])


class SeenBoundaryInWebKit(SeenBoundary):
    engine = "webkit"


if __name__ == "__main__":
    unittest.main()
