"""What was read before takes the same room as what the server then says, so nothing moves when the one takes the other's place. All made up."""

import unittest

from test_ui import Page

# every message: how high it is and where it stands
ROWS = """() => [...document.querySelectorAll("#main li.message")].map((e) => { const r = e.getBoundingClientRect(); return [e.dataset.message, Math.round(r.height), Math.round(r.top)]; })"""
SIZES = ((360, 780), (673, 750), (884, 800))  # a Fold shut and opened, on either side of the narrow layout


class EarlyRows(Page):
    def setUp(self):
        super().setUp()
        self.branch = self.below("H-1", "지어낸 갈래")
        for i in range(8):
            self.c.say(self.branch, f"지어낸 물음 {i}", cards=[])
            m = self.c.read(self.branch)["waiting"][-1]["id"]
            self.c.reply("elm", self.branch, [m], f"지어낸 답 {i}. " * (1 + i % 3), "noted")
        said = self.c.show(self.branch)["messages"]
        self.c.say(self.branch, "아까 말에 대한 답글", reply_to=said[2]["id"], cards=[])  # quotes a message further up
        m = self.c.read(self.branch)["waiting"][-1]["id"]
        self.c.reply("elm", self.branch, [m], "답글에 대한 답", "noted")
        self.c.start("elm", message=said[-3]["id"], title="지어낸 곁갈래")  # a way into another branch, under its words

    def test_a_branch_opened_again_does_not_move_when_the_answer_comes(self):
        for width, height in SIZES:
            with self.subTest(width=width):
                context = self.browser.new_context(viewport={"width": width, "height": height}, has_touch=True, is_mobile=True)
                self.addCleanup(context.close)
                page = context.new_page()
                page.set_default_timeout(8000)
                held, holding = [], []
                page.route("**/api/chats/*", lambda r: held.append(r) if holding and r.request.method == "GET" else r.continue_())
                go = lambda to: page.evaluate("(to) => { location.hash = to; }", to)
                page.goto(self.url + f"#chat/{self.branch}")
                page.locator("#main .composer [type=submit]:not([disabled])").wait_for()
                page.wait_for_timeout(300)
                go("#chats")
                page.locator(".chat-row:visible").first.wait_for()
                holding.append(True)
                go(f"#chat/{self.branch}")
                page.locator("#main .scroll.early li.message").first.wait_for()
                page.wait_for_timeout(200)
                early = page.evaluate(ROWS)
                self.assertEqual(page.locator("#main .scroll.early").locator("a[href], button:not([disabled])").count(), 0)  # drawn, but nothing to act on
                shown = "() => [...document.querySelectorAll('#main .scroll :is(.quote, .branch, .short-ref, .meta .stays)')].filter((e) => e.checkVisibility({ visibilityProperty: true })).map((e) => e.innerText)"
                before = page.evaluate(shown)  # seen at the first paint, not a beat later
                for words in ("갈래로 이어가기", "지어낸 곁갈래", "↩ 원문", "지어낸 물음 1"):
                    self.assertIn(words, "|".join(before))
                holding.clear()
                for route in held:
                    route.continue_()
                page.locator("#main .scroll.early").wait_for(state="detached")
                page.wait_for_timeout(200)
                self.assertEqual(page.evaluate(ROWS), early)
                self.assertEqual(page.evaluate(shown), before)


if __name__ == "__main__":
    unittest.main()
