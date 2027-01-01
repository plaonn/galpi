"""Writing Korean while the screen goes on being drawn: the box that has the keyboard stays where it is, and nothing waits for an Enter to be seen.
In Chrome the syllables are put together by the browser itself (CDP Input.imeSetComposition). WebKit has no such handle from outside, so there
it is only the box, its selection and what a key with the code 229 does. Needs what test_ui needs, and WebKit for its part:
  See the test commands in README.md.
"""

import unittest
from test_chat import ended_as_before

from test_ui import Page, sync_playwright

if sync_playwright:
    from playwright.sync_api import Error

SIZES = (390, 1200)  # a phone held upright, with a finger, and a window on a computer

# Every fetch of the page is answered after a while, and what is written to the server is counted. The log is what a text box was told.
WATCH = """() => {
  const real = window.fetch.bind(window);
  window.slow = 0; window.posts = []; window.log = [];
  window.fetch = (url, options) => {
    if (options?.method === "POST" && !/seen/.test(url)) posts.push(url);
    return real(url, options).then((r) => new Promise((go) => setTimeout(() => go(r), slow)));
  };
  for (const type of ["compositionstart", "compositionend", "blur"]) addEventListener(type, (e) => e.target.matches?.("textarea") && log.push(type), true);
}"""
HOLD = """(key) => { window.box = document.querySelector(`[data-key="${key}"]`); box.focus(); }"""
# The very same element, still in the page and with the keyboard.
HELD = """() => box.isConnected && document.activeElement === box && document.querySelector(`[data-key="${box.dataset.key}"]`) === box"""
AT = """() => [box.value, box.selectionStart, box.selectionEnd]"""


class Writing(Page):
    def open(self, width, where="#chat/H-1", browser=None, key="say/H-1"):
        phone = width < 500
        context = (browser or self.browser).new_context(viewport={"width": width, "height": 850}, has_touch=phone, is_mobile=phone)
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(15000)  # longer than the time between two questions to the server
        page.goto(self.url + where)
        if key:
            page.locator(f'[data-key="{key}"]').wait_for()
        page.evaluate(WATCH)
        return page

    def news(self, text, chat="H-1"):
        self.c.say(chat, f"{text} 물음", cards=[])  # about no card there
        m = self.c.read(chat)["waiting"][-1]["id"]
        self.c.reply("elm", chat, [m], text, "answered")

    def said(self, chat="H-1"):
        read = self.c.read(chat)
        return [m["text"] for m in read["recent"] + read["waiting"] if m["from"] == "user"]

    def seen(self, page, text):
        page.locator(".messages .bubble", has_text=text).first.wait_for()

    def ime(self, page):
        cdp = page.context.new_cdp_session(page)

        def compose(text):
            cdp.send("Input.imeSetComposition", {"text": text, "selectionStart": len(text), "selectionEnd": len(text)})

        return compose, lambda text: cdp.send("Input.insertText", {"text": text}), cdp

    def assertHeld(self, page, value, begun=1, ended=0):
        self.assertTrue(page.evaluate(HELD), "the box was replaced or lost the keyboard")
        self.assertEqual(page.evaluate(AT), [value, len(value), len(value)])
        self.assertEqual(page.evaluate("() => [log.filter((x) => x === 'compositionstart').length, log.filter((x) => x === 'compositionend').length, log.includes('blur')]"), [begun, ended, False])


class Composing(Writing):
    def test_what_was_said_to_me_appears_while_a_syllable_is_being_put_together(self):
        self.c.say("H-1", "답을 기다리는 말")  # as when it was noticed: the page asks every few seconds
        for width in SIZES:
            with self.subTest(width=width):
                page = self.open(width)
                compose, commit, _ = self.ime(page)
                page.evaluate(HOLD, "say/H-1")
                commit("안")
                page.evaluate("() => { slow = 500; window.asked = refresh(); }")  # the answer is on its way when the syllable begins
                self.news(f"늦게 온 말 {width}")
                compose("ㅎ")
                page.evaluate("async () => { await asked; }")
                self.assertHeld(page, "안ㅎ")
                self.news(f"그 뒤에 온 말 {width}")
                self.seen(page, f"그 뒤에 온 말 {width}")  # by the timer alone: no Enter, no other doing
                self.assertHeld(page, "안ㅎ")
                compose("하")
                self.news(f"또 온 말 {width}")
                self.seen(page, f"또 온 말 {width}")
                compose("한")
                self.assertHeld(page, "안한")
                commit("한")
                self.assertHeld(page, "안한", ended=1)
                self.assertEqual(page.evaluate("() => [posts.length, composing, drafts.get('say/H-1')]"), [0, None, "안한"])
                page.evaluate("() => { slow = 0; box.value = ''; box.dispatchEvent(new Event('input', { bubbles: true })); }")

    def test_every_other_way_of_drawing_the_screen_again(self):
        side = self.below("H-1", "옆 갈래")
        page = self.open(1200)
        compose, commit, _ = self.ime(page)
        page.evaluate(HOLD, "say/H-1")
        compose("ㄱ")
        for name, do in (
            ("forced", "() => draw(true)"),
            ("asked at once, twice", "() => Promise.all([refresh(true), refresh()])"),
            ("the page seen again", "() => document.dispatchEvent(new Event('visibilitychange'))"),
            ("another tab", "() => dispatchEvent(new StorageEvent('storage', { key: 'branches', storageArea: localStorage }))"),
            ("the list", "() => setTree({ kept: true })"),
            ("the tasks folded", "() => setFolded(true)"),
        ):
            with self.subTest(name):
                self.news(name)
                page.evaluate(do)
                page.evaluate("() => refresh()")
                self.seen(page, name)
                self.assertHeld(page, "ㄱ")
        for width in (390, 1200):  # what is another screen size says so by itself
            page.set_viewport_size({"width": width, "height": 850})
            self.news(f"너비 {width}")
            self.seen(page, f"너비 {width}")
            self.assertHeld(page, "ㄱ")
        first = self.c.read("H-1")["recent"][0]["id"]
        page.evaluate(f"() => {{ location.hash = '#chat/H-1/{first}'; }}")  # the same conversation, at another message
        self.until(True, lambda: page.evaluate("() => shown === route().key && !asking"))
        self.assertHeld(page, "ㄱ")
        compose("가")
        commit("가")
        self.assertHeld(page, "가", ended=1)

        # Going elsewhere is what the user meant: the new screen comes, nothing keeps waiting, and the words are there on the way back.
        compose("ㄴ")
        page.evaluate("() => { slow = 800; refresh(); }")
        page.evaluate(f"() => {{ location.hash = '#chat/{side}'; }}")
        page.locator(f'[data-key="say/{side}"]').wait_for()
        self.assertEqual(page.evaluate("() => [box.isConnected, composingIn(box), document.querySelector('.composer textarea').value]"), [False, False, ""])
        page.evaluate("() => { slow = 0; }")
        page.evaluate(HOLD, f"say/{side}")
        self.news("옆에 온 말", side)  # by the timer: nothing was left waiting for the syllable in the box that is gone
        self.seen(page, "옆에 온 말")
        page.evaluate("() => { location.hash = '#chat/H-1'; }")
        self.until("가ㄴ", lambda: page.locator('[data-key="say/H-1"]').input_value() if page.locator('[data-key="say/H-1"]').count() else None)

    def test_in_a_card_among_the_messages(self):
        q = self.c.contact("elm", "question", "색", "무슨 색이 좋으세요?")["contact"]
        for n in range(20):
            self.news(f"앞선 말 {n}")
        for width in SIZES:
            with self.subTest(width=width):
                page = self.open(width, key=f"answer/{q}")
                compose, commit, _ = self.ime(page)
                page.evaluate(HOLD, f"answer/{q}")
                compose("ㅍ")
                top = page.evaluate("() => box.getBoundingClientRect().top")
                self.news(f"카드 아래 말 {width}")
                page.evaluate("() => refresh()")
                self.seen(page, f"카드 아래 말 {width}")
                self.assertHeld(page, "ㅍ")
                self.assertLess(abs(page.evaluate("() => box.getBoundingClientRect().top") - top), 2)
                compose("파")
                commit("파")
                self.assertHeld(page, "파", ended=1)
                page.evaluate("() => { box.value = ''; box.dispatchEvent(new Event('input', { bubbles: true })); }")

    def test_m4_renewed_review_cannot_inherit_composition(self):
        task = self.result("검수할 일", "결과")
        old = self.c.task(task)["review_card"]
        page = self.open(1200, key=None)
        card = page.locator(f"#ask-R-{task}")
        card.get_by_role("button", name="고쳐 달라고 하기").click()
        compose, commit, _ = self.ime(page)
        page.evaluate(HOLD, card.locator("textarea").get_attribute("data-key"))
        compose("ㄷ")
        self.c.say("H-1", "잠깐", cards=[old])
        ended_as_before(self.c, task)
        self.c.act(task, 2, "review_again")
        self.assertNotEqual(old, self.c.task(task)["review_card"])
        page.evaluate("() => refresh(true)")
        commit("다시")
        page.locator(".unsent", has_text="다시").first.wait_for(timeout=2500)
        page.keyboard.press("Enter")
        page.evaluate("() => refresh(true)")
        self.assertEqual(self.c.task(task)["turn"], 2)
        self.assertEqual(page.evaluate("posts"), [])
        card.get_by_role("button", name="고쳐 달라고 하기").click()
        self.assertEqual(card.locator("textarea").input_value(), "")
        card.locator("textarea").fill("새 요청")
        card.locator("textarea").press("Enter")
        card.wait_for(state="detached")
        self.assertEqual(self.c.task(task)["turn"], 3)

    def test_in_the_box_for_what_to_change_on_a_result(self):
        task = self.result("검수할 일", "결과")
        for where in ("#chat/H-1", f"#task/{task}"):
            with self.subTest(where):
                page = self.open(390, where, key=None)
                page.get_by_role("button", name="고쳐 달라고 하기").first.click()
                compose, commit, _ = self.ime(page)
                page.evaluate(HOLD, f"return/{self.c.task(task)['review_card']}")
                compose("ㄷ")
                self.news(f"결과 뒤의 말 {where[:3]}")
                page.evaluate("() => refresh(true)")
                self.assertHeld(page, "ㄷ")
                commit("다")
                self.assertHeld(page, "다", ended=1)

    def test_what_has_no_place_any_more_waits_for_the_syllable_and_the_list_goes_on(self):
        side = self.below("H-1", "옆 갈래")
        q = self.c.contact("elm", "question", "색", "무슨 색이 좋으세요?")["contact"]
        page = self.open(1200, key=f"answer/{q}")
        compose, commit, _ = self.ime(page)
        page.evaluate(HOLD, f"answer/{q}")
        compose("ㅍ")
        self.c.withdraw_request("elm", q, "필요 없어졌어요")
        self.news("옆에 온 말", side)
        page.locator('#chats .unread-count.has-unread[aria-label="새 메시지 1"]').wait_for()  # beside it, what is new shows
        self.assertHeld(page, "ㅍ")
        compose("파")
        commit("파랑")
        page.locator(".unsent", has_text="파랑").wait_for()
        self.assertEqual(page.locator(f'[data-key="answer/{q}"]').count(), 0)
        self.assertEqual(page.evaluate("() => posts"), [])

    def test_a_card_that_ends_under_the_hands_waits_for_the_syllable_and_the_words_are_kept(self):
        for width in SIZES:
            with self.subTest(width=width):
                q = self.c.contact("elm", "question", f"색 {width}", "무슨 색이 좋으세요?")["contact"]
                page = self.open(width, key=f"answer/{q}")
                compose, commit, _ = self.ime(page)
                page.evaluate(HOLD, f"answer/{q}")
                compose("ㅍ")
                self.c.say("H-1", "다른 기기에서 한 말", cards=[q])
                page.evaluate("() => refresh()")
                self.assertHeld(page, "ㅍ")
                compose("파")
                commit("파랑")
                page.locator(".unsent", has_text="파랑").first.wait_for()
                self.assertEqual((page.locator(f'[data-key="answer/{q}"]').count(), page.evaluate("() => posts"), self.s.get(q)["status"]), (0, [], "expired"))

    def test_what_the_words_will_end_comes_and_goes_around_the_syllable(self):
        for width in SIZES:
            with self.subTest(width=width):
                page = self.open(width)
                compose, commit, _ = self.ime(page)
                page.evaluate(HOLD, "say/H-1")
                compose("ㅎ")
                q = self.c.contact("elm", "question", f"색 {width}", "무슨 색이 좋으세요?")["contact"]
                page.evaluate("() => refresh()")
                page.locator(".tag.ends", has_text=f"보내면 ‘색 {width}’ 질문은 답 없이 끝나요").wait_for()
                self.assertHeld(page, "ㅎ")
                self.c.withdraw_request("elm", q, "필요 없어졌어요")
                page.evaluate("() => refresh()")
                page.locator(".tag.ends").wait_for(state="detached")
                compose("하")
                commit("하")
                self.assertHeld(page, "하", ended=1)
                page.evaluate("() => { real = Date.now; const now = real(); Date.now = () => now; }")  # no time goes by for the page
                q = self.c.contact("elm", "question", f"또 {width}", "하나 더?")["contact"]
                page.evaluate("() => refresh()")
                page.locator(f"#ask-{q}").wait_for()
                self.assertEqual(page.locator(".tag.ends").count(), 0)  # nor does the box say that it will end
                page.keyboard.press("Enter") if width > 500 else page.locator(".composer [type=submit]").tap()
                self.until("", lambda: page.evaluate("() => box.value"))
                self.assertEqual(self.s.get(q)["status"], "open")  # it came up under the hands just before: not what the words were about
                page.evaluate("() => { Date.now = real; }")
                page.locator(".tag.ends", has_text=f"보내면 ‘또 {width}’ 질문은 답 없이 끝나요").wait_for()  # by itself, once words would end it
                self.c.withdraw_request("elm", q, "필요 없어졌어요")

    def test_an_end_that_never_comes_holds_nothing_up_for_good(self):
        for how in ("the keyboard goes elsewhere", "nothing more happens", "the box is taken away"):
            with self.subTest(how):
                q = self.c.contact("elm", "question", how, "무슨 색이 좋으세요?")["contact"]
                page = self.open(1200, key=f"answer/{q}")
                page.evaluate(HOLD, f"answer/{q}")
                page.evaluate("() => { box.value = 'ㅎ'; box.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true })); }")
                self.c.withdraw_request("elm", q, "필요 없어졌어요")
                page.evaluate("() => refresh()")
                self.assertTrue(page.evaluate(HELD))
                if how == "the keyboard goes elsewhere":
                    page.evaluate("() => box.blur()")
                elif how == "nothing more happens":
                    page.evaluate("() => { composing.at -= STUCK; }")
                else:
                    page.evaluate("() => box.remove()")
                page.locator(f'[data-key="answer/{q}"]').wait_for(state="detached")  # at the latest with the next question to the server
                self.news(how)
                page.evaluate("() => refresh()")
                self.seen(page, how)

    def test_enter_that_belongs_to_the_syllable_sends_nothing_and_the_next_one_sends_once(self):
        page = self.open(1200)
        compose, commit, cdp = self.ime(page)
        page.evaluate(HOLD, "say/H-1")
        compose("한")
        for init in ("{ isComposing: true }", "{ keyCode: 229 }", "{ isComposing: true, keyCode: 229 }"):
            self.assertTrue(page.evaluate(f"() => box.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'Enter', bubbles: true, cancelable: true, ...{init} }}))"), init)  # not taken
        commit("한")
        cdp.send("Input.dispatchKeyEvent", {"type": "rawKeyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 229})  # as WebKit gives it after the syllable
        cdp.send("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13})
        self.assertEqual(page.evaluate("() => posts"), [])
        page.keyboard.press("Enter")
        self.seen(page, "한")
        self.assertEqual((self.said(), page.evaluate("() => box.value"), page.evaluate(HELD)), (["한"], "", True))

    def test_while_it_is_on_its_way_it_is_sent_once_and_what_is_written_on_stays(self):
        page = self.open(1200)
        compose, commit, _ = self.ime(page)
        page.evaluate(HOLD, "say/H-1")
        commit("첫 말")
        page.evaluate("() => { slow = 1500; }")
        page.keyboard.press("Enter")
        page.keyboard.press("Enter")
        page.evaluate("() => draw(true)")
        page.keyboard.press("Enter")
        compose("ㄷ")
        self.until(["첫 말"], self.said)
        page.wait_for_timeout(2000)  # the answer to the sending has arrived by now, in the middle of the syllable
        self.assertTrue(page.evaluate(HELD))
        compose("다")
        self.assertEqual(page.evaluate("() => [box.value, log.filter((x) => x === 'compositionend').length]"), ["첫 말다", 0])
        commit("다")
        self.until("다", lambda: page.evaluate("() => box.value"))
        self.assertEqual(page.evaluate("() => [drafts.get('say/H-1'), posts.length]"), ["다", 1])
        page.evaluate("() => { slow = 0; }")
        self.seen(page, "첫 말")
        page.keyboard.press("Enter")
        self.until(["첫 말", "다"], self.said)

    def test_a_second_tap_while_the_screen_was_drawn_anew_does_not_send_twice(self):
        page = self.open(390)
        page.locator('[data-key="say/H-1"]').fill("한 번만")
        page.evaluate("() => { slow = 1500; }")
        page.locator(".composer [type=submit]").tap()
        page.evaluate("() => { document.activeElement.blur(); draw(true); }")  # a new form and a new button, the words still in it
        page.locator(".composer [type=submit]").tap()
        self.seen(page, "한 번만")
        page.wait_for_timeout(2000)
        self.assertEqual((self.said(), page.evaluate("() => posts.length"), page.locator('[data-key="say/H-1"]').input_value()), (["한 번만"], 1, ""))

    def test_a_lost_connection_after_sending_leaves_the_screen_and_the_box(self):
        page = self.open(1200)
        page.evaluate(HOLD, "say/H-1")
        page.keyboard.insert_text("끊기기 전")
        page.route("**/api/state", lambda route: route.abort())
        page.keyboard.press("Enter")
        page.locator("body.offline").wait_for()
        self.assertEqual((page.evaluate(HELD), page.evaluate("() => box.value")), (True, ""))
        page.unroute("**/api/state")
        self.seen(page, "끊기기 전")
        self.assertTrue(page.evaluate(HELD))

    def test_a_branch_not_there_yet_also_when_another_tab_writes(self):
        page = self.open(1200, "#new/H-1", key="new/H-1")
        compose, commit, _ = self.ime(page)
        page.evaluate(HOLD, "new/H-1")
        compose("ㅅ")
        # What another tab writes reaches this one as the browser tells it. (Opening a second page here would take the keyboard away.)
        page.evaluate("""() => { localStorage.setItem('fresh', JSON.stringify({ 'H-1': { text: '다른 탭의 글', once: 'a1' } }));
          dispatchEvent(new StorageEvent('storage', { key: 'fresh', storageArea: localStorage })); }""")
        page.locator(".chats", has_text="쓰는 중").first.wait_for()
        page.evaluate("() => refresh(true)")
        compose("새")
        self.assertHeld(page, "새")
        commit("새 이야기")
        self.assertHeld(page, "새 이야기", ended=1)

    def test_the_first_words_of_a_branch_wait_with_the_next_screen_for_the_syllable(self):
        page = self.open(1200, "#new/H-1", key="new/H-1")
        compose, commit, _ = self.ime(page)
        page.evaluate(HOLD, "new/H-1")
        commit("첫 말")
        page.evaluate("() => { slow = 500; }")
        page.keyboard.press("Enter")
        compose("ㅇ")
        page.wait_for_timeout(1500)
        self.assertTrue(page.evaluate(HELD))
        compose("이")
        commit("이어서")
        page.wait_for_url("**#chat/H-*")
        box = page.locator(".composer textarea")
        box.wait_for()
        self.until("이어서", box.input_value)  # without what was sent, so it cannot go twice


class OtherKeyboards(Writing):
    """A keyboard that says nothing about putting a syllable together, as on an iPhone, and WebKit itself."""

    def engines(self):
        yield "chrome", self.browser
        try:
            webkit = self.play.webkit.launch()
        except Error:
            self.skipTest("WebKit is not installed")
        self.addCleanup(webkit.close)
        yield "webkit", webkit

    def test_the_box_with_the_keyboard_and_what_is_selected_in_it_stay(self):
        for name, browser in self.engines():
            for width in SIZES:
                with self.subTest(browser=name, width=width):
                    page = self.open(width, browser=browser)
                    page.evaluate(HOLD, "say/H-1")
                    page.keyboard.insert_text("가나다라")
                    page.evaluate("() => box.setSelectionRange(1, 3)")
                    self.news(f"{name} 온 말 {width}")
                    self.seen(page, f"{name} 온 말 {width}")
                    self.assertTrue(page.evaluate(HELD))
                    self.assertEqual(page.evaluate(AT), ["가나다라", 1, 3])
                    self.assertFalse(page.evaluate("() => log.includes('blur')"))
                    page.evaluate("() => box.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true }))")
                    self.news(f"{name} 그 뒤의 말 {width}")
                    self.seen(page, f"{name} 그 뒤의 말 {width}")
                    self.assertTrue(page.evaluate(HELD))
                    page.evaluate("() => box.dispatchEvent(new CompositionEvent('compositionend', { bubbles: true }))")
                    page.keyboard.insert_text("마")
                    self.assertEqual(page.evaluate(AT), ["가마라", 2, 2])
                    page.evaluate("() => { box.value = ''; box.dispatchEvent(new Event('input', { bubbles: true })); }")

    def test_the_code_229_sends_nothing(self):
        for name, browser in self.engines():
            with self.subTest(name):
                page = self.open(1200, browser=browser)
                page.evaluate(HOLD, "say/H-1")
                page.keyboard.insert_text(f"{name} 말")
                key = "() => { const e = new KeyboardEvent('keydown', { key: 'Enter', keyCode: %d, bubbles: true, cancelable: true }); return [e.keyCode, box.dispatchEvent(e)]; }"
                self.assertEqual(page.evaluate(key % 229), [229, True])
                self.assertEqual(page.evaluate("() => posts"), [])
                self.assertEqual(page.evaluate(key % 13), [13, False])  # the same made-up key is heard when it is a real Enter
                self.seen(page, f"{name} 말")
                self.assertEqual(page.evaluate("() => posts.length"), 1)


if __name__ == "__main__" and sync_playwright:
    unittest.main()
