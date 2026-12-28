"""A conversation that was opened before is there to read at once, and nothing on it can be acted on until the server has said how things are.
Everything here is made up."""

import re
import unittest

import test_ui


class Early(test_ui.Page):
    def setUp(self):
        super().setUp()
        self.c.state()
        self.branch = self.below("H-1", "딴 갈래")
        self.c.say("H-1", "처음에 한 말")
        self.held, self.holding, self.seen = [], False, []

    def open(self, width=1440):
        page = self.browser.new_context(viewport={"width": width, "height": 850}).new_page()
        page.set_default_timeout(15000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, []))
        page.on("request", lambda r: self.seen.append(r.url.rsplit("/", 1)[1]) if "/api/seen/" in r.url else None)
        page.route("**/api/chats/*", lambda r: self.held.append(r) if self.holding and r.request.method == "GET" else r.continue_())
        page.goto(self.url + "#chat/H-1")
        self.composer(page).wait_for()
        return page

    def composer(self, page):
        return page.locator(".composer textarea")

    def go(self, page, chat):
        page.evaluate("(id) => { location.hash = `#chat/${id}`; }", chat)

    def early(self, page):
        return page.locator("#main .scroll.early")

    def away_and_back(self, page, before=lambda: None):
        self.go(page, self.branch)
        page.locator("h1", has_text="딴 갈래").wait_for()
        self.composer(page).wait_for()
        before()
        self.held.clear()
        self.holding = True
        self.go(page, "H-1")

    def test_c1_what_was_read_before_is_there_at_once_and_nothing_can_be_pressed(self):
        self.take("맡긴 일", judged=True)
        self.c.say("H-1", "볼 곳 https://example.invalid/a 와 [이름](https://example.invalid/b)\n```\nprint(1)\n```", cards=[])
        page = self.open()
        self.assertGreater(page.locator("#main .bubble a").count(), 0)
        self.assertGreater(page.locator("#main .bubble button").count(), 0)
        self.seen.clear()
        self.go(page, self.branch)
        page.locator("h1", has_text="딴 갈래").wait_for()
        self.composer(page).wait_for()
        said = self.s._run(lambda db, now: db.execute("INSERT INTO messages(chat,sender,text,at) VALUES(1,'elm','그 사이에 온 말',?)", (now,)).lastrowid)
        page.wait_for_function("(id) => chat(id).unread > 0", arg="H-1")
        self.holding = True
        took = page.evaluate("""() => new Promise((done) => { const began = performance.now();
          const look = () => (document.querySelector('.scroll.early .bubble') ? done(performance.now() - began) : requestAnimationFrame(look)); location.hash = '#chat/H-1'; look(); })""")
        self.assertLess(took, 1000)
        print(f"\n  opened again -> on the screen {took:.0f} ms (target 100 ms)")
        self.assertIn("처음에 한 말", self.early(page).inner_text())
        self.assertEqual(self.early(page).locator("a, button, textarea, input, form, img, summary").count(), 0)
        self.assertIn("print(1)", self.early(page).inner_text())
        self.assertIn("이름", self.early(page).inner_text())
        self.assertEqual(page.locator("#main button, #main textarea, #main form").count(), 0)
        self.assertEqual(page.locator("#panel").is_visible(), False)
        self.assertIn("확인하고 있어요", page.locator("#main [role=status]").inner_text())
        page.wait_for_timeout(300)
        self.assertEqual(self.seen, [])  # opened, but not told as read
        self.assertGreater(page.evaluate("chat('H-1').unread"), 0)
        self.holding = False
        for r in self.held:
            r.continue_()
        self.composer(page).wait_for()
        self.assertEqual(self.early(page).count(), 0)
        self.assertIn("그 사이에 온 말", page.locator("#main .messages").inner_text())
        self.until(["H-1"], lambda: (page.wait_for_timeout(20), self.seen[:1])[1])
        self.assertTrue(said)

    def test_remembered_screen_asks_for_no_history_and_shows_nothing_not_yet_answered(self):
        task = self.c.give('elm', '합성 작업')['task']
        def decide(card, title, choice):
            self.c.propose('elm', task, title, ['가', '나'], '', '합성 이유', 'choice')
            self.c.decide(card, choice)
        decide('D-1', '처음 형식', '가')
        page = self.open()
        asked = []
        page.on('request', lambda r: asked.append(r.url) if '/api/look_back/' in r.url else None)
        page.get_by_text('처음 형식').first.wait_for()
        self.away_and_back(page, lambda: decide('D-2', '새 형식', '나'))
        self.early(page).wait_for()
        self.assertEqual(page.locator('#context').count(), 0)
        self.assertNotIn('새 형식', page.locator('#main').inner_text())  # the server has not answered yet
        self.holding = False
        for r in self.held:
            r.continue_()
        page.get_by_text('새 형식').first.wait_for()
        self.assertEqual(page.locator('#context').count(), 0)
        self.assertEqual(asked, [])

    def test_c1_a_server_that_does_not_answer_leaves_the_words_and_one_that_refuses_does_not(self):
        page = self.open()
        self.away_and_back(page)
        self.early(page).wait_for()
        self.until(1, lambda: (page.wait_for_timeout(20), len(self.held))[1])
        self.held.pop().fulfill(status=503, json={"message": "밀려 있습니다."})
        self.until(True, lambda: page.evaluate("document.body.classList.contains('offline')"))
        self.assertIn("처음에 한 말", self.early(page).inner_text())
        page.evaluate("void refresh()")
        self.until(1, lambda: (page.wait_for_timeout(20), len(self.held))[1])
        self.held.pop().abort()
        page.wait_for_timeout(200)
        self.assertIn("처음에 한 말", self.early(page).inner_text())
        page.evaluate("void refresh()")
        self.until(1, lambda: (page.wait_for_timeout(20), len(self.held))[1])
        self.held.pop().fulfill(status=404, json={"message": "없는 기록입니다."})
        page.locator("#main", has_text="없는 기록입니다.").wait_for()
        self.assertNotIn("처음에 한 말", page.locator("#main").inner_text())
        self.go(page, self.branch)
        self.go(page, "H-1")
        page.locator("#main .calm[role=status]").wait_for()  # and it is not remembered either
        self.assertEqual(self.early(page).count(), 0)

    def test_c2_what_the_user_wrote_there_since_is_never_missing(self):
        page = self.open()
        self.holding = True
        self.composer(page).fill("방금 쓴 말")
        page.locator(".composer [type=submit]").click()
        self.until(True, lambda: (page.wait_for_timeout(20), any(m["text"] == "방금 쓴 말" for m in self.c.show("H-1")["messages"]))[1])
        self.go(page, self.branch)
        self.until(True, lambda: (page.wait_for_timeout(20), len(self.held) > 1)[1])
        self.go(page, "H-1")
        page.locator("#main .calm[role=status]").wait_for()  # it was read before those words, so it is waited for
        self.assertEqual(self.early(page).count(), 0)
        self.holding = False
        for r in self.held:
            r.continue_()
        page.locator("#main .messages", has_text="방금 쓴 말").wait_for()
        self.held.clear()
        self.away_and_back(page)
        self.assertIn("방금 쓴 말", self.early(page).inner_text())

    def test_c2_a_card_that_was_chosen_and_a_file_are_not_there(self):
        self.result("고를 일", RESULT, judged=True)
        page = self.open()
        page.locator("#main", has_text=RESULT).wait_for()
        self.away_and_back(page, lambda: self.c.act("T-1", 2, "accept"))
        self.early(page).wait_for()
        self.assertEqual(page.locator("#main .task-card, #main .card, #main .files, #main .thumb").count(), 0)
        self.assertEqual(page.locator("#main button").count(), 0)

    def test_the_user_goes_on_reading_where_it_was(self):
        for n in range(60):
            self.c.say("H-1", f"긴 이야기 {n}\n" + "가나다 " * 30, cards=[])
        page = self.open()
        self.away_and_back(page)
        self.early(page).wait_for()
        self.assertLess(page.evaluate("(() => { const b = document.querySelector('.scroll.early'); return b.scrollHeight - b.clientHeight - b.scrollTop; })()"), 5)
        at = page.evaluate("""() => { const li = [...document.querySelectorAll('.scroll.early [data-early]')][20], b = document.querySelector('.scroll.early');
          b.scrollTop += li.getBoundingClientRect().top - b.getBoundingClientRect().top; return [li.dataset.early, li.getBoundingClientRect().top]; }""")
        self.holding = False
        for r in self.held:
            r.continue_()
        self.composer(page).wait_for()
        self.assertAlmostEqual(page.evaluate("(id) => document.querySelector(`#main [data-message=\"${id}\"]`).getBoundingClientRect().top", at[0]), at[1], delta=2)

        self.away_and_back(page)  # and at the very top it stays there
        self.early(page).wait_for()
        page.evaluate("document.querySelector('.scroll.early').scrollTop = 0")
        self.holding = False
        for r in self.held:
            r.continue_()
        self.composer(page).wait_for()
        self.assertEqual(page.evaluate("document.querySelector('#main .scroll').scrollTop"), 0)

    def test_c3_a_phone_keeps_no_more_than_its_room_and_always_what_is_open(self):
        chats = [self.below("H-1", f"큰 갈래 {n}") for n in range(30)]
        for chat in chats:
            for n in range(4):
                self.c.say(chat, f"{chat} {n} " + "가" * 19000, cards=[])
        page = self.open(width=390)
        for chat in chats:
            self.go(page, chat)
            page.locator("#main .messages", has_text=re.compile(f"^{chat} 0|{chat} 0 ")).first.wait_for()
            self.composer(page).wait_for()
        size, kept = page.evaluate("[[...answers.values()].reduce((n, a) => n + 2 * a.text.length, 0), [...answers.keys()]]")
        self.assertLessEqual(size, 4_000_000)
        self.assertIn(f"chats/{chats[-1]}", kept)
        self.assertNotIn(f"chats/{chats[0]}", kept)
        self.assertGreater(len(kept), 15)
        page.evaluate("keepAnswer('chats/H-999', { tag: 'x', text: '가'.repeat(3e6), had: '' })")  # larger than the room by itself
        self.assertEqual(page.evaluate("[...answers.keys()]"), ["chats/H-999"])


RESULT = "합성 결과 요약"


if __name__ == "__main__":
    unittest.main()
