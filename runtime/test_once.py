"""One sending is saved once, and a screen that got no answer can find out what became of it. Everything here is made up."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import re
import time
import unittest

from starlette.testclient import TestClient

from store import EXPIRED, Refused
from test_cards import CardCase
import test_ui
from web import Web

ONE, TWO = "0" * 31 + "1", "0" * 31 + "2"


class Once(CardCase):
    def setUp(self):
        super().setUp()
        self.c.registered = lambda who: f"{who}, first"  # without one no file can be put in

    def count(self, table="messages"):
        with closing(self.s._connect()) as db:
            return db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def file(self, name="a.txt", chat=None):
        held = self.c.reserve(chat or self.h, name, 5)
        self.c.part_path(held["stored"]).write_bytes(b"words")
        return self.c.stage(held)["id"]

    def test_the_same_sending_is_saved_once_and_answered_alike(self):
        first = self.c.say(self.h, " 안녕 ", once=ONE)
        saved = self.count()
        self.assertEqual(self.c.say(self.h, "안녕", once=ONE), first)
        self.assertEqual(self.count(), saved)
        self.assertEqual(first["message"], self.c.show(self.h)["messages"][-1])
        self.assertEqual(self.c.sent(ONE), first)

    def test_a_page_from_before_is_answered_as_before(self):
        self.assertEqual(self.c.say(self.h, "안녕"), {"chat": self.h})
        self.c.say(self.h, "안녕")
        self.assertEqual((self.count(), self.count("said")), (2, 0))

    def test_the_same_words_meant_again_are_saved_again(self):
        a, b = self.c.say(self.h, "ㅇㅇ", once=ONE), self.c.say(self.h, "ㅇㅇ", once=TWO)
        self.assertNotEqual(a["message"]["id"], b["message"]["id"])

    def test_a_name_used_for_other_words_or_elsewhere_is_refused_and_tells_nothing(self):
        branch = self.c.open("elm", "갈래")["id"]
        first = self.c.say(self.h, "안녕", once=ONE)
        saved = self.count()
        for chat, text in ((self.h, "다른 말"), (branch, "안녕")):
            with self.assertRaises(Refused) as caught:
                self.c.say(chat, text, once=ONE)
            self.assertNotRegex(str(caught.exception), r"[HMF]-\d|\d")
            self.assertFalse(caught.exception.left)
        self.assertEqual((self.count(), self.c.sent(ONE)), (saved, first))

    def test_only_a_name_of_the_right_shape_is_taken(self):
        for name in ("", "a" * 31, "a" * 33, "A" * 32, "g" * 32, 5, ["a" * 32], True):
            with self.subTest(name=name), self.assertRaisesRegex(Refused, "전송 번호"):
                self.c.say(self.h, "안녕", once=name)
        self.assertEqual(self.count(), 0)

    def test_nothing_is_found_under_a_name_nothing_was_saved_under(self):
        for name in (ONE, "x", "../state", "a" * 200):
            with self.subTest(name=name), self.assertRaisesRegex(Refused, "없는 전송"):
                self.c.sent(name)
        self.c.say(self.h, "늦게 저장된 말", once=ONE)  # it came through after all
        self.assertEqual(self.c.sent(ONE)["message"]["text"], "늦게 저장된 말")

    def test_a_refused_sending_keeps_nothing_and_leaves_its_name_free(self):
        with self.assertRaises(Refused):
            self.c.say(self.h, "첨부와 함께", files=["F-99"], once=ONE)
        self.assertEqual((self.count(), self.count("said")), (0, 0))
        self.c.say(self.h, "첨부와 함께", once=ONE)
        self.assertEqual((self.count(), self.count("said")), (1, 1))

    def test_sent_again_after_the_branch_was_put_away_it_stays_put_away(self):
        branch = self.c.open("elm", "갈래")["id"]
        first = self.c.say(branch, "안녕", once=ONE)
        self.c.reply("elm", branch, [first["message"]["id"]], "", "noted")
        self.c.change("user", branch, archived=True)
        self.assertEqual(self.c.say(branch, "안녕", once=ONE)["message"]["id"], first["message"]["id"])
        self.assertTrue(self.c.show(branch)["chat"]["archived"])
        with self.assertRaisesRegex(Refused, "보관한"):
            self.c.say(branch, "안녕", once=TWO)

    def test_what_has_gone_stale_since_is_not_looked_at(self):
        f = self.file()
        first = self.c.say(self.h, "파일이야", files=[f], once=ONE)
        self.assertEqual([x["id"] for x in first["message"]["files"]], [f])
        saved = self.count("file_grants")
        again = self.c.say(self.h, "파일이야", files=[f], reply_to=999, task="T-999", once=ONE)
        self.assertEqual(again["message"], first["message"])
        self.assertEqual(self.count("file_grants"), saved)
        with self.assertRaises(Refused):  # the file is on its way no more
            self.c.say(self.h, "파일이야", files=[f], once=TWO)

    def test_a_card_is_ended_by_the_first_sending_only(self):
        t = self.work("여행")
        old = self.c.propose("elm", t, "며칠?", ["사흘", "나흘"], "", "이유")["decision"]["id"]
        first = self.c.say(self.h, "잠깐", cards=[old], once=ONE)
        self.assertEqual(first["ended"], [old])
        self.now += 60
        self.c.read(self.h, me="elm")
        new = self.c.propose("elm", t, "언제?", ["봄", "가을"], "", "이유")["decision"]["id"]
        for cards in ([old], [new], None):
            self.assertEqual(self.c.say(self.h, "잠깐", cards=cards, once=ONE)["ended"], [old])
        self.assertEqual(self.cards(), {"decision": new})
        self.assertEqual(len(self.events(old, EXPIRED)), 1)

    def test_a_conversation_nobody_can_be_talked_to_in_takes_no_sending_but_tells_what_it_has(self):
        first = self.c.say(self.h, "안녕", once=ONE)
        self.names.discard("elm")
        with self.assertRaises(Refused):
            self.c.say(self.h, "안녕", once=ONE)
        self.assertEqual(self.c.sent(ONE)["message"]["id"], first["message"]["id"])

    def test_at_the_same_moment_the_same_words_are_saved_once(self):
        with ThreadPoolExecutor(8) as pool:
            out = list(pool.map(lambda _: self.c.say(self.h, "동시에", once=ONE), range(8)))
        self.assertEqual({x["message"]["id"] for x in out}, {out[0]["message"]["id"]})
        self.assertEqual(self.count(), 1)

    def test_at_the_same_moment_other_words_under_one_name_lose(self):
        def say(n):
            try:
                return self.c.say(self.h, f"말 {n}", once=ONE)["message"]["id"]
            except Refused:
                return None

        with ThreadPoolExecutor(8) as pool:
            out = list(pool.map(say, range(8)))
        self.assertEqual(len([x for x in out if x]), 1)
        self.assertEqual(self.count(), 1)

    def test_a_file_from_before_gets_the_table_and_no_record_is_rewritten(self):
        self.c.say(self.h, "예전 말")
        dump = lambda: self.look(lambda db: [tuple(r) for r in db.execute("SELECT * FROM messages")])
        before = dump()
        with closing(self.s._connect()) as db:
            db.execute("DROP TABLE said")
        type(self.c)(self.s)
        self.assertEqual((dump(), self.count("said")), (before, 0))


class OnceWeb(CardCase):
    def setUp(self):
        super().setUp()
        web = Web(self.s, self.path.parent / "none", chats=self.c)
        self.owner = True
        web._logged_in = lambda request: self.owner
        self.client = TestClient(web, base_url="https://galpi.example")

    def post(self, origin="https://galpi.example", **body):
        return self.client.post(f"/api/say/{self.h}", json=body, headers={"Origin": origin})

    def test_the_owner_alone_sends_and_looks(self):
        sent = self.post(text="안녕", once=ONE)
        self.assertEqual(sent.status_code, 200)
        self.assertEqual(self.client.get(f"/api/sent/{ONE}").json()["message"], sent.json()["message"])
        self.assertEqual(self.post(text="안녕", once=ONE).json()["message"]["id"], sent.json()["message"]["id"])
        self.assertEqual(self.post("https://other.example", text="안녕", once=ONE).status_code, 403)
        self.owner = False
        for answer in (self.client.get(f"/api/sent/{ONE}"), self.post(text="안녕", once=ONE)):
            self.assertEqual(answer.status_code, 401)
            self.assertNotIn("안녕", answer.text)

    def test_what_is_not_there_is_not_found(self):
        for name in (TWO, "x"):
            answer = self.client.get(f"/api/sent/{name}")
            self.assertEqual((answer.status_code, set(answer.json())), (404, {"message"}))

    def test_a_name_of_another_kind_is_refused_and_nothing_is_saved(self):
        for name in (5, ["a"], {"a": 1}, "short"):
            self.assertEqual(self.post(text="안녕", once=name).status_code, 409)
        self.assertEqual(self.c.show(self.h)["messages"], [])


@unittest.skipUnless(test_ui.sync_playwright, "playwright is not installed")
class OnceScreen(test_ui.Page):
    SAY, SENT, CHAT, STATE = (re.compile(x) for x in (r"/api/say/", r"/api/sent/", r"/api/chats/H-1(\?.*)?$", r"/api/state$"))
    STAGED = """() => !asking && !uploads.get('H-1')?.length &&
        current?.chat?.id === 'H-1' && current.staged?.some(f => f.name === '메모.txt')"""

    def setUp(self):
        super().setUp()
        self.c.registered = lambda who: f"{who}, first"

    def open(self, script=None, where="#chat/H-1", width=1440):
        page = self.browser.new_context(viewport={"width": width, "height": 850}, has_touch=width < 500, is_mobile=width < 500).new_page()
        page.set_default_timeout(8000)
        if script:
            page.add_init_script(script)
        self.posts = []
        page.on("request", lambda r: self.posts.append(r.post_data_json) if "/api/say/" in r.url else None)
        page.goto(self.url + where)
        page.locator(".composer textarea").wait_for()
        return page

    def settled(self, page):
        """Nothing is being fetched for the screen. Not "network idle": one question stays open for news."""
        self.until(0, lambda: page.evaluate("asking"))

    def box(self, page):
        return page.locator(".composer textarea")

    def button(self, page):
        return page.locator(".composer [type=submit]")

    def write(self, page, text):
        self.box(page).fill(text)
        self.button(page).click()

    def shown(self, page, text):
        return page.locator(".messages li.message .bubble", has_text=re.compile(f"^{re.escape(text)}$"))

    def saved(self, text=None):
        with closing(self.s._connect()) as db:
            rows = [r[0] for r in db.execute("SELECT text FROM messages WHERE sender='user' ORDER BY id")]
        return rows if text is None else rows.count(text)

    def lose(self, route):
        """The server does it and the answer never arrives."""
        route.fetch()
        route.abort()

    def held(self, page, pattern):
        """The requests are kept waiting. release() lets the later ones through again; the ones kept are still for the test to answer."""
        held, self.holding = [], True
        page.route(pattern, lambda r: held.append(r) if self.holding else r.continue_())
        return held

    def release(self):
        self.holding = False

    def arrived(self, page, held, n=1):
        for _ in range(200):
            if len(held) >= n:
                return held
            page.wait_for_timeout(25)
        self.fail("no request came")

    def test_an_answer_lost_after_saving_is_looked_up_and_nothing_is_sent_again(self):
        for width in (390, 1440):
            with self.subTest(width=width):
                page, words = self.open(width=width), f"저장은 됐어요 {width}"
                page.route(self.SAY, self.lose)
                self.write(page, words)
                self.shown(page, words).wait_for()
                self.until("", self.box(page).input_value)
                page.locator("#toast", has_text="저장된 것을 확인").wait_for()
                page.evaluate("refresh()")
                self.assertEqual((len(self.posts), self.saved(words), self.shown(page, words).count()), (1, 1, 1))
                page.context.close()

    def test_a_reply_found_saved_is_no_longer_being_written(self):
        self.c.say("H-1", "원래 말")
        page = self.open()
        self.shown(page, "원래 말").click()
        page.locator(".message .act", has_text="답장").click()
        page.locator(".foot .replying").wait_for()
        page.route(self.SAY, self.lose)
        self.write(page, "답장이야")
        self.until("", self.box(page).input_value)
        page.locator(".foot .replying").wait_for(state="detached")
        self.assertEqual(self.c.show("H-1")["messages"][-1]["reply_to"], [self.posts[0]["reply_to"]])

    def test_lost_before_saving_the_words_wait_and_go_once_when_the_user_sends_them_again(self):
        page = self.open()
        page.route(self.SAY, lambda r: r.abort())
        self.write(page, "가다가 끊김")
        page.locator("#toast", has_text="연결하지 못했어요").wait_for()
        page.evaluate("refresh()")
        page.wait_for_timeout(300)
        self.assertEqual((self.box(page).input_value(), self.saved("가다가 끊김"), len(self.posts)), ("가다가 끊김", 0, 1))
        self.assertTrue(self.button(page).is_enabled())
        page.unroute(self.SAY)
        self.button(page).click()
        self.shown(page, "가다가 끊김").wait_for()
        self.until("", self.box(page).input_value)
        self.assertEqual((self.saved("가다가 끊김"), self.posts[0]["once"]), (1, self.posts[1]["once"]))
        self.write(page, "가다가 끊김")  # meant again, after it went through
        self.until(2, lambda: self.saved("가다가 끊김"))
        self.assertNotEqual(self.posts[1]["once"], self.posts[2]["once"])

    def test_other_words_after_a_lost_sending_go_under_another_name(self):
        page = self.open()
        page.route(self.SAY, lambda r: r.abort())
        self.write(page, "처음 글")
        page.locator("#toast", has_text="연결하지 못했어요").wait_for()
        page.unroute(self.SAY)
        self.write(page, "고친 글")
        self.shown(page, "고친 글").wait_for()
        self.assertNotEqual(self.posts[0]["once"], self.posts[1]["once"])
        self.assertEqual(self.saved(), ["고친 글"])

    def test_other_words_refused_outright_do_not_cost_the_earlier_ones_their_name(self):
        page = self.open()
        page.route(self.SAY, lambda r: r.abort())
        self.write(page, "먼저 글")
        page.locator("#toast", has_text="연결하지 못했어요").wait_for()
        page.route(self.SAY, lambda r: r.fulfill(status=409, json={"message": "받지 않았어요."}))
        self.write(page, "다른 글")
        page.locator("#toast", has_text="받지 않았어요").wait_for()
        self.until(True, self.button(page).is_enabled)
        page.unroute(self.SAY)
        self.write(page, "먼저 글")
        self.shown(page, "먼저 글").wait_for()
        self.assertEqual(self.posts[0]["once"], self.posts[2]["once"])

    def test_what_is_written_on_stays_when_the_sending_is_found(self):
        page = self.open()
        lost = self.held(page, self.SAY)
        looked = self.held(page, self.SENT)
        self.write(page, "먼저 보낸 말")
        route = self.arrived(page, lost)[0]
        self.box(page).fill("먼저 보낸 말 그리고 더")
        self.lose(route)
        found = self.arrived(page, looked)[0]
        found.continue_()
        self.until("그리고 더", self.box(page).input_value)
        self.assertEqual(self.saved(), ["먼저 보낸 말"])

    def test_words_found_saved_are_not_kept_as_unsent_when_their_box_is_gone(self):
        branch = self.below("H-1", "갈래")
        page = self.open(where=f"#chat/{branch}")
        self.settled(page)
        gone = [re.compile(r"/api/sent/"), re.compile(rf"/api/chats/{branch}(\?.*)?$")]
        for pattern in gone:
            page.route(pattern, lambda r: r.abort())
        page.route(self.SAY, self.lose)
        self.write(page, "보관 전에 보낸 말")
        page.locator("#toast", has_text="연결하지 못했어요").wait_for()
        m = self.c.read(branch)["waiting"][-1]["id"]
        self.c.reply("elm", branch, [m], "", "noted")
        self.c.change("user", branch, archived=True)  # elsewhere, before this screen hears of anything
        for pattern in gone:
            page.unroute(pattern)
        page.evaluate("refresh()")
        page.locator(".foot-note", has_text="보관한 갈래").wait_for()
        page.locator("#toast", has_text="저장된 것을 확인").wait_for()
        self.assertEqual(page.locator("main", has_text="보내지 않았습니다").count(), 0)
        self.assertEqual(self.saved("보관 전에 보낸 말"), 1)

    def test_the_filename_during_upload_is_not_yet_a_staged_file_on_the_screen(self):
        page = self.open()
        held = []
        page.route("**/api/upload/H-1", lambda r: held.append((r, r.fetch())))
        with page.expect_file_chooser() as chooser:
            page.locator(".composer .attach").click()
        chooser.value.set_files({"name": "메모.txt", "mimeType": "text/plain", "buffer": b"made up"})
        page.locator(".foot", has_text="메모.txt").wait_for()
        route, response = self.arrived(page, held)[0]
        self.assertEqual([f["name"] for f in self.c.show("H-1")["staged"]], ["메모.txt"])
        self.assertFalse(page.evaluate(self.STAGED))  # even the saved upload's response is still held
        route.fulfill(response=response)
        page.wait_for_function(self.STAGED)

    def test_with_files_and_a_stale_screen_sending_again_keeps_one_message(self):
        page = self.open()
        with page.expect_file_chooser() as chooser:
            page.locator(".composer .attach").click()
        chooser.value.set_files({"name": "메모.txt", "mimeType": "text/plain", "buffer": b"made up"})
        page.locator(".foot", has_text="메모.txt").wait_for()
        # The name is also shown during upload. Wait for the uploaded file in the
        # fetched chat, with its upload and refresh finished, before blocking reads.
        page.wait_for_function(self.STAGED)
        staged = self.c.show("H-1")["staged"]
        self.assertEqual([f["name"] for f in staged], ["메모.txt"])
        for pattern in (self.CHAT, self.SENT):
            page.route(pattern, lambda r: r.abort())
        page.route(self.SAY, self.lose)
        self.write(page, "파일 봐 줘")
        page.locator("#toast", has_text="연결하지 못했어요").wait_for()
        page.locator(".foot", has_text="메모.txt").wait_for()  # the screen does not know better
        self.assertEqual(self.shown(page, "파일 봐 줘").count(), 0)
        saved = [m for m in self.c.show("H-1")["messages"] if m["text"] == "파일 봐 줘"]
        self.assertEqual(len(saved), 1)
        self.assertEqual([f["id"] for f in saved[0]["files"]], [staged[0]["id"]])
        page.unroute(self.SAY)
        self.button(page).click()
        self.shown(page, "파일 봐 줘").wait_for()
        self.until("", self.box(page).input_value)
        self.assertEqual(page.locator(".foot", has_text="메모.txt").count(), 0)
        self.assertEqual(page.locator(".messages .files", has_text="메모.txt").count(), 1)
        self.assertEqual((self.saved("파일 봐 줘"), self.posts[0]["files"], self.posts[0]["once"]), (1, self.posts[1]["files"], self.posts[1]["once"]))
        with closing(self.s._connect()) as db:
            self.assertEqual([tuple(r) for r in db.execute("SELECT state, message FROM files")], [("attached", saved[0]["id"])])

    def test_the_words_are_shown_and_the_button_is_free_though_the_screen_cannot_be_fetched(self):
        page = self.open()
        self.settled(page)
        for pattern in (self.CHAT, self.STATE):
            page.route(pattern, lambda r: r.abort())
        self.write(page, "새로고침 없이")
        self.shown(page, "새로고침 없이").wait_for()
        self.until("", self.box(page).input_value)
        self.assertTrue(self.button(page).is_enabled())
        self.assertEqual(self.shown(page, "새로고침 없이").count(), 1)

    def test_the_next_words_go_while_the_screen_is_still_being_fetched(self):
        page = self.open()
        self.settled(page)
        slow = self.held(page, self.CHAT)
        self.write(page, "하나")
        self.shown(page, "하나").wait_for()
        self.write(page, "둘")
        self.shown(page, "둘").wait_for()
        self.release()
        for route in slow:
            route.continue_()
        page.evaluate("refresh()")
        self.assertEqual(page.locator(".messages li.message .bubble").all_inner_texts(), ["하나", "둘"])
        self.assertEqual(self.saved(), ["하나", "둘"])

    def test_an_older_answer_that_comes_late_does_not_take_the_words_away(self):
        page = self.open()
        self.settled(page)
        slow = self.held(page, self.CHAT)
        page.evaluate("void refresh()")
        route = self.arrived(page, slow)[0]
        old = route.fetch()  # as it was before the words
        page.route(self.CHAT, lambda r: r.abort())  # and nothing newer comes to make up for it
        self.write(page, "남아야 해")
        self.shown(page, "남아야 해").wait_for()
        route.fulfill(response=old)
        page.wait_for_timeout(300)
        self.assertEqual(self.shown(page, "남아야 해").count(), 1)

    def test_another_screen_is_not_moved_and_only_what_was_sent_leaves_the_box(self):
        branch = self.below("H-1", "딴 갈래")
        for n in range(40):
            self.c.say(branch, f"긴 대화 {n}")
        page = self.open()
        slow = self.held(page, self.SAY)
        self.write(page, "보낸 말")
        route = self.arrived(page, slow)[0]
        go = lambda chat: page.evaluate("(h) => { location.hash = h; }", f"#chat/{chat}")
        go(branch)
        self.shown(page, "긴 대화 39").wait_for()
        go("H-1")
        self.until("보낸 말", self.box(page).input_value)
        self.box(page).fill("보낸 말 그 사이에 쓴 글")  # in another box than the one it was sent from
        go(branch)
        self.shown(page, "긴 대화 39").wait_for()
        self.box(page).wait_for()  # the conversation itself, no longer what was read of it before
        page.locator("main .scroll").evaluate("(e) => { e.scrollTop = 0; }")
        route.continue_()
        self.until(0, lambda: page.evaluate("sending.size"))
        self.settled(page)
        self.assertEqual(page.locator("main .scroll").evaluate("(e) => e.scrollTop"), 0)
        self.assertEqual(self.shown(page, "보낸 말").count(), 0)
        go("H-1")
        self.shown(page, "보낸 말").wait_for()
        self.until("그 사이에 쓴 글", self.box(page).input_value)

    def test_a_syllable_being_put_together_is_not_disturbed(self):
        page = self.open()
        slow = self.held(page, self.SAY)
        self.write(page, "보낸 말")
        route = self.arrived(page, slow)[0]
        page.evaluate("""() => { const b = document.querySelector('.composer textarea'); window.held = b; b.focus();
          b.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true }));
          b.value += ' 하'; b.dispatchEvent(new InputEvent('input', { bubbles: true, isComposing: true, inputType: 'insertCompositionText' })); }""")
        route.continue_()
        self.shown(page, "보낸 말").wait_for()
        self.assertEqual(page.evaluate("[window.held === document.querySelector('.composer textarea'), document.activeElement === window.held, window.held.value]"),
                         [True, True, "보낸 말 하"])
        page.evaluate("window.held.dispatchEvent(new CompositionEvent('compositionend', { bubbles: true }))")
        self.until("하", self.box(page).input_value)

    def test_a_task_chosen_while_the_words_are_on_their_way_stays_chosen(self):
        self.take("앞일")
        self.take("뒷일")
        page = self.open()
        choose = lambda title: (page.locator("#panel summary", has_text=title).click(),
                                page.locator("#panel details", has_text=title).get_by_role("button", name="이 작업에 대해 말하기").click())
        tag = page.locator(".foot .tag", has_text="작업에 대해")
        choose("앞일")
        slow = self.held(page, self.SAY)
        self.write(page, "앞일 이야기")
        route = self.arrived(page, slow)[0]
        choose("뒷일")
        route.continue_()
        self.shown(page, "앞일 이야기").wait_for()
        self.assertIn("뒷일", tag.inner_text())

    def test_an_ended_card_cannot_be_pressed_and_ordinary_next_words_end_the_other(self):
        first, second = self.take("앞일"), self.take("뒷일")
        cards = [self.c.propose("elm", t, f"{t} 고르기", ["가", "나"], "", "이유")["decision"]["id"] for t in (first, second)]
        page = self.open()
        page.locator(f"#ask-{cards[0]} button", has_text="가").first.wait_for()
        page.locator("#panel summary", has_text="앞일").click()
        page.locator("#panel details", has_text="앞일").get_by_role("button", name="이 작업에 대해 말하기").click()
        page.locator(".tag.ends", has_text="답 없이 끝나요").wait_for()  # once the card is old enough to be meant
        self.settled(page)
        for pattern in (self.CHAT, self.STATE):
            page.route(pattern, lambda r: r.abort())
        self.write(page, "그건 됐어")
        self.shown(page, "그건 됐어").wait_for()
        ended = page.locator(f"#ask-{cards[0]}")
        self.assertTrue(ended.evaluate("(e) => e.inert"))
        self.assertFalse(page.locator(f"#ask-{cards[1]}").evaluate("(e) => e.inert"))
        self.write(page, "그리고 하나 더")
        self.shown(page, "그리고 하나 더").wait_for()
        # The explicit task target was consumed by the first send. The next
        # ordinary message ends the other already shown unanswered card.
        self.assertEqual([p["cards"] for p in self.posts], [[cards[0]], [cards[1]]])
        self.assertEqual([c["id"] for c in self.c.show("H-1")["cards"]], [])
        for pattern in (self.CHAT, self.STATE):
            page.unroute(pattern)
        page.evaluate("refresh()")
        self.until(False, lambda: page.evaluate("(id) => Boolean(document.getElementById(id)?.inert)", f"ask-{cards[0]}"))

    def test_a_server_from_before_saves_as_before_and_nothing_is_claimed_when_it_is_lost(self):
        def before(route, lost=False):
            body = {k: v for k, v in route.request.post_data_json.items() if k != "once"}
            answer = route.fetch(post_data=json.dumps(body))
            if lost:
                return route.abort()
            data = answer.json()
            data.pop("message", None)
            route.fulfill(json=data)

        page = self.open()
        page.route(self.SENT, lambda r: r.fulfill(status=404, json={"message": "없는 주소입니다."}))
        page.route(self.SAY, lambda r: before(r))
        self.write(page, "옛 서버")
        self.shown(page, "옛 서버").wait_for()
        self.until("", self.box(page).input_value)
        page.unroute(self.SAY)
        page.route(self.SAY, lambda r: before(r, lost=True))
        self.write(page, "옛 서버에서 끊김")
        page.locator("#toast", has_text="연결하지 못했어요").wait_for()
        page.evaluate("refresh()")
        page.wait_for_timeout(300)
        self.assertEqual((self.box(page).input_value(), len(self.posts)), ("옛 서버에서 끊김", 2))
        self.assertEqual(page.locator("#toast", has_text="확인").count(), 0)

    def test_after_too_long_without_an_answer_the_box_is_free_and_a_late_save_is_found(self):
        page = self.open("const wait = AbortSignal.timeout.bind(AbortSignal); AbortSignal.timeout = () => wait(400);")
        self.held(page, self.SAY)  # never answered
        self.write(page, "느린 저장")
        page.locator("#toast", has_text="연결하지 못했어요").wait_for()
        self.assertTrue(self.button(page).is_enabled())
        self.assertEqual(self.box(page).input_value(), "느린 저장")
        self.c.say("H-1", "느린 저장", once=self.posts[0]["once"])  # it came through after all
        page.evaluate("refresh()")
        self.until("", self.box(page).input_value)
        self.shown(page, "느린 저장").wait_for()
        self.assertEqual((self.shown(page, "느린 저장").count(), self.saved("느린 저장"), len(self.posts)), (1, 1, 1))

    def test_the_following_refresh_keeps_the_shown_messages_in_place(self):
        fixed = time.time()
        self.s.clock = lambda: fixed
        page = self.open(width=1440)
        self.write(page, "첫마디")
        self.shown(page, "첫마디").wait_for()
        self.settled(page)
        slow = self.held(page, self.CHAT)
        self.write(page, "둘째")
        self.shown(page, "둘째").wait_for()
        page.evaluate("window.__first = document.querySelector('.message')")
        page.evaluate("document.activeElement.blur()")
        first = page.locator(".message", has_text="첫마디")
        first.hover()
        seen = lambda: page.locator(".act").evaluate_all("(all) => all.filter((e) => getComputedStyle(e).opacity === '1').map((e) => e.textContent)")
        self.assertEqual(seen(), ["답장", "갈래로 이어가기", "작업으로 맡기기", "갈래로 이어가기"])
        route = self.arrived(page, slow)[0]
        self.release()
        route.continue_()
        page.wait_for_function("() => !pressed && !later && !asking")
        self.assertTrue(page.evaluate("window.__first === document.querySelector('.message')"))
        self.assertEqual(seen(), ["답장", "갈래로 이어가기", "작업으로 맡기기", "갈래로 이어가기"])
        m = self.c.read("H-1")["waiting"][-1]["id"]
        self.c.reply("elm", "H-1", [m], "잘 받았어요", "noted")
        page.evaluate("refresh()")
        self.shown(page, "잘 받았어요").wait_for()


if __name__ == "__main__":
    unittest.main()
