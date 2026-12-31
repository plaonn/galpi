"""Words never end or rest the card of a result; the user's buttons and the assistant taking it back do. Synthetic only."""
import time
import unittest

from store import USER, Refused
from test_cards import GONE, CardCase
from test_cards_screen import ACCEPT, AGAIN
from test_ui import Page

PENDING = "이 결과에 대해 남긴 말에 아직 답이 없어요"


class Words(CardCase):
    def review(self, title="소개 이미지"):
        t = self.handed(title)
        return t, self.c.task(t)["review_card"]

    def stands(self, t, card, pending=None):
        """The same card, in the user's turn, with its buttons; pending: the unanswered words shown beside it."""
        v = self.c.task(t)
        self.assertEqual((v["review_card"], v.get("review_pending"), "review_talk" in v, v["holder"], v["turn"]), (card, pending, False, USER, 2))
        self.assertIn(t, [x["task"]["id"] for x in self.c.state()["mine"] if x["kind"] == "result"])

    def take_back(self, t, m, action="revise", turn=2):
        self.c.read(self.h, me="elm")
        return self.c.reply("elm", self.h, [m], "다시 볼게요.", "answered", task=t, review_action=action, review_turn=turn, next_action="확인", next_check=self.at(200))

    def test_a_question_about_the_work_keeps_the_card_and_is_confirmed_before_accepting(self):
        t, card = self.review()
        m, ended = self.words("언제 끝나?", task=t, cards=[card])  # a page from before names the card: it stays all the same
        self.assertEqual(ended, [])
        self.stands(t, card, [m])
        for despite in ([], None):  # a page that does not show the words
            self.refused("수락하지 않았습니다", self.c.act, t, 2, "accept", card=card, despite=despite)
        self.answer(m, task=t, review_action="explain", review_turn=2)
        self.stands(t, card)
        self.c.act(t, 2, "accept", card=card, despite=[])

    def test_confirmed_acceptance_covers_only_the_words_that_were_shown(self):
        t, card = self.review()
        first = self.words("색은 왜 이래?", task=t)[0]
        second = self.words("하나 더", task=t)[0]
        self.refused("수락하지 않았습니다", self.c.act, t, 2, "accept", card=card, despite=[first])
        self.c.act(t, 2, "accept", card=card, despite=[first, second])
        self.assertEqual(self.s.get(t)["result"], "accepted")

    def test_verify_and_revise_take_the_review_back_and_the_old_card_is_stale(self):
        for action, text, aimed in (("verify", "숫자 다시 확인해", True), ("revise", "색을 바꿔 줘", False)):
            with self.subTest(action):
                t, card = self.review(action)
                m = self.words(text, task=t if aimed else "", cards=[])[0]
                self.stands(t, card, [m] if aimed else None)
                self.take_back(t, m, action)
                self.assertEqual((self.facts(t)["holder"], self.facts(t)["turn"]), ("elm", 3))
                self.refused("", self.c.act, t, 2, "accept", card=card, despite=[m])
                self.c.done("elm", t, 3, "completed", "결과", ["새 근거"])
                new = self.c.task(t)["review_card"]
                self.assertNotEqual(new, card)
                self.refused(GONE, self.c.act, t, 4, "accept", card=card, despite=[])
                self.c.act(t, 4, "accept", card=new, despite=[])
                self.now += 60

    def test_explain_and_request_leave_a_waiting_card(self):
        t, card = self.review()
        m = self.words("이건 뭐야?", task=t)[0]
        self.answer(m, task=t, review_action="request", review_turn=2)
        self.stands(t, card)
        self.assertTrue(self.c.reply("elm", self.h, [], "봐 주세요.", "answered", task=t, review_action="request", review_turn=2)["already_requested"])
        self.stands(t, card)

    def test_several_works_and_another_works_approval(self):
        a, one = self.review("첫 결과")
        b, two = self.review("둘째 결과")
        other = self.work("다른 작업")
        d = self.c.propose("elm", other, "게시할까요?", ["예", "아니요"], "", "이유", "permission", effects=["grant", "deny"])["decision"]["id"]
        self.now += 60
        for text, more in (("좋아", {}), (f"{other} 게시 승인해", {}), ("게시 승인해", {"task": other}), ("오늘 일정 알려 줘", {"cards": [one, two]})):
            self.words(text, **more)
            self.stands(a, one), self.stands(b, two)
        said = next(m["id"] for m in self.c.show(self.h)["messages"] if m.get("task") == b and m["from"] != USER)
        m = self.words("여기는 왜?", reply_to=said)[0]
        self.stands(a, one), self.stands(b, two, [m])
        self.c.act(a, 2, "accept", card=one, despite=[])  # nothing said of the other work holds this one

    def test_a_target_the_user_named_holds_even_where_the_words_write_another_number(self):
        """How it was sent is what counts; the words are not read. It only asks for a confirmation."""
        t, card = self.review()
        m = self.words("T-99처럼 해 줘", task=t)[0]
        self.stands(t, card, [m])
        self.c.act(t, 2, "accept", card=card, despite=[m])

    def test_a_number_written_out_only_says_what_the_assistant_may_take_up(self):
        """The one reading of the words here (test_body_authority lists it). No card ends, nothing is shown as unanswered and accepting is not held."""
        a, one = self.review("첫 결과")
        b, two = self.review("둘째 결과")
        both = self.words(f"{a}이랑 {b} 둘 다 이상해")[0]
        plain = self.words("표가 틀렸어")[0]
        named = self.words(f"{a} 표가 틀렸어")[0]
        self.stands(a, one), self.stands(b, two)
        for t, m in ((a, both), (b, both), (a, plain), (b, plain), (b, named)):
            with self.assertRaises(Refused):
                self.take_back(t, m)
        self.stands(a, one), self.stands(b, two)
        self.take_back(a, named)
        self.assertEqual(self.s.get(a)["holder"], "elm")
        self.stands(b, two)
        self.c.act(b, 2, "accept", card=two, despite=[])

    def test_another_number_alone_keeps_the_words_from_the_only_result_that_waits(self):
        t, card = self.review()
        m = self.words("T-99 표가 틀렸어")[0]
        with self.assertRaises(Refused):
            self.take_back(t, m)
        self.stands(t, card)


class Screen(Page):
    def pages(self):
        engines = [("chrome", self.browser), ("webkit", self.play.webkit.launch())]
        self.addCleanup(engines[-1][1].close)
        for name, browser in engines:
            for width in (390, 1200):
                page = browser.new_context(viewport={"width": width, "height": 850}, has_touch=width < 500, is_mobile=width < 500).new_page()
                page.set_default_timeout(8000)
                page.goto(self.url + "#chat/H-1")
                page.locator(".composer textarea").wait_for()
                yield f"{name} {width}", page

    def write(self, page, text):
        page.locator(".composer textarea").fill(text)
        page.locator(".composer [type=submit]").click()
        page.locator(".bubble", has_text=text).last.wait_for()

    def test_a_question_about_the_work_keeps_the_button_and_accepting_is_confirmed(self):
        for name, page in self.pages():
            task = self.result(f"소개 이미지 {name}", "요약")
            time.sleep(1.1)  # said after the result was handed in
            page.reload()
            card = page.locator(f"#ask-R-{task}")
            card.get_by_role("button", name=ACCEPT).wait_for()
            self.write(page, f"오늘 일정 알려 줘 {name}")
            self.assertEqual((card.get_by_role("button", name=ACCEPT).count(), card.get_by_text(PENDING).count()), (1, 0))
            page.evaluate("(id) => { talkingOf.set(current.chat.id, { id }); draw(true); }", task)
            page.locator(".tag", has_text="작업에 대해").wait_for()
            self.assertEqual(page.locator(".tag.ends").count(), 0)  # nothing says it ends, and it does not
            self.write(page, f"언제 끝나 {name}")
            card.get_by_text(PENDING).wait_for()
            self.assertEqual((card.get_by_role("button", name=AGAIN).count(), card.get_by_role("button", name=ACCEPT).count()), (0, 1))
            card.get_by_role("button", name=ACCEPT).click()
            box = page.locator("dialog[open]")
            box.get_by_role("button", name="돌아가기").click()
            self.assertEqual(self.c.task(task)["state"], "open")
            page.wait_for_timeout(700)
            card.get_by_role("button", name=ACCEPT).click()
            box.get_by_role("button", name="그래도 수락하기").click()
            page.locator("#toast", has_text="수락했어요").wait_for()
            self.assertEqual(self.c.task(task)["view"], "done")
            page.close()


if __name__ == "__main__":
    unittest.main()
